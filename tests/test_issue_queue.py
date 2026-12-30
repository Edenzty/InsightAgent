from fastapi.testclient import TestClient
from insight_agent.app import create_app

WRITE = {"X-Insight-Local": "1"}


def test_review_queue_tracks_current_issues_and_keeps_old_opinions(tmp_path):
    path = tmp_path / "queue.db"
    with TestClient(create_app(path)) as client:
        store = client.app.state.store

        def task(key):
            rid = store.create_run(
                store.new_session()["id"], "问题 " + key, "offline", key
            )["id"]
            assert store.claim_run(rid)
            return rid

        bad = task("review-task")
        store.complete(bad, {"claims": []}, [])
        failed = task("failed-task")
        store.fail(failed, "synthetic", [])
        assert [r["id"] for r in client.get("/api/issues").json()] == [failed]
        route = f"/api/runs/{bad}"
        for verdict in ["unsupported", "unsupported", "partially_supported"]:
            response = client.post(
                route + "/feedback",
                headers=WRITE,
                json={"verdict": verdict, "comment": "note"},
            )
            assert response.status_code == 200
        issues = client.get("/api/issues").json()
        assert {r["id"]: r["reason"] for r in issues} == {
            bad: "partially_supported",
            failed: "failed",
        }
        assert all("snapshot" not in r and "result" not in r for r in issues)
        store.retry(failed)
        assert store.claim_run(failed)
        store.complete(failed, {"claims": []}, [])
        assert len(store.issues()) == 1
        store.review(bad, "supported", "原文已确认")
        assert not store.issues()
    with TestClient(create_app(path)) as client:
        detail = client.get(route).json()
        assert [f["verdict"] for f in detail["past_feedback"]] == [
            "partially_supported",
            "unsupported",
        ]
        assert all(
            f["result_hash"] == detail["feedback"]["result_hash"]
            for f in detail["past_feedback"]
        )
        assert not client.get("/api/issues").json()
