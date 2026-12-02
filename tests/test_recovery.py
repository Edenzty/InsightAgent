"""Recovery tests use real DeepAgents/LangGraph SQLite persistence, no paid APIs."""

import json
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from uuid import uuid4

import pytest
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, ToolMessage
from langchain_core.outputs import ChatGeneration, ChatResult

from insight_agent.agent import Investigator, offline_model
from insight_agent.store import Problem, Store


class SimulatedCrash(BaseException):
    pass


def fail_after_read(run, crash=False):
    delegate = offline_model(run)

    class Flaky(BaseChatModel):
        @property
        def _llm_type(self):
            return "failure-injection-after-evidence"

        def bind_tools(self, tools, **kwargs):
            return self

        def _generate(self, messages, **kwargs):
            if any(
                isinstance(m, ToolMessage) and m.name == "read_evidence"
                for m in messages
            ):
                if crash:
                    raise SimulatedCrash("process stopped after retrieval")
                raise TimeoutError("model timeout after completed tools")
            return delegate._generate(messages, **kwargs)

    return Flaky()


@pytest.fixture
def store(tmp_path):
    return Store(tmp_path / "recovery.sqlite3")


def new_run(store):
    return store.create_run(
        store.new_session()["id"], "HTTP 401身份认证怎么排查", "offline", uuid4().hex
    )


def test_retry_resumes_graph_without_repeating_completed_tools(store):
    run = new_run(store)
    failed = Investigator(store).execute(run["id"], fail_after_read(run))
    assert failed["status"] == "FAILED"
    assert [t["tool"] for t in failed["trace"]] == [
        "get_conversation_context",
        "search_knowledge",
        "read_evidence",
    ]
    store.retry(run["id"])
    completed = Investigator(store).execute(run["id"])
    assert completed["status"] == "SUCCEEDED" and completed["result"]["resumed"] is True
    assert len(completed["trace"]) == 3
    assert [a["status"] for a in store.attempts(run["id"])] == ["FAILED", "SUCCEEDED"]
    assert any(e["kind"] == "graph_resumed" for e in store.events(run["id"]))
    assert store.budget()["used"] == 0


def test_process_crash_and_new_store_resume_saved_graph(store):
    run = new_run(store)
    with pytest.raises(SimulatedCrash):
        Investigator(store).execute(run["id"], fail_after_read(run, crash=True))
    assert store.run(run["id"])["status"] == "RUNNING"
    restarted = Store(store.path)
    assert restarted.recover() == 1
    restarted.retry(run["id"])
    result = Investigator(restarted).execute(run["id"])
    assert result["status"] == "SUCCEEDED" and result["result"]["resumed"]
    assert len(result["trace"]) == 3
    assert store.attempts(run["id"])[0]["status"] == "INTERRUPTED"


def test_cancel_during_inflight_model_prevents_late_completion(store):
    entered, release = Event(), Event()

    class Blocked(BaseChatModel):
        @property
        def _llm_type(self):
            return "controlled-inflight-model"

        def bind_tools(self, tools, **kwargs):
            return self

        def _generate(self, messages, **kwargs):
            entered.set()
            assert release.wait(5)
            return ChatResult(
                generations=[
                    ChatGeneration(
                        message=AIMessage(
                            content=json.dumps(
                                {
                                    "decision": "out_of_scope",
                                    "summary": "没有资料",
                                    "claims": [],
                                    "questions": [],
                                }
                            )
                        )
                    )
                ]
            )

    run = new_run(store)
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(Investigator(store).execute, run["id"], Blocked())
        try:
            assert entered.wait(5)
            store.cancel(run["id"])
        finally:
            release.set()
        assert future.result(timeout=5)["status"] == "CANCELLED"
    assert store.run(run["id"])["result"] is None
    assert store.attempts(run["id"])[0]["status"] == "CANCELLED"


def test_restart_uses_new_generation_and_old_attempt_cannot_overwrite(store):
    run = new_run(store)
    first = Investigator(store).execute(run["id"], fail_after_read(run))
    store.retry(run["id"], restart=True)
    assert store.run(run["id"])["graph_generation"] == 1
    result = Investigator(store).execute(run["id"])
    assert result["status"] == "SUCCEEDED" and not result["result"]["resumed"]
    with pytest.raises(Problem):
        store.complete(run["id"], {"bad": True}, [], attempt=first["attempt"])
    assert store.run(run["id"])["result"] == result["result"]


def test_feedback_is_bound_to_the_immutable_answer(store):
    run = new_run(store)
    Investigator(store).execute(run["id"])
    feedback = store.review(
        run["id"], "partially_supported", "引文存在，但需核对建议是否适用"
    )
    assert feedback["result_hash"] and store.feedback(run["id"]) == feedback
    with pytest.raises(Problem):
        store.review(run["id"], "automatic_perfect_score")
    with pytest.raises(Problem):
        store.cancel(run["id"])


def test_scoped_snapshot_excludes_other_documents_and_binds_request_key(store):
    sid = store.new_session()["id"]
    run = store.create_run(
        sid, "HTTP身份验证", "offline", "scoped-request-key", document_ids=["http"]
    )
    assert {c["document_id"] for c in run["snapshot"]["chunks"]} == {"http"}
    with pytest.raises(Problem):
        store.create_run(
            sid, "HTTP身份验证", "offline", "scoped-request-key", document_ids=["sql"]
        )
    with pytest.raises(Problem):
        store.create_run(
            sid, "test", "offline", uuid4().hex, document_ids=["unpublished"]
        )
