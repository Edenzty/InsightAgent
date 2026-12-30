import tomllib
from pathlib import Path
from insight_agent import __version__
import pytest
from fastapi.testclient import TestClient
from insight_agent.app import create_app
from insight_agent.agent import Investigator
from api_helpers import await_run
from test_recovery import fail_after_read

WRITE = {"X-Insight-Local": "1"}


@pytest.fixture
def client(tmp_path):
    with TestClient(create_app(tmp_path / "api-v3.sqlite3")) as client:
        yield client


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
    assert run["usage"]["registered"] == 0 and run["usage"]["estimated_cny"] == "0"
    assert all(c["elapsed_ms"] >= 0 for c in run["usage"]["calls"])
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
    spec = Path(__file__).resolve().parents[1] / "pyproject.toml"
    version = tomllib.loads(spec.read_text("utf-8"))["project"]["version"]
    assert client.get("/api/config").json()["version"] == __version__ == version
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


def test_diff_counts_content_starting_with_repeated_signs(client):
    for content in ["# Guide\n--old text", "# Guide\n++new text"]:
        response = client.post(
            "/api/documents",
            json={"id": "signs", "title": "Guide", "content": content},
            headers=WRITE,
        )
        assert response.status_code == 200
    diff = client.get("/api/documents/signs/diff?from_revision=1&to_revision=2").json()
    assert diff["added_lines"] == diff["removed_lines"] == 1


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


def test_search_sources_and_saved_answer_use_the_original_revision(client):
    question = "HTTP 403 权限不足怎样排查账号角色、资源归属和接口权限配置？"
    search = {"query": question, "document_ids": ["http"]}
    original = client.post("/api/search", json=search, headers=WRITE).json()["results"][
        0
    ]
    assert original["title"] == "HTTP 接口排查手册"
    assert original["source"] == "authored-demo:http.md"
    original_position = {
        "section_path": [original["title"], "403 权限不足"],
        "start_line": 7,
        "end_line": 7,
    }
    assert original["location"] == original_position
    href = f"/api/documents/http/revisions/1/sources/{original['chunk_id']}"
    original_excerpt = client.get(href).json()
    assert original_excerpt["location"] == original_position
    assert (
        original_excerpt["lines"][7 - original_excerpt["first_line"]]
        == original["text"]
    )

    session = client.post("/api/sessions", json={}, headers=WRITE).json()["id"]
    created = client.post(
        "/api/runs",
        json={
            "session_id": session,
            "question": question,
            "request_key": "source-version-regression",
            "document_ids": ["http"],
        },
        headers=WRITE,
    ).json()
    run = await_run(client, created["id"])
    assert run["status"] == "SUCCEEDED"
    assert any(c["chunk_id"] == original["chunk_id"] for c in run["result"]["claims"])
    feedback = client.post(
        f"/api/runs/{run['id']}/feedback",
        json={"verdict": "supported"},
        headers=WRITE,
    ).json()

    previous = client.get("/api/documents/http").json()["revisions"][0]
    staged = client.post(
        "/api/documents",
        json={
            "id": "http",
            "title": previous["title"],
            "source": "local-file:http-v2.md",
            "content": "\n\n" + previous["content"],
        },
        headers=WRITE,
    ).json()
    assert staged["revision"] == 2
    assert (
        client.post(
            "/api/documents/http/publish",
            json={"revision": 2, "expected_active": 1},
            headers=WRITE,
        ).status_code
        == 200
    )
    newest = client.post("/api/search", json=search, headers=WRITE).json()["results"][0]
    assert newest["revision"] == 2 and newest["location"]["start_line"] == 9
    assert client.get(href).json() == original_excerpt
    assert client.get(href.replace("revisions/1", "revisions/2")).status_code == 404
    saved = client.get(f"/api/runs/{run['id']}").json()
    assert saved["result"] == run["result"]
    assert saved["feedback"]["result_hash"] == feedback["result_hash"]
    assert saved["source_locations"][original["chunk_id"]] == original_position


def test_repeated_sections_open_the_selected_occurrence(client):
    content = "# 总说明\n## 部署甲\n### 上线\n发布确认\n\n## 部署乙\n### 上线\n发布确认"
    draft = client.post(
        "/api/documents",
        json={"id": "repeat", "title": "总说明", "content": content},
        headers=WRITE,
    ).json()
    first, second = draft["preview"]
    assert first["chunk_id"] == second["chunk_id"]
    assert {c["location"]["start_line"] for c in (first, second)} == {4, 8}
    href = f"/api/documents/repeat/revisions/1/sources/{first['chunk_id']}"
    assert client.get(href).status_code == 409
    for selected in (first, second):
        location = selected["location"]
        line = location["start_line"]
        excerpt = client.get(href, params={"start_line": line}).json()
        assert excerpt["location"] == location
        assert excerpt["lines"][line - excerpt["first_line"]] == "发布确认"
