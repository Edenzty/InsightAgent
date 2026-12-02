import time
import pytest
from fastapi.testclient import TestClient
from insight_agent.app import create_app
from insight_agent.agent import Investigator
from test_recovery import fail_after_read

WRITE = {"X-Insight-Local": "1"}


@pytest.fixture
def client(tmp_path):
    with TestClient(create_app(tmp_path / "api-v3.sqlite3")) as client:
        yield client


def await_run(client, rid):
    for _ in range(150):
        run = client.get("/api/runs/" + rid).json()
        if run["status"] not in {"QUEUED", "RUNNING"}:
            return run
        time.sleep(0.02)
    pytest.fail("background run timeout")


def test_events_feedback_and_checkpoint_are_exposed(client):
    sid = client.post("/api/sessions", json={}, headers=WRITE).json()["id"]
    created = client.post(
        "/api/runs",
        json={
            "session_id": sid,
            "question": "HTTP401身份认证排查",
            "request_key": "v3-events-request",
        },
        headers=WRITE,
    ).json()
    run = await_run(client, created["id"])
    assert run["status"] == "SUCCEEDED" and run["result"]["checkpoint_id"]
    assert len(run["attempts"]) == 1
    events = client.get("/api/runs/" + run["id"] + "/events").json()
    assert any(e["kind"] == "tool_finished" for e in events)
    assert (
        client.get(
            "/api/runs/" + run["id"] + "/events?after=" + str(events[-1]["sequence"])
        ).json()
        == []
    )
    feedback = client.post(
        "/api/runs/" + run["id"] + "/feedback",
        json={"verdict": "supported", "comment": "人工核对引文与主张"},
        headers=WRITE,
    )
    assert feedback.status_code == 200 and feedback.json()["result_hash"]
    assert (
        client.get("/api/runs/" + run["id"]).json()["feedback"]["verdict"]
        == "supported"
    )
    assert client.get("/api/runs/" + run["id"] + "/events?after=-1").status_code == 422


def test_semantic_unavailable_and_document_diff_are_explicit(client):
    assert client.get("/api/config").json()["version"] == "0.3.0"
    assert (
        client.post(
            "/api/search/compare", json={"query": "身份认证"}, headers=WRITE
        ).status_code
        == 422
    )
    for content in ["# 手册\n旧版行为。\n", "# 手册\n新的行为。\n另外增加一行。"]:
        assert (
            client.post(
                "/api/documents",
                json={"id": "diff-guide", "title": "手册", "content": content},
                headers=WRITE,
            ).status_code
            == 200
        )
    diff = client.get(
        "/api/documents/diff-guide/diff?from_revision=1&to_revision=2"
    ).json()
    assert diff["added_lines"] == 2 and diff["removed_lines"] == 1
    assert "-旧版行为。" in diff["diff"] and "+新的行为。" in diff["diff"]
    assert (
        client.get(
            "/api/documents/diff-guide/diff?from_revision=1&to_revision=99"
        ).status_code
        == 404
    )


def test_api_resume_reuses_real_checkpoint_and_cancel_is_terminal(client):
    store = client.app.state.store
    sid = store.new_session()["id"]
    run = store.create_run(
        sid, "HTTP 401身份认证怎么排查", "offline", "resume-through-api"
    )
    Investigator(store).execute(run["id"], fail_after_read(run))
    assert (
        client.post(
            "/api/runs/" + run["id"] + "/retry", json={}, headers=WRITE
        ).status_code
        == 200
    )
    completed = await_run(client, run["id"])
    assert completed["status"] == "SUCCEEDED" and completed["result"]["resumed"]
    assert len(completed["trace"]) == 3 and len(completed["attempts"]) == 2
    queued = store.create_run(sid, "SQL事务如何回滚", "offline", "cancel-through-api")
    assert (
        client.post(
            "/api/runs/" + queued["id"] + "/cancel", json={}, headers=WRITE
        ).json()["status"]
        == "CANCELLED"
    )
    assert (
        client.post(
            "/api/runs/" + queued["id"] + "/retry", json={}, headers=WRITE
        ).status_code
        == 409
    )
