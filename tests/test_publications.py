"""Publication checks are separate from the content revision guard."""

from concurrent.futures import ThreadPoolExecutor
import sqlite3
import pytest

from fastapi.testclient import TestClient

from insight_agent.app import create_app
from insight_agent.store import Store, Problem

WRITE = {"X-Insight-Local": "1"}


@pytest.fixture
def client(tmp_path):
    with TestClient(create_app(tmp_path / "api.sqlite3")) as connection:
        yield connection


def test_stale_publish_does_not_restore_or_override_republication(client):
    path = "/api/documents/http"

    def head():
        return next(
            doc for doc in client.get("/api/documents").json() if doc["id"] == "http"
        )

    current = head()
    client.post(
        "/api/documents",
        headers=WRITE,
        json={"id": "http", "title": "新手册", "content": "第二版"},
    ).raise_for_status()
    assert head()["publication_version"] == current["publication_version"]

    def status(action, version, **fields):
        return client.post(
            path + "/" + action,
            headers=WRITE,
            json={"expected_publication": version, "expected_active": 1, **fields},
        )

    first = current["publication_version"]
    status("retire", first).raise_for_status()
    assert head()["retired"]
    stale = status("publish", first, revision=2)
    assert stale.status_code == 409
    assert stale.json()["error"] == "publication_changed"
    assert head()["retired"] and head()["publication_version"] == first + 1
    status("publish", first + 1, revision=1).raise_for_status()
    assert not head()["retired"]
    assert status("publish", first, revision=2).status_code == 409
    assert status("retire", first).status_code == 409
    status("publish", first + 2, revision=1).raise_for_status()
    assert head()["publication_version"] == first + 2
    status("publish", first + 2, revision=2).raise_for_status()
    client.post(
        path + "/publish",
        headers=WRITE,
        json={"expected_active": 2, "expected_publication": first + 3, "revision": 1},
    ).raise_for_status()
    history = client.get(path + "/publications").json()["items"]
    assert [event["action"] for event in history] == [
        "rollback",
        "publish",
        "restore",
        "retire",
        "publish",
    ]
    assert [(e["before_revision"], e["after_revision"]) for e in history] == [
        (2, 1),
        (1, 2),
        (None, 1),
        (1, None),
        (None, 1),
    ]
    assert "新手册" not in str(history) and "第二版" not in str(history)


def test_only_one_concurrent_publication_wins(tmp_path):
    path = tmp_path / "store.db"
    store = Store(path, seed=False)
    for i in range(1, 4):
        store.stage("manual", "标题", f"正文 {i}")
    store.publish("manual", 1, None, expected_publication=0)

    def save(rev):
        try:
            if rev is None:
                store.retire("manual", 1, expected_publication=1)
            else:
                store.publish("manual", rev, 1, expected_publication=1)
            return "ok"
        except Problem as exc:
            return exc.code

    with ThreadPoolExecutor(3) as pool:
        statuses = list(pool.map(save, [None, 2, 3]))
    assert statuses.count("ok") == 1 and statuses.count("publication_changed") == 2
    restored = Store(path, seed=False)
    assert restored.documents()[0]["publication_version"] == 2
    assert len(restored.publications("manual")["items"]) == 2


def test_old_library_starts_without_invented_events(tmp_path):
    path = tmp_path / "old.db"
    with sqlite3.connect(path) as db:
        db.execute(
            "CREATE TABLE documents(id TEXT PRIMARY KEY, title TEXT NOT NULL, active_revision INTEGER, retired INTEGER NOT NULL DEFAULT 0)"
        )
        db.execute("INSERT INTO documents VALUES('old','旧版',1,0)")
    store = Store(path, seed=False)
    store.stage("old", "旧版", "保留原文")
    assert store.documents()[0]["publication_version"] == 0
    assert store.publications("old") == {"items": [], "next_before": None}
    with pytest.raises(Problem, match="publication_changed"):
        store.retire("old", 1, expected_publication=3)
    for i in range(12):
        store.retire("old", 1)
        store.publish("old", 1, 1)
    first = store.publications("old")
    assert len(first["items"]) == 20 and first["next_before"] == 5
    last = store.publications("old", before=first["next_before"])
    assert [row["version"] for row in last["items"]] == [4, 3, 2, 1]
    assert last["next_before"] is None
    with pytest.raises(Problem, match="document_not_found"):
        store.publications("missing")
