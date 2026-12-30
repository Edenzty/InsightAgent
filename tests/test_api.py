from api_helpers import await_run
import pytest
from fastapi.testclient import TestClient
from insight_agent.app import create_app

WRITE = {"X-Insight-Local": "1"}


@pytest.fixture
def client(tmp_path):
    with TestClient(create_app(tmp_path / "api.sqlite3")) as client:
        yield client


def test_api_background_task_and_idempotent_note(client):
    sid = client.post("/api/sessions", json={}, headers=WRITE).json()["id"]
    body = {
        "session_id": sid,
        "question": "HTTP 401权限认证怎么排查",
        "request_key": "api-request-key",
    }
    r = client.post("/api/runs", json=body, headers=WRITE)
    assert r.status_code == 200
    rid = r.json()["id"]
    assert client.post("/api/runs", json=body, headers=WRITE).json()["id"] == rid
    record = await_run(client, rid)
    assert record["status"] == "SUCCEEDED" and "chunks" not in record["snapshot"]
    assert client.get("/api/runs/" + rid + "/export").status_code == 200
    assert not client.post("/api/runs/" + rid + "/note", json={}, headers=WRITE).json()[
        "replayed"
    ]
    assert client.post("/api/runs/" + rid + "/note", json={}, headers=WRITE).json()[
        "replayed"
    ]


def test_input_origin_and_live_boundaries(client):
    assert client.post("/api/sessions", json={}).status_code == 403
    assert (
        client.post(
            "/api/sessions", json={}, headers=WRITE | {"Origin": "https://example.com"}
        ).status_code
        == 403
    )
    sid = client.post("/api/sessions", json={}, headers=WRITE).json()["id"]
    body = {
        "session_id": sid,
        "question": "HTTP 401",
        "request_key": "api-live-request",
        "provider": "deepseek",
    }
    assert client.post("/api/runs", json=body, headers=WRITE).status_code == 403
    body["provider"] = "offline"
    body["snapshot"] = {}
    assert client.post("/api/runs", json=body, headers=WRITE).status_code == 422
    assert client.get("/api/config").json()["budget"]["used"] == 0


def test_static_page_and_document_import(client):
    response = client.get("/")
    assert response.status_code == 200 and "InsightAgent" in response.text
    assert "frame-ancestors" in response.headers["content-security-policy"]
    imported = client.post(
        "/api/documents",
        json={
            "id": "personal",
            "title": "个人笔记",
            "content": "# 标题\n个人新资料内容，等待发布。",
        },
        headers=WRITE,
    )
    assert imported.status_code == 200 and imported.json()["preview"]
    row = client.get("/api/documents/personal").json()
    assert row["active_revision"] is None
    assert (
        client.post(
            "/api/documents/personal/publish",
            json={"revision": 1, "expected_active": None},
            headers=WRITE,
        ).status_code
        == 200
    )


def test_checked_draft_retries_and_conflicts(client):
    path = "/api/documents"
    data = dict(id="sample", title="一册", content="第一版", expected_latest=0)

    def stage(**changes):
        return client.post(path, json=data | changes, headers=WRITE)

    assert stage().json()["revision"] == 1
    assert stage().json()["unchanged"] is True
    for invalid in (-1, True, "1"):
        assert stage(expected_latest=invalid).status_code == 422
    for changes in ({"content": "其他手册"}, {"expected_latest": 9}):
        response = stage(**changes)
        assert response.status_code == 409
        assert response.json()["error"] == "latest_revision_changed"
    assert stage(content="第二版", expected_latest=1).json()["revision"] == 2
    assert stage(content="迟到", expected_latest=1).status_code == 409
    doc = client.get(path + "/sample").json()
    assert [r["content"] for r in doc["revisions"]] == ["第二版", "第一版"]
    assert doc["active_revision"] is None
    assert stage(id="new", expected_latest=1).status_code == 409
    assert client.get(path + "/new").status_code == 404


def test_revision_view_reads_only_the_selected_entry(client):
    data = dict(id="pick", title="流程", content="正文 A", source="local-file:A.pdf")
    assert client.post("/api/documents", json=data, headers=WRITE).status_code == 200
    newer = data | {"content": "正文 B", "source": "local-file:B.pdf"}
    client.post("/api/documents", json=newer, headers=WRITE).raise_for_status()
    path = "/api/documents/pick/revisions/"
    first = client.get(path + "1")
    assert first.status_code == 200
    result = first.json()
    assert result["document_id"] == "pick" and result["revision"] == 1
    assert result["source"] == data["source"] and result["content"] == "正文 A"
    assert result["latest_revision"] == 2
    assert "B.pdf" not in first.text and "revisions" not in result
    for missing in ("0", "3", str(2**63)):
        assert client.get(path + missing).status_code == 404


def test_comparing_two_revisions_does_not_load_entire_history(client, monkeypatch):
    for number in range(1, 6):
        client.post(
            "/api/documents",
            json={"id": "review", "title": "手册", "content": f"正文 {number}"},
            headers=WRITE,
        ).raise_for_status()

    def fail(*args):
        raise AssertionError("should read only the two selected revisions")

    monkeypatch.setattr(client.app.state.store, "document", fail)
    response = client.get("/api/documents/review/diff?from_revision=1&to_revision=5")
    response.raise_for_status()
    changes = response.json()["diff"]
    assert "-正文 1" in changes and "+正文 5" in changes and "正文 2" not in changes
