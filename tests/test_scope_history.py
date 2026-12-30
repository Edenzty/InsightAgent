"""Context isolation for new requests. Never send a live model request."""

from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from insight_agent.app import create_app
from insight_agent.store import Store


@pytest.fixture
def store(tmp_path):
    return Store(tmp_path / "scopes.sqlite3")


def finish(store, sid, question, documents=None, provider="offline"):
    run = store.create_run(sid, question, provider, uuid4().hex, document_ids=documents)
    assert store.claim_run(run["id"])
    result = {"snapshot_id": run["snapshot"]["id"], "summary": "prior " + question}
    store.complete(run["id"], result, [])
    return store.run(run["id"])


def test_history_stops_at_scope_change_without_skipping_back(store):
    sid = store.new_session()["id"]
    first = finish(store, sid, "SQL 事务", ["sql"])
    other = finish(store, sid, "HTTP 401", ["http"])
    assert not other["context"]
    back = finish(store, sid, "那这个呢", ["sql"])
    assert not back["context"]
    follow = finish(store, sid, "如何回滚", ["sql", "sql"])
    assert [r["question"] for r in follow["context"]] == ["那这个呢"]
    assert store.run(first["id"]) == first


@pytest.mark.parametrize("boundary", ["publish", "retire", "provider"])
def test_updated_or_offline_turns_do_not_enter_new_context(store, boundary):
    sid = store.new_session()["id"]
    finish(store, sid, "旧资料")
    if boundary == "retire":
        store.retire("http", 1)
    if boundary == "publish":
        store.stage("http", "新版手册", "# HTTP\n新版说明已经更改。")
        store.publish("http", 2, 1)
    run = store.create_run(
        sid,
        "这个怎么用",
        "deepseek" if boundary == "provider" else "offline",
        uuid4().hex,
    )
    assert run["context"] == []
    assert store.budget()["used"] == 0


def test_only_changes_to_selected_documents_reset_history(store):
    sid = store.new_session()["id"]
    for question in ["一", "二", "三"]:
        finish(store, sid, question, ["http"])
    store.retire("sql", 1)
    follow = finish(store, sid, "四", ["http"])
    assert [r["question"] for r in follow["context"]] == ["二", "三"]


def test_search_and_task_share_scoped_snapshot_and_reject_expired_selection(tmp_path):
    with TestClient(create_app(tmp_path / "scope.db")) as client:
        store = client.app.state.store
        sid = store.new_session()["id"]
        scoped = store.create_run(
            sid, "HTTP 401", "offline", "scope-lookup", document_ids=["http"]
        )
        headers = {"X-Insight-Local": "1"}
        query = {"query": "HTTP 401", "document_ids": ["http"]}
        response = client.post("/api/search", json=query, headers=headers)
        assert response.json()["snapshot_id"] == scoped["snapshot"]["id"]
        store.retire("http", 1)
        for path in ["/api/search", "/api/search/compare"]:
            response = client.post(path, json=query, headers=headers)
            assert response.status_code == 422
            assert response.json()["error"] == "document_scope_not_published"
