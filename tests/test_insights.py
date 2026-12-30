"""Synthetic requests only. No live providers and no workbench data."""

from datetime import datetime
from fastapi.testclient import TestClient
from api_helpers import await_run
from insight_agent.app import create_app
from insight_agent.insights import LOCAL, OFFLINE_MESSAGES, summarize_tasks
from insight_agent.store import Store

WRITE = {"X-Insight-Local": "1"}


def test_product_counts_distinguish_notes_reviews_and_adoption(tmp_path):
    app = create_app(tmp_path / "profile.db")
    with TestClient(app) as c:
        assert c.get("/api/analytics").json()["tasks"] == 0
        for query in ("days=2", "provider=other", "username=alice"):
            assert c.get("/api/analytics?" + query).status_code == 422
        sid = c.post("/api/sessions", headers=WRITE, json={}).json()["id"]

        def ask(question, key):
            data = {"session_id": sid, "question": question, "request_key": key}
            result = c.post("/api/runs", json=data, headers=WRITE).json()
            assert await_run(c, result["id"])["status"] == "SUCCEEDED"
            return "/api/runs/" + result["id"]

        path = ask("HTTP 403 权限不足怎么排查？", "metric-first")
        assert ask("HTTP 403 权限不足怎么排查？", "metric-first") == path
        refusal = ask("今天我账户余额多少？", "metric-second")
        clarify = ask("报错了怎么办", "metric-third")
        for other in (refusal, clarify):
            assert (
                c.post(
                    other + "/adoption", json={"choice": "used"}, headers=WRITE
                ).status_code
                == 409
            )
        assert c.post(path + "/note", json={}, headers=WRITE).is_success
        for verdict in ("supported", "partially_supported"):
            assert c.post(
                path + "/feedback",
                headers=WRITE,
                json={"verdict": verdict, "comment": "仅自己可见的备注"},
            ).is_success
        assert c.get("/api/analytics").json()["adoption"]["missing"] == 1
        assert c.post(path + "/adoption", json={"choice": "used"}).status_code == 403
        assert (
            c.post(
                path + "/adoption", headers=WRITE, json={"choice": "fake"}
            ).status_code
            == 422
        )
        for choice in ("used", "used", "edited"):
            assert c.post(
                path + "/adoption", headers=WRITE, json={"choice": choice}
            ).json() == {"choice": choice}
        assert c.get(path).json()["adoption"] == "edited"
        response = c.get("/api/analytics?days=30&provider=offline")
        data = response.json()
        assert all(
            s not in response.text
            for s in ("权限不足", "备注", sid, "RUN-", "403", "metric-first")
        )
        assert data["tasks"] == data["status"]["SUCCEEDED"] == 3
        assert data["decisions"] == {
            "answer": 1,
            "needs_info": 1,
            "out_of_scope": 1,
            "unknown": 0,
        }
        assert data["topics"]["troubleshooting"] == 2
        assert data["reasons"]["live_data"] == data["reasons"]["missing_details"] == 1
        assert data["adoption"] == {"used": 0, "edited": 1, "unused": 0, "missing": 0}
        assert data["reviews"]["partially_supported"] == data["notes"] == 1
        assert data["reviews"]["supported"] == 0

        detail = "/api/analytics/tasks"

        def page(group, key, **params):
            reply = c.get(detail, params={"group": group, "key": key, **params})
            assert reply.is_success, reply.text
            return reply.json()

        for group in (
            "topics",
            "decisions",
            "adoption",
            "reviews",
            "reasons",
            "status",
        ):
            for key, total in data[group].items():
                result = page(group, key, days=30, provider="offline")
                assert result["total"] == len(result["items"]) == total
        found = page("attention", "problems")
        assert (
            found
            == page("reviews", "partially_supported")
            == page("adoption", "edited")
        )
        assert found["items"] == [
            {
                "session_id": sid,
                "id": path.split("/")[-1],
                "day": next(k for k, v in data["daily"].items() if v["answers"]),
                "question": "HTTP 403 权限不足怎么排查？",
                "status": "SUCCEEDED",
                "provider": "offline",
            }
        ]
        assert page("adoption", "edited", provider="deepseek")["total"] == 0
        assert page("reasons", "live_data")["items"][0]["id"] == refusal.split("/")[-1]
        assert (
            page("reviews", "missing", offset=1)["items"][0]["id"]
            == refusal.split("/")[-1]
        )
        for extra in (
            "username=alice",
            "days=2",
            "offset=-1",
            "provider=bad",
            "group=notes",
            "key=used",
            "limit=500",
        ):
            params = dict(group="reasons", key="live_data")
            k, value = extra.split("=")
            assert c.get(detail, params={**params, k: value}).status_code == 422
        assert (
            len(data["daily"]) == 30
            and sum(d["tasks"] for d in data["daily"].values()) == 3
        )
        assert c.get("/api/analytics?provider=deepseek").json()["tasks"] == 0
        for _ in range(2):
            assert c.post(
                path + "/adoption", headers=WRITE, json={"choice": "clear"}
            ).is_success
        assert c.get("/api/analytics").json()["adoption"]["missing"] == 1


def test_period_includes_local_midnight_and_more_than_100_tasks(tmp_path):
    store = Store(tmp_path / "volume.db", seed=False)
    sid = store.new_session()["id"]

    def create(i, provider="offline"):
        return store.create_run(sid, "示例问题", provider, f"test-volume-{i}")["id"]

    for i in range(101):
        store.cancel(create(i))
    failed = create("failed")
    store.claim_run(failed)
    store.fail(failed, "offline", [])
    queued = create("pending")
    live = create("mock", "deepseek")
    store.claim_run(live)
    store.complete(
        live,
        {
            "decision": "out_of_scope",
            "engine": "deepagents_deepseek",
            "summary": OFFLINE_MESSAGES["no_evidence"],
        },
        [],
    )
    now = datetime(2026, 5, 7, 10, tzinfo=LOCAL)
    with store.connection(True) as db:
        db.execute("UPDATE runs SET created_at='2026-04-30T16:00:00+00:00'")
        db.execute(
            "UPDATE runs SET created_at='2026-04-30T15:59:59+00:00' WHERE id=?",
            (queued,),
        )
    data = summarize_tasks(store, 7, "all", now=now)
    assert data["tasks"] == 103 and data["status"]["CANCELLED"] == 101
    assert data["status"]["FAILED"] == data["reasons"]["unknown"] == 1
    assert data["status"]["QUEUED"] == 0 and data["daily"]["2026-05-01"]["tasks"] == 103
    assert summarize_tasks(store, 30, "offline", now=now)["status"]["QUEUED"] == 1
    assert sum(data["adoption"].values()) == 0

    from insight_agent.insights import matching_tasks

    def lookup(group, key, offset=0):
        return matching_tasks(store, 7, "all", group, key, offset, now=now)

    first = lookup("status", "CANCELLED")
    last = lookup("status", "CANCELLED", 100)
    assert first["total"] == last["total"] == 101
    assert len(first["items"]) == 10 and len(last["items"]) == 1
    assert lookup("status", "CANCELLED", 110)["items"] == []
    assert first["items"][0]["id"] != last["items"][0]["id"]
    assert lookup("status", "QUEUED")["total"] == 0
    assert lookup("attention", "problems")["items"][0]["id"] == failed
    assert lookup("reasons", "unknown")["items"][0]["id"] == live


def test_low_score_and_empty_search_have_separate_review_paths(tmp_path):
    with TestClient(create_app(tmp_path / "short.db")) as c:
        store = c.app.state.store
        store.stage("blue", "领用规则", "BLUEVALID 凭证凭号领取。")
        store.publish("blue", 1, None)

        def ask(key, question):
            data = {
                "session_id": store.new_session()["id"],
                "document_ids": ["blue"],
                "request_key": "short-guide-" + key,
                "question": question,
            }
            response = c.post("/api/runs", json=data, headers=WRITE)
            run = await_run(c, response.json()["id"])
            assert run["status"] == "SUCCEEDED"
            assert run["result"]["decision"] == "out_of_scope"
            assert run["result"]["claims"] == run["result"]["evidence"] == []
            assert run["offline_reason"] == key
            return run

        weak = ask("weak_evidence", "BLUEVALID 能否续期？")
        missing = ask("no_evidence", "哪里能领到 ZXCQMMX？")
        ask("live_data", "BLUEVALID 现在账户余额是多少？")
        assert not any(t.get("candidates") for t in missing["trace"])
        (candidate,) = next(
            t["candidates"] for t in weak["trace"] if t.get("candidates")
        )
        assert candidate["document_id"] == "blue" and candidate["revision"] == 1
        assert "凭号领取" not in str(weak)
        path = "/api/runs/" + weak["id"]
        exported = c.get(path + "/export").text
        note = c.post(path + "/note", json={}, headers=WRITE).json()["markdown"]
        for text in [exported, note]:
            assert "凭号领取" not in text
            assert "引文存在性已经程序核对" not in text
            assert "## 引用来源" not in text and "没有可引用的结论" in text
        data = c.get("/api/analytics").json()
        assert data["decisions"]["out_of_scope"] == data["tasks"] == 3
        assert data["reasons"]["weak_evidence"] == data["reasons"]["no_evidence"] == 1
        assert data["reasons"]["live_data"] == 1
        page = c.get("/api/analytics/tasks?group=reasons&key=weak_evidence").json()
        assert [row["id"] for row in page["items"]] == [weak["id"]]


def test_partial_answer_keeps_follow_up_without_claiming_unread_sources(tmp_path):
    with TestClient(create_app(tmp_path / "partial.db")) as c:
        body = {
            "session_id": c.app.state.store.new_session()["id"],
            "question": "HTTP 403 权限不足怎么排查？关于 DNS 还能否续期？",
            "request_key": "partial-two-questions",
        }
        rid = c.post("/api/runs", headers=WRITE, json=body).json()["id"]
        run = await_run(c, rid)
        assert run["offline_reason"] == "partial" and run["result"]["evidence"]
        assert any(t.get("candidates") for t in run["trace"])
        export = c.get(f"/api/runs/{rid}/export").text
        assert run["result"]["questions"][0] in export
        assert "## 已读但未引用的资料" in export and "## 引用来源" not in export
        assert "引文存在性已经程序核对" not in export
