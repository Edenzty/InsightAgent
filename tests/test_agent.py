import json
from uuid import uuid4
import httpx
import pytest
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, ToolMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from insight_agent.agent import Investigator, Tools, check_answer
from insight_agent.store import Store, Problem


@pytest.fixture
def store(tmp_path):
    return Store(tmp_path / "agent.sqlite3")


def run(store, question="HTTP 401身份认证如何排查", model=None, sid=None):
    sid = sid or store.new_session()["id"]
    r = store.create_run(sid, question, "offline", uuid4().hex)
    return Investigator(store).execute(r["id"], model_override=model)


def test_real_framework_executes_only_local_evidence_tools(store, monkeypatch):
    def forbidden(*args, **kwargs):
        raise AssertionError("network not permitted in offline test")

    monkeypatch.setattr(httpx.Client, "send", forbidden)
    r = run(store)
    assert r["status"] == "SUCCEEDED" and r["result"]["engine"] == "deepagents_scripted"
    assert [t["tool"] for t in r["trace"]] == [
        "get_conversation_context",
        "search_knowledge",
        "read_evidence",
    ]
    assert all(t["status"] == "ok" for t in r["trace"])
    assert store.budget()["used"] == 0


@pytest.mark.parametrize(
    ("question", "decision"),
    [
        ("报错了", "needs_info"),
        ("火星天气预报", "out_of_scope"),
        ("SQL事务和唯一约束怎么用", "answer"),
    ],
)
def test_answer_abstention_and_clarification(store, question, decision):
    r = run(store, question)
    assert r["status"] == "SUCCEEDED" and r["result"]["decision"] == decision


def test_composite_query_and_followup_context(store):
    sid = store.new_session()["id"]
    first = run(store, "BM25怎么检索；真实模型请求预算怎么记录", sid=sid)
    assert sum(t["tool"] == "search_knowledge" for t in first["trace"]) == 2
    second = run(store, "那这个应该怎么检查", sid=sid)
    assert second["context"][-1]["question"] == first["question"]
    actual_query = next(
        t["args"]["query"] for t in second["trace"] if t["tool"] == "search_knowledge"
    )
    assert first["question"] in actual_query


def test_snapshot_is_pinned_before_publish_even_when_job_delayed(store):
    sid = store.new_session()["id"]
    r = store.create_run(sid, "HTTP 401身份认证", "offline", "delayed-run")
    revision = store.stage(
        "http", "全新手册", "# 新文档\n没有旧版本认证排查内容。", "test"
    )
    store.publish("http", revision["revision"], 1)
    result = Investigator(store).execute(r["id"])
    assert result["status"] == "SUCCEEDED"
    assert all(
        e["revision"] == 1
        for e in result["result"]["evidence"]
        if e["document_id"] == "http"
    )


def test_read_arbitrary_or_other_run_evidence_fails(store):
    sid = store.new_session()["id"]
    r = store.create_run(sid, "HTTP 401", "offline", "scope-evidence")
    tools = Tools(r)
    cid = r["snapshot"]["chunks"][0]["chunk_id"]
    with pytest.raises(Problem):
        tools.read_chunks([cid])
    tools.search("HTTP 401")
    known = next(iter(tools.found))
    assert tools.read_chunks([known])["chunks"][0]["chunk_id"] == known


def test_fabricated_quotes_and_unknown_ids_rejected():
    base = {
        "decision": "answer",
        "summary": "资料已找到",
        "questions": [],
        "claims": [
            {"text": "一个建议", "chunk_id": "C-known", "quote": "不存在的引文内容"}
        ],
    }
    with pytest.raises(ValueError):
        check_answer(base, {"C-known": {"text": "真实连续原文内容"}})
    base["claims"][0]["quote"] = "真实连续原文内容"
    with pytest.raises(ValueError):
        check_answer(base, {})
    assert (
        check_answer(base, {"C-known": {"text": "真实连续原文内容"}})["decision"]
        == "answer"
    )


def test_extractive_quote_requires_a_unique_verbatim_answer():
    source = "提交前先校验账户状态，再保存记录。"
    claim = {"text": "校验账户状态", "chunk_id": "C-known", "quote": ""}
    answer = {
        "decision": "answer",
        "summary": "手册已覆盖",
        "claims": [claim],
        "questions": [],
    }
    result = check_answer(answer, {"C-known": {"text": source}})
    assert result["claims"][0]["quote"] == source
    for different_source in ("只有其他内容。", source + source):
        with pytest.raises(ValueError, match="extractive_answer_not_unique"):
            check_answer(answer, {"C-known": {"text": different_source}})


class Broken(BaseChatModel):
    behavior: str = "timeout"

    @property
    def _llm_type(self):
        return "test-broken"

    def bind_tools(self, tools, **kwargs):
        return self

    def _generate(self, messages, **kwargs):
        if self.behavior == "timeout":
            raise TimeoutError("synthetic")
        return ChatResult(
            generations=[ChatGeneration(message=AIMessage(content='{"answer":"fake"}'))]
        )


@pytest.mark.parametrize("behavior", ["timeout", "bad_structure"])
def test_failed_model_is_not_disguised_as_success(store, behavior):
    r = run(store, model=Broken(behavior=behavior))
    assert r["status"] == "FAILED" and r["result"] is None and r["error"]
    with pytest.raises(Problem):
        store.save_note(r["id"])


def test_framework_builtin_write_is_denied(store, tmp_path):
    target = tmp_path / "must-not-exist.txt"

    class Unexpected(BaseChatModel):
        @property
        def _llm_type(self):
            return "test-unexpected"

        def bind_tools(self, tools, **kwargs):
            assert {t.name for t in tools} == {
                "search_knowledge",
                "read_evidence",
                "get_conversation_context",
            }
            return self

        def _generate(self, messages, **kwargs):
            replies = [m for m in messages if isinstance(m, ToolMessage)]
            if not replies:
                msg = AIMessage(
                    content="",
                    tool_calls=[
                        {
                            "name": "write_file",
                            "args": {"file_path": str(target), "content": "bad"},
                            "id": "bad",
                            "type": "tool_call",
                        }
                    ],
                )
            else:
                assert "tool_not_permitted" in replies[-1].content
                msg = AIMessage(
                    content=json.dumps(
                        {
                            "decision": "out_of_scope",
                            "summary": "没有可用资料",
                            "claims": [],
                            "questions": [],
                        }
                    )
                )
            return ChatResult(generations=[ChatGeneration(message=msg)])

    r = run(store, model=Unexpected())
    assert r["status"] == "SUCCEEDED" and not target.exists()


def test_note_export_provenance_and_idempotence(store):
    r = run(store)
    first = store.save_note(r["id"])
    second = store.save_note(r["id"])
    assert (
        first["id"] == second["id"] and second["replayed"] and len(store.notes()) == 1
    )
    assert (
        r["snapshot"]["id"] in first["markdown"]
        and "authored-demo:" in first["markdown"]
    )
