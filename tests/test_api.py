import time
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
    for _ in range(100):
        record = client.get("/api/runs/" + rid).json()
        if record["status"] in {"SUCCEEDED", "FAILED"}:
            break
        time.sleep(0.02)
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
