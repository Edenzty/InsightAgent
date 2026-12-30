"""The product must work offline without Ollama. All model responses here are fakes."""

from concurrent.futures import ThreadPoolExecutor
import json
from threading import Event

import httpx
import pytest
from fastapi.testclient import TestClient

from api_helpers import await_run
from insight_agent import local_review
from insight_agent.app import create_app
from insight_agent.store import Problem


WRITE = {"X-Insight-Local": "1"}
FACT = "入场券遗失后，请携带身份证到服务台补办。"
QUESTION = "入场券遗失补办需要预约吗？"


def submit(client, question=QUESTION):
    db = client.app.state.store
    db.stage("tickets", "场馆入场券", FACT)
    db.publish("tickets", 1, None)
    db.stage("other", "其他资料", "其他资料不发送给模型。")
    db.publish("other", 1, None)
    sid = client.post("/api/sessions", headers=WRITE, json={}).json()["id"]
    created = client.post(
        "/api/runs",
        headers=WRITE,
        json={
            "session_id": sid,
            "question": question,
            "request_key": "personal-review",
        },
    ).json()
    return await_run(client, created["id"])


def record():
    return {
        "provider": "offline",
        "status": "SUCCEEDED",
        "question": QUESTION,
        "result": {
            "engine": "deepagents_scripted",
            "decision": "answer",
            "claims": [{"text": FACT, "quote": FACT, "chunk_id": "C-ticket"}],
            "evidence": [{"chunk_id": "C-ticket", "text": FACT + "未引用的其余内容"}],
        },
    }


@pytest.mark.parametrize(
    "override",
    [
        {"status": "RUNNING"},
        {"provider": "deepseek"},
        {"question": "手续费是多少？在哪儿补办？"},
        {"question": "刚才这个呢？", "context": [{"question": "上一位访客咨询内容"}]},
    ],
)
def test_only_one_complete_offline_question(override):
    assert not local_review.eligible(record() | override)


@pytest.mark.parametrize("field", ["quote", "text"])
def test_never_send_an_unmatched_excerpt(field):
    run = record()
    run["result"]["claims"][0][field] = "未定位的信息"
    assert not local_review.eligible(run)


def mock_service(monkeypatch, body, **model_details):
    calls = []
    entry = {
        "name": "qwen3.5:4b",
        "details": {"format": "gguf"},
        "size": 123,
        **model_details,
    }

    def transport(request):
        assert str(request.url).startswith("http://127.0.0.1:11434/")
        calls.append(request)
        if request.url.path == "/api/tags":
            return httpx.Response(200, json={"models": [entry]})
        assert request.url.path == "/api/chat"
        if body == "timeout":
            raise httpx.ReadTimeout("private debug text")
        return httpx.Response(
            200, json={"message": {"content": json.dumps(body, ensure_ascii=False)}}
        )

    original = httpx.Client

    def factory(**opts):
        assert not opts["trust_env"] and not opts["follow_redirects"]
        return original(transport=httpx.MockTransport(transport), **opts)

    monkeypatch.setattr(local_review.httpx, "Client", factory)
    return calls


@pytest.mark.parametrize(
    "body,expected",
    [
        ({"source": 0, "answer": ""}, {"status": "insufficient"}),
        (
            {"source": 1, "answer": "服务台"},
            {"status": "located", "number": 1, "phrase": "服务台"},
        ),
        ({"source": 1, "answer": "免费"}, {"status": "unverified"}),
        ({"source": 1, "answer": "未引用的其余内容"}, {"status": "unverified"}),
        ({"source": 2, "answer": "服务台"}, {"status": "unverified"}),
        ({"source": True, "answer": "服务台"}, {"status": "unverified"}),
        ({"source": 1, "answer": ""}, {"status": "unverified"}),
    ],
)
def test_review_only_quotes_exact_displayed_words(monkeypatch, body, expected):
    requests = mock_service(monkeypatch, body)
    assert local_review.review(record()) == expected
    assert len(requests) == 2
    sent = json.loads(requests[1].content)
    assert json.loads(sent["messages"][-1]["content"]) == {
        "question": QUESTION,
        "passages": {"1": FACT},
    }


@pytest.mark.parametrize(
    "entry",
    [
        {"remote_host": "elsewhere"},
        {"remote_model": "elsewhere"},
        {"size": 0},
        {"name": "other"},
    ],
)
def test_no_network_fallback_or_download(monkeypatch, entry):
    calls = mock_service(monkeypatch, {}, **entry)
    with pytest.raises(Problem, match="review_model_missing"):
        local_review.review(record())
    assert len(calls) == 1 and calls[0].method == "GET"


def test_timeout_is_not_evidence(monkeypatch):
    mock_service(monkeypatch, "timeout")
    with pytest.raises(Problem, match="review_unavailable"):
        local_review.review(record())


def test_exact_words_from_the_wrong_schedule_are_not_suggested(monkeypatch):
    mock_service(monkeypatch, {"source": 1, "answer": "北门"})
    claim = {"chunk_id": "C-gate", "quote": "工作日班车从西门发车，周末改从北门发车。"}
    run = record()
    run["result"]["claims"] = [claim | {"text": claim["quote"]}]
    run["result"]["evidence"] = [{"chunk_id": "C-gate", "text": claim["quote"]}]
    run["question"] = "工作日班车从哪个门发车？"
    assert local_review.review(run) == {"status": "condition_mismatch"}
    run["question"] = "周六班车从哪个门发车？"
    assert local_review.review(run) == {
        "status": "located",
        "number": 1,
        "phrase": "北门",
    }


def test_opt_in_is_personal_only(tmp_path):
    with pytest.raises(ValueError, match="personal mode only"):
        create_app(team_root=tmp_path, local_review=True)
    with TestClient(create_app(tmp_path / "default.db")) as client:
        original = submit(client)
        assert not original["local_review_available"]
        path = "/api/runs/" + original["id"] + "/local-review"
        assert client.post(path, headers=WRITE).status_code == 404


def test_no_write_no_implicit_call_and_retry_after_error(tmp_path, monkeypatch):
    calls = []

    def fake(run):
        calls.append(run["id"])
        if len(calls) == 1:
            raise Problem("review_unavailable", 503)
        return {"status": "insufficient"}

    monkeypatch.setattr(local_review, "review", fake)
    with TestClient(create_app(tmp_path / "user.db", local_review=True)) as client:
        original = submit(client)
        assert original["local_review_available"] and not calls
        path = "/api/runs/" + original["id"]
        check = path + "/local-review"
        before = client.get(path + "/export").text
        assert client.post(check).status_code == 403
        assert (
            client.post(
                check, headers=WRITE | {"origin": "http://example.com"}
            ).status_code
            == 403
        )
        assert client.post(check, headers=WRITE).status_code == 503
        assert client.post(check, headers=WRITE).json() == {"status": "insufficient"}
        assert calls == [original["id"]] * 2
        assert client.get(path + "/export").text == before
        assert client.get(path).json()["result"] == original["result"]
        assert client.app.state.store.budget()["used"] == 0


def test_edition_changed_during_review_and_no_duplicate_work(tmp_path, monkeypatch):
    started, release = Event(), Event()

    def wait_for_new_version(run):
        started.set()
        assert release.wait(10)
        return {"status": "located", "number": 1, "phrase": "服务台"}

    monkeypatch.setattr(local_review, "review", wait_for_new_version)
    with (
        TestClient(create_app(tmp_path / "user.db", local_review=True)) as client,
        ThreadPoolExecutor() as pool,
    ):
        run = submit(client)
        db = client.app.state.store
        path = "/api/runs/" + run["id"]
        check = path + "/local-review"
        pending = pool.submit(client.post, check, headers=WRITE)
        try:
            assert started.wait(5)
            assert client.post(check, headers=WRITE).json() == {"error": "review_busy"}
            db.stage("tickets", "场馆入场券", "请联系自助窗口办理。")
            db.publish("tickets", 2, 1)
        finally:
            release.set()
        assert pending.result().json() == {"error": "review_not_available"}
        assert not client.get(path).json()["local_review_available"]
        assert client.post(check, headers=WRITE).status_code == 409
