"""Local synthetic team, using the same HTTP operations as the workbench."""

from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from api_helpers import await_run
from insight_agent import team_cli
from insight_agent.app import create_app
from insight_agent.directory import Directory

WRITE = {"X-Insight-Local": "1"}


def sign_in(client, key):
    response = client.post(
        "/api/auth/login", headers=WRITE | {"Authorization": "Bearer " + key}
    )
    assert response.status_code == 200, response.text
    return WRITE | {"Authorization": "Bearer " + response.json()["token"]}


@pytest.fixture
def team(tmp_path):
    directory = Directory(tmp_path / "team")
    keys = [
        directory.grant(user, department, role)
        for user, department, role in [
            ("alice", "support", "editor"),
            ("bob", "support", "reader"),
            ("carol", "hr", "editor"),
        ]
    ]
    with TestClient(create_app(team_root=directory.root)) as client:
        actors = [sign_in(client, key) for key in keys]
        yield client, directory, actors


def publish(c, headers, text, doc="guide"):
    stage = c.post(
        "/api/documents",
        json={
            "id": doc,
            "title": text,
            "content": "# " + text + "\n## 排查流程\n" + text,
        },
        headers=headers,
    )
    assert stage.status_code == 200, stage.text
    rev = stage.json()["revision"]
    response = c.post(
        f"/api/documents/{doc}/publish",
        json={"revision": rev, "expected_active": None if rev == 1 else rev - 1},
        headers=headers,
    )
    assert response.status_code == 200, response.text
    return stage.json()["preview"][0]["chunk_id"]


def payload(c, h, key="reused-across-users", doc="http"):
    sid = c.post("/api/sessions", json={}, headers=h).json()["id"]
    return {
        "question": "HTTP 403 权限不足怎么排查？",
        "session_id": sid,
        "request_key": key,
        "document_ids": [doc],
    }


def submit(c, h, body):
    r = c.post("/api/runs", json=body, headers=h)
    assert r.status_code == 200, r.text
    return r.json()["id"]


def test_readme_team_walkthrough(tmp_path, monkeypatch):
    """Exercise the real demo roles and the exact synthetic manual in TEAM_ACCESS."""
    guide = Path(__file__).parents[1] / "docs" / "TEAM_ACCESS.md"
    content = guide.read_text("utf-8").split("~~~markdown\n", 1)[1].split("\n~~~", 1)[0]
    title = content.splitlines()[0].removeprefix("# ")
    doc = "training-team"
    url = "/api/documents/" + doc
    question = "技术支持收到故障登记后应在几分钟内处理？"
    keys = {}

    def grant(directory, username, department, role):
        keys[username] = directory.grant(username, department, role)

    def exercise(directory, args):
        with TestClient(create_app(team_root=directory.root)) as c:
            lin, mei, chen = (sign_in(c, keys[name]) for name in ("lin", "mei", "chen"))
            manual = {"id": doc, "title": title, "content": content}
            assert c.post("/api/documents", json=manual, headers=lin).status_code == 200
            assert c.get(url, headers=mei).status_code == 404
            publish = {"revision": 1, "expected_active": None}
            assert (
                c.post(url + "/publish", json=publish, headers=mei).status_code == 403
            )
            assert (
                c.post(url + "/publish", json=publish, headers=lin).status_code == 200
            )
            assert title in c.get(url, headers=mei).text
            assert c.get(url, headers=chen).status_code == 404

            request = payload(c, chen, doc=doc) | {"question": question}
            assert c.post("/api/runs", json=request, headers=chen).status_code == 422
            del request["document_ids"]
            other = await_run(c, submit(c, chen, request), chen)
            assert other["status"] == "SUCCEEDED"
            assert title not in str(other) and "16 分钟" not in str(other)

            scoped = payload(c, mei, doc=doc) | {"question": question}
            rid = submit(c, mei, scoped)
            assert await_run(c, rid, mei)["status"] == "SUCCEEDED"
            task = "/api/runs/" + rid
            assert c.post(task + "/note", json={}, headers=mei).status_code == 200
            assert "16 分钟" in c.get(task + "/export", headers=mei).text
            for actor in (lin, chen):
                assert c.get("/api/notes", headers=actor).json() == []
                assert c.get(task + "/export", headers=actor).status_code == 404

            retired = c.post(url + "/retire", json={"expected_active": 1}, headers=lin)
            assert retired.status_code == 200
            assert c.get(task, headers=mei).status_code == 404
            assert c.get(task + "/export", headers=mei).status_code == 404
            assert c.post(task + "/retry", json={}, headers=mei).status_code == 404
            assert c.get("/api/notes", headers=mei).json() == []
            return True

    # Keep the CLI's account definitions and temporary directory. Replace the
    # interactive session and key printing with an in-process HTTP client.
    monkeypatch.setattr(team_cli, "issue", grant)
    ran = []
    monkeypatch.setattr(
        team_cli, "serve", lambda d, args: ran.append(exercise(d, args))
    )
    team_cli.run(SimpleNamespace(root=tmp_path, action="demo"))
    assert ran == [True]


def test_team_requires_issued_session_and_rejects_untrusted_scope(team):
    c, d, (a, b, _) = team
    for route in [
        "config",
        "sessions",
        "documents",
        "runs",
        "notes",
        "issues",
        "evaluations",
        "runs/guess",
    ]:
        assert (
            c.get(
                "/api/" + route, headers={"X-User": "alice", "X-Department": "support"}
            ).status_code
            == 401
        )
    assert c.post("/api/auth/login", headers=WRITE).status_code == 401
    assert (
        c.post(
            "/api/auth/login", headers=WRITE | {"Origin": "http://other"}
        ).status_code
        == 403
    )
    assert (
        c.post(
            "/api/search", headers=b, json={"query": "测试", "department": "hr"}
        ).status_code
        == 422
    )
    me = c.get(
        "/api/config", headers=b | {"X-Role": "editor", "X-Department": "hr"}
    ).json()
    assert me["account"] == {
        "username": "bob",
        "role": "reader",
        "department": "support",
    }
    assert "workspace" not in me["account"] and not me["live_enabled"]
    assert c.post("/api/auth/logout", headers=b).status_code == 200
    assert c.get("/api/notes", headers=b).status_code == 401
    assert c.get("/api/notes", headers=a).status_code == 200
    d.revoke("alice")
    assert c.get("/api/sessions", headers=a).status_code == 401


def test_published_only_with_per_department_catalog_and_role(team):
    c, _, (a, b, h) = team
    cid = publish(c, a, "支持部库存排查手册")
    publish(c, h, "人事部入职名单")
    other = publish(c, h, "工资查询流程", "payroll")
    draft = c.post(
        "/api/documents",
        json={
            "id": "guide",
            "title": "草稿标题",
            "content": "# 尚未公开\n仅供编辑核对",
        },
        headers=a,
    ).json()
    assert draft["revision"] == 2
    unpublished = c.post(
        "/api/documents",
        json={"id": "draft", "title": "机密", "content": "# 草稿材料"},
        headers=a,
    )
    assert unpublished.status_code == 200
    for route in ["documents", "documents/guide"]:
        body = c.get("/api/" + route, headers=b)
        assert "支持部" in body.text and not any(
            term in body.text
            for term in ("仅供编辑", "机密", "人事部", "工资查询", "草稿标题")
        )
    assert len(c.get("/api/documents/guide", headers=b).json()["revisions"]) == 1
    assert c.get("/api/documents/draft", headers=b).status_code == 404
    for route in [
        "payroll",
        "payroll/revisions/1/sources/" + other,
        "guide/diff?from_revision=1&to_revision=2",
        "guide/revisions/2/sources/" + draft["preview"][0]["chunk_id"],
    ]:
        assert c.get("/api/documents/" + route, headers=b).status_code == 404
    assert (
        c.get("/api/documents/guide/revisions/1/sources/" + cid, headers=b).status_code
        == 200
    )
    for path, body in [
        ("", {"id": "guide", "title": "覆盖", "content": "新内容"}),
        ("/guide/publish", {"revision": 2}),
        ("/guide/retire", {}),
    ]:
        assert c.post("/api/documents" + path, headers=b, json=body).status_code == 403
    assert (
        c.post(
            "/api/search",
            headers=b,
            json={"query": "工资", "document_ids": ["http", "payroll"]},
        ).status_code
        == 422
    )
    for who, yes, no in [(b, "支持部", "人事部"), (h, "人事部", "支持部")]:
        found = c.post(
            "/api/search", headers=who, json={"query": yes, "document_ids": ["guide"]}
        )
        assert found.status_code == 200 and yes in found.text and no not in found.text
    assert (
        c.post("/api/runs", headers=b, json=payload(c, b, doc="payroll")).status_code
        == 422
    )
    assert c.get("/api/runs", headers=b).json() == []


def test_same_department_private_records_and_idempotence_are_isolated(team):
    c, d, (a, b, h) = team
    one, two = payload(c, a), payload(c, b)
    rid = submit(c, a, one)
    assert submit(c, a, one) == rid
    other = submit(c, b, two)
    assert other != rid
    assert await_run(c, rid, a)["status"] == "SUCCEEDED"
    assert await_run(c, other, b)["status"] == "SUCCEEDED"
    route = "/api/runs/" + rid
    assert c.post(route + "/note", headers=a, json={}).status_code == 200
    assert (
        c.post(
            route + "/feedback",
            headers=a,
            json={"verdict": "unsupported", "comment": "私有复核"},
        ).status_code
        == 200
    )
    assert c.get(route + "/export", headers=a).status_code == 200
    for user in (b, h):
        for url in [
            "sessions",
            "runs",
            "notes",
            "issues",
            "runs?session_id=" + one["session_id"],
        ]:
            text = c.get("/api/" + url, headers=user).text
            assert all(
                value not in text for value in [one["session_id"], rid, "私有复核"]
            )
        for end in ["", "/events", "/export"]:
            assert c.get(route + end, headers=user).status_code == 404
        for end in ["cancel", "retry", "feedback", "note"]:
            body = {"verdict": "supported"} if end == "feedback" else {}
            assert c.post(route + "/" + end, headers=user, json=body).status_code == 404
        assert (
            c.post(
                "/api/runs", headers=user, json=one | {"request_key": "different-key"}
            ).status_code
            == 404
        )
    key = d.grant("alice", "hr", "editor", replace=True)
    moved = sign_in(c, key)
    assert c.get(route, headers=a).status_code == 401
    assert c.get(route, headers=moved).status_code == 404
    assert c.get("/api/notes", headers=moved).json() == []
    assert c.post("/api/runs", json=one, headers=moved).status_code == 404


def test_retired_document_blocks_old_answers_replay_and_restart(team):
    c, _, (a, b, _) = team
    publish(c, a, "HTTP 403 权限不足排查")
    request = payload(c, b, doc="guide")
    rid = submit(c, b, request)
    assert await_run(c, rid, b)["status"] == "SUCCEEDED"
    path = "/api/runs/" + rid
    assert c.post(path + "/note", json={}, headers=b).status_code == 200
    assert (
        c.post(
            path + "/feedback", json={"verdict": "unsupported"}, headers=b
        ).status_code
        == 200
    )
    assert len(c.get("/api/issues", headers=b).json()) == 1
    safe = submit(c, b, payload(c, b, key="another-key"))
    assert await_run(c, safe, b)["status"] == "SUCCEEDED"
    assert (
        c.post(
            "/api/documents/guide/retire", json={"expected_active": 1}, headers=a
        ).status_code
        == 200
    )
    assert c.get("/api/documents/guide", headers=b).status_code == 404
    for end in ["", "/events", "/export"]:
        assert c.get(path + end, headers=b).status_code == 404
    for end in ("feedback", "note", "retry"):
        body = {"verdict": "supported"} if end == "feedback" else {}
        assert c.post(path + "/" + end, json=body, headers=b).status_code == 404
    assert c.post("/api/runs", json=request, headers=b).status_code == 404
    assert [v["id"] for v in c.get("/api/runs", headers=b).json()] == [safe]
    assert (
        c.get("/api/notes", headers=b).json()
        == c.get("/api/issues", headers=b).json()
        == []
    )


def test_outage_does_not_fall_back_to_local_mode(team, monkeypatch):
    c, d, (a, _, _) = team
    monkeypatch.setattr(
        c.app.state.team.directory, "path", d.path.with_name("missing.db")
    )
    for route in ["sessions", "documents", "notes", "runs", "issues", "config"]:
        r = c.get("/api/" + route, headers=a)
        assert r.status_code == 503 and r.json() == {"error": "directory_unavailable"}
    assert not d.path.with_name("missing.db").exists()


def test_team_refuses_live_provider(tmp_path):
    with pytest.raises(ValueError):
        create_app(team_root=tmp_path, live=True)


def workspace(c, d, h):
    member = d.resolve(h["Authorization"].split()[-1])
    return c.app.state.team.workspace(member)


def test_departments_filter_before_retrieving_and_embedding(team):
    from test_semantic import DummyEncoder

    c, d, (a, b, h) = team
    publish(c, a, "商品库存排查")
    publish(c, h, "人事部名单")
    reader = workspace(c, d, b)
    seen = []

    class RecordingEncoder(DummyEncoder):
        def encode(self, texts, query=False):
            seen.extend(texts)
            return super().encode(texts, query=query)

    reader.retriever.encoder = RecordingEncoder()
    comparison = c.post(
        "/api/search/compare",
        headers=b,
        json={"query": "商品库存", "document_ids": ["guide"]},
    )
    assert comparison.status_code == 200
    for mode in ("bm25", "vector", "hybrid"):
        results = comparison.json()["methods"][mode]["results"]
        assert results and all(r["title"] == "商品库存排查" for r in results)
    assert seen and all("人事" not in s for s in seen)
    assert (
        c.post(
            "/api/search/compare",
            headers=b,
            json={"query": "商品库存", "document_ids": ["missing"]},
        ).status_code
        == 422
    )
    assert (
        c.post(
            "/api/runs", headers=b, json=payload(c, b) | {"provider": "deepseek"}
        ).status_code
        == 403
    )


def test_queued_and_running_jobs_revalidate_authority(team):
    c, d, (a, b, _) = team
    from insight_agent.store import Problem

    space = workspace(c, d, b)
    store = space.store
    sid = store.new_session()["id"]
    queued = store.create_run(sid, "HTTP 401", "offline", "queued-membership")
    active = store.create_run(sid, "HTTP 403", "offline", "active-membership")
    assert store.claim_run(active["id"])
    d.revoke("bob")
    space.execute(queued["id"])
    assert store.run(queued["id"])["status"] == "CANCELLED"
    assert store.run(queued["id"])["attempt"] == 0
    with pytest.raises(Problem, match="membership_changed"):
        store.assert_active(active["id"], 1)
    with pytest.raises(Problem, match="membership_changed"):
        store.complete(active["id"], {"claims": []}, [], 1)
    assert store.run(active["id"])["result"] is None
    editor = workspace(c, d, a)
    d.grant("alice", "support", "reader", replace=True)
    with pytest.raises(Problem, match="membership_changed"):
        with editor.edit_documents():
            pytest.fail("stale editor permitted")


def test_change_during_execution_blocks_stale_write_and_retry(team):
    from test_recovery import fail_after_read
    from insight_agent.store import Problem

    c, d, (a, b, _) = team
    space = workspace(c, d, b)
    s = space.store
    sid = s.new_session()["id"]
    old = s.create_run(
        sid,
        "HTTP 401身份认证怎么排查",
        "offline",
        "real-retry-scope",
        document_ids=["http"],
    )
    failed = space.investigator.execute(old["id"], fail_after_read(old))
    assert failed["status"] == "FAILED" and failed["trace"]
    active = s.create_run(
        sid, "HTTP 401", "offline", "active-mixed", document_ids=["http", "sql"]
    )
    assert s.claim_run(active["id"])
    publish(c, a, "修订后的身份核验要求", doc="http")
    with pytest.raises(Problem, match="run_not_found"):
        s.complete(active["id"], {"claims": []}, [], 1)
    for restart in (False, True):
        retry = c.post(
            "/api/runs/" + old["id"] + "/retry", headers=b, json={"restart": restart}
        )
        assert retry.status_code == 404
    assert c.get("/api/issues", headers=b).json() == []
    assert c.get("/api/runs", headers=b).json() == []
    with s.connection() as db:
        assert (
            db.execute("SELECT attempt FROM runs WHERE id=?", (old["id"],)).fetchone()[
                0
            ]
            == 1
        )
        assert (
            db.execute(
                "SELECT result FROM runs WHERE id=?", (active["id"],)
            ).fetchone()[0]
            is None
        )


def test_restart_with_same_membership_preserves_private_history_and_report_isolation(
    tmp_path,
):
    import json
    from insight_agent.store import Problem, Store

    d = Directory(tmp_path)
    k = d.grant("ada", "it", "editor")
    other = d.grant("lin", "it", "reader")
    with TestClient(create_app(team_root=d.root)) as c:
        a = sign_in(c, k)
        b = sign_in(c, other)
        w = workspace(c, d, a)
        path = w.jobs.root / "EVAL-sample"
        path.mkdir()
        (path / "status.json").write_text(
            json.dumps(
                {
                    "id": "EVAL-sample",
                    "status": "FAILED",
                    "split": "dev",
                    "error": "simulated",
                }
            )
        )
        assert c.get("/api/evaluations/EVAL-sample", headers=a).status_code == 200
        assert c.get("/api/evaluations/EVAL-sample", headers=b).status_code == 404
        assert c.get("/api/evaluations", headers=b).json() == []
        req = payload(c, a)
        rid = submit(c, a, req)
        assert await_run(c, rid, a)["status"] == "SUCCEEDED"
        for f in (w.store.path, w.library.path):
            with pytest.raises(Problem, match="workspace_kind_mismatch"):
                Store(f)
    replacement = d.grant("ada", "it", "reader", replace=True)
    with TestClient(create_app(team_root=d.root)) as c:
        assert c.get("/api/runs/" + rid, headers=a).status_code == 401
        assert c.get("/api/runs/" + rid, headers=b).status_code == 404
        fresh = sign_in(c, replacement)
        assert c.get("/api/runs/" + rid, headers=fresh).status_code == 200
        assert submit(c, fresh, req) == rid


def test_concurrent_same_key_stays_separate_across_departments(team):
    from concurrent.futures import ThreadPoolExecutor

    c, _, (a, _, h) = team
    publish(c, a, "HTTP 403 支持部")
    publish(c, h, "HTTP 403 人事部")
    left = payload(c, a, doc="guide")
    right = payload(c, h, doc="guide")
    with ThreadPoolExecutor(4) as pool:
        futures = [
            pool.submit(submit, c, actor, body)
            for actor, body in [(a, left), (h, right)] * 2
        ]
        first, second, replay1, replay2 = [f.result(timeout=15) for f in futures]
    assert first == replay1 and second == replay2 and first != second
    for rid, user, forbidden in [(first, a, "人事部"), (second, h, "支持部")]:
        result = await_run(c, rid, user)
        assert result["status"] == "SUCCEEDED" and result["attempt"] == 1
        assert forbidden not in str(result)


def test_catalog_change_marker_catches_publish_then_retire_between_polls(team):
    client, _, (editor, reader, other) = team

    def current(actor):
        return client.get("/api/config", headers=actor).json()["catalog"]

    initial = current(reader)
    outside = current(other)
    staged = client.post(
        "/api/documents",
        headers=editor,
        json={"id": "between", "title": "草稿", "content": "测试正文"},
    )
    assert staged.status_code == 200 and current(reader) == initial
    client.post(
        "/api/documents/between/publish", headers=editor, json={"revision": 1}
    ).raise_for_status()
    published = current(reader)
    client.post(
        "/api/documents/between/retire", headers=editor, json={"expected_active": 1}
    ).raise_for_status()
    retired = current(reader)
    assert retired != initial and retired != published and current(other) == outside
    client.post(
        "/api/documents/between/publish",
        headers=editor,
        json={"revision": 1, "expected_active": 1},
    ).raise_for_status()
    assert current(reader) != published


def test_team_visibility_follows_search_and_inherited_history(team):
    c, _, (a, b, _) = team
    request = payload(c, b) | {"document_ids": []}
    first = submit(c, b, request)
    original = await_run(c, first, b)
    assert original["result"]["decision"] == "answer"
    assert {x["document_id"] for x in original["result"]["evidence"]} == {"http"}
    path = "/api/runs/" + first
    assert c.post(path + "/note", json={}, headers=b).is_success
    assert c.post(
        path + "/feedback", json={"verdict": "unsupported"}, headers=b
    ).is_success
    follow = submit(
        c,
        b,
        request
        | {"request_key": "second-turn", "question": "SQL 事务原子性是什么意思？"},
    )
    second = await_run(c, follow, b)
    assert second["context"][0]["question"] == request["question"]
    # Same SQL question in a fresh session should be independent of HTTP.
    other = submit(
        c,
        b,
        payload(c, b, "fresh-turn")
        | {"question": second["question"], "document_ids": []},
    )
    assert await_run(c, other, b)["status"] == "SUCCEEDED"
    publish(c, a, "无关手册第二版，已经校订。", doc="python")
    for end in ("", "/events", "/export"):
        assert c.get(path + end, headers=b).status_code == 200
    assert submit(c, b, request) == first
    assert [x["run_id"] for x in c.get("/api/notes", headers=b).json()] == [first]
    assert [x["id"] for x in c.get("/api/issues", headers=b).json()] == [first]
    assert {m["id"] for m in original["snapshot"]["members"]} == {"http", "network"}
    assert {m["id"] for m in second["snapshot"]["members"]} == {
        "http",
        "network",
        "sql",
    }
    assert "python" not in c.get(path, headers=b).text
    # A search result present only in the trace still blocks both turns.
    publish(c, a, "网络资料修订，需按新版核对。", doc="network")
    for rid in (first, follow):
        for end in ("", "/events", "/export"):
            assert c.get("/api/runs/" + rid + end, headers=b).status_code == 404
    assert [x["id"] for x in c.get("/api/runs", headers=b).json()] == [other]
    assert (
        c.get("/api/notes", headers=b).json()
        == c.get("/api/issues", headers=b).json()
        == []
    )
    assert c.post(
        "/api/documents/network/publish",
        headers=a,
        json={"revision": 1, "expected_active": 2},
    ).is_success
    assert c.get(path, headers=b).is_success
    assert c.get("/api/runs/" + follow, headers=b).is_success


def test_unverified_team_history_retains_full_snapshot(team):
    c, d, (a, b, _) = team
    store = workspace(c, d, b).store
    task = store.create_run(
        store.new_session()["id"], "待复核的旧回答", "offline", "legacy-run"
    )
    rid = task["id"]
    assert store.claim_run(rid)
    store.complete(rid, {"claims": [], "snapshot_id": task["snapshot"]["id"]}, [], 1)
    assert c.get("/api/runs/" + rid, headers=b).is_success
    publish(c, a, "其他手册有改版，旧记录没有完整依据。", doc="python")
    assert c.get("/api/runs/" + rid, headers=b).status_code == 404


def test_private_metrics_follow_membership_and_catalog(team):
    c, d, (a, b, h) = team

    def stats(headers):
        return c.get("/api/analytics", headers=headers).json()

    detail = "/api/analytics/tasks?group=adoption&key=used"
    assert c.get(detail).status_code == 401
    assert c.get("/api/analytics").status_code == 401
    first = submit(c, b, payload(c, b) | {"document_ids": []})
    path = "/api/runs/" + first + "/adoption"
    assert await_run(c, first, b)["result"]["decision"] == "answer"
    assert c.post(path, json={"choice": "used"}, headers=b).is_success
    assert stats(b)["adoption"]["used"] == 1
    assert c.get(detail, headers=b).json()["items"][0]["id"] == first
    for other in (a, h):
        assert c.get(detail, headers=other).json() == {"total": 0, "items": []}
        assert stats(other)["tasks"] == 0
        assert c.post(path, json={"choice": "used"}, headers=other).status_code == 404
    publish(c, a, "修改无关文档不会冲掉采纳记录。", doc="sql")
    assert stats(b)["tasks"] == 1
    publish(c, a, "修改检索中出现的候选手册。", doc="network")
    assert stats(b)["tasks"] == stats(b)["adoption"]["used"] == 0
    assert c.get(detail, headers=b).json()["items"] == []
    assert c.post(path, json={"choice": "clear"}, headers=b).status_code == 404
    assert c.post(
        "/api/documents/network/publish",
        headers=a,
        json={"revision": 1, "expected_active": 2},
    ).is_success
    assert stats(b)["adoption"]["used"] == 1
    new = sign_in(c, d.grant("bob", "hr", "reader", replace=True))
    assert c.get(detail, headers=b).status_code == 401
    assert c.get(detail, headers=new).json()["total"] == 0
    assert c.get("/api/analytics", headers=b).status_code == 401
    assert stats(new)["tasks"] == 0


def test_pending_revision_conflicts_stay_within_department(team):
    client, _, (editor, reader, hr) = team
    doc = dict(id="only", title="支持", content="售后", expected_latest=0)
    assert client.post("/api/documents", headers=editor, json=doc).status_code == 200
    other = doc | {"content": "人事"}
    assert client.post("/api/documents", headers=reader, json=other).status_code == 403
    assert client.post("/api/documents", headers=editor, json=other).status_code == 409
    assert client.post("/api/documents", headers=hr, json=other).json()["revision"] == 1
    assert client.get("/api/documents/only", headers=reader).status_code == 404


def test_revision_reader_cannot_see_newer_drafts_or_retired_versions(team):
    c, _, (editor, reader, hr) = team
    publish(c, editor, "发布内容")
    path = "/api/documents/guide/revisions/"
    draft = {
        "id": "guide",
        "title": "未发布标题",
        "content": "待修订内容",
        "source": "draft-name",
    }
    c.post("/api/documents", headers=editor, json=draft).raise_for_status()
    assert c.get(path + "2", headers=editor).json()["content"] == draft["content"]
    current = c.get(path + "1", headers=reader).json()
    assert "publication_version" not in current
    assert c.get(path + "2", headers=editor).json()["publication_version"] == 1
    assert (
        current["latest_revision"] == 1
        and current["content"] == "# 发布内容\n## 排查流程\n发布内容"
    )
    assert c.get(path + "2", headers=reader).status_code == 404
    assert c.get(path + "1", headers=hr).status_code == 404
    publish(c, hr, "人事部门")
    assert (
        c.get(path + "1", headers=hr).json()["content"]
        == "# 人事部门\n## 排查流程\n人事部门"
    )
    c.post(
        "/api/documents/guide/publish",
        headers=editor,
        json={"revision": 2, "expected_active": 1},
    ).raise_for_status()
    assert c.get(path + "1", headers=reader).status_code == 404
    assert c.get(path + "2", headers=reader).status_code == 200
    c.post(
        "/api/documents/guide/retire", headers=editor, json={"expected_active": 2}
    ).raise_for_status()
    assert c.get(path + "2", headers=reader).status_code == 404
    assert c.get(path + "2", headers=editor).status_code == 200


def test_publication_history_and_titles_are_editor_only(team):
    c, _, (editor, reader, other) = team
    publish(c, editor, "支持部公开版")
    doc = {
        "id": "guide",
        "title": "只在草稿中出现的标题",
        "content": "只在草稿中出现的记录",
    }
    c.post("/api/documents", headers=editor, json=doc).raise_for_status()
    path = "/api/documents/guide/publications"
    assert c.get(path, headers=reader).status_code == 403
    assert c.get(path, headers=other).status_code == 404
    result = c.get(path, headers=editor).json()
    assert len(result["items"]) == 1 and result["items"][0]["action"] == "publish"
    assert "只在草稿" not in str(result) and "支持部公开版" not in str(result)
    listing = c.get("/api/documents", headers=reader)
    assert "只在草稿" not in listing.text
    assert all(
        "publication_version" not in d and "latest_title" not in d
        for d in listing.json()
    )
    row = next(
        d for d in c.get("/api/documents", headers=editor).json() if d["id"] == "guide"
    )
    assert row["latest_title"] == doc["title"] and row["title"] == "支持部公开版"
    assert row["publication_version"] == 1
    publish(c, other, "人事部手册")
    c.post(
        "/api/documents/guide/retire",
        headers=editor,
        json={"expected_active": 1, "expected_publication": 1},
    ).raise_for_status()
    assert len(c.get(path, headers=other).json()["items"]) == 1
    assert len(c.get(path, headers=editor).json()["items"]) == 2
    assert c.get(path, headers=reader).status_code == 403


def test_quantity_gap_stays_private_and_disappears_after_revision(team):
    c, _, (editor, reader, other) = team
    publish(c, editor, "仓库终端的故障日志只提供保存位置。")
    publish(c, other, "仓库终端的故障日志最多保存 97 天。")
    body = payload(c, reader, "retention-audit") | {
        "question": "仓库终端的故障日志最多保存几天？",
        "document_ids": [],
    }
    rid = submit(c, reader, body)
    run = await_run(c, rid, reader)
    path = "/api/runs/" + rid
    assert run["offline_reason"] == "missing_quantity"
    assert not run["result"]["claims"] and "97 天" not in str(run)
    assert submit(c, reader, body) == rid
    totals = c.get("/api/analytics", headers=reader).json()
    assert totals["reasons"]["missing_quantity"] == totals["tasks"] == 1
    export = c.get(path + "/export", headers=reader).text
    assert "## 引用来源" not in export and "## 已读但未引用的资料" in export
    assert c.get(path + "/export", headers=other).status_code == 404
    publish(c, editor, "仓库终端的故障日志最多保存 15 天。")
    assert c.get(path + "/export", headers=reader).status_code == 404
    assert c.get("/api/analytics", headers=reader).json()["tasks"] == 0
    updated = submit(c, reader, body | {"request_key": "retention-again"})
    answer = await_run(c, updated, reader)["result"]
    assert answer["decision"] == "answer" and "15 天" in answer["claims"][0]["quote"]


def test_weak_search_keeps_candidate_permissions_without_unrelated_manuals(team):
    c, _, (editor, reader, other) = team
    body = payload(c, reader, "weak-scope") | {
        "question": "关于 DNS 还能否续期？",
        "document_ids": [],
    }
    rid = submit(c, reader, body)
    run = await_run(c, rid, reader)
    assert run["offline_reason"] == "weak_evidence"
    assert run["snapshot"]["members"] == [{"id": "network", "revision": 1}]
    (entry,) = [step for step in run["trace"] if step.get("candidates")]
    assert not run["result"]["evidence"] and not entry["result"]["results"]
    (item,) = entry["candidates"]
    path = "/api/runs/" + rid
    source = "/api/documents/network/revisions/1/sources/" + item["chunk_id"]
    assert c.get(source, headers=reader).is_success
    assert c.get(path, headers=other).status_code == 404
    assert c.post(path + "/note", json={}, headers=reader).is_success
    publish(c, editor, "无关手册修订。", doc="python")
    assert c.get(path, headers=reader).is_success
    publish(c, editor, "网络手册修订。", doc="network")
    for url in (path, path + "/events", path + "/export", source):
        assert c.get(url, headers=reader).status_code == 404
    assert c.get("/api/notes", headers=reader).json() == []
    assert c.get("/api/analytics", headers=reader).json()["tasks"] == 0


@pytest.mark.parametrize(
    ("question", "suggestion"),
    [
        (
            "HTTP 403 权限不足如何核对？TLS 证书失效怎么判断？帮我查现在的账户余额。",
            "分开",
        ),
        ("HTTP 403 权限不足" + " 这里只是背景。" * 71 + "请查询实时账户余额", "缩短"),
    ],
)
def test_long_offline_request_asks_before_any_partial_search(
    team, question, suggestion
):
    c, _, (_, reader, _) = team
    sid = c.post("/api/sessions", json={}, headers=reader).json()["id"]
    rid = submit(
        c,
        reader,
        {
            "session_id": sid,
            "question": question,
            "request_key": "manual-coverage-check",
        },
    )
    run = await_run(c, rid, headers=reader)
    assert run["question"] == question
    assert run["result"]["decision"] == "needs_info"
    assert suggestion in run["result"]["questions"][0]
    assert run["offline_reason"] == "split_question"
    assert run["result"]["claims"] == run["result"]["evidence"] == []
    assert not any(
        t["tool"] in {"search_knowledge", "read_evidence"} for t in run["trace"]
    )
    assert (
        c.get("/api/analytics", headers=reader).json()["reasons"]["split_question"] == 1
    )
    exported = c.get(f"/api/runs/{rid}/export", headers=reader).text
    assert question in exported and run["result"]["questions"][0] in exported
    assert "## 引用来源" not in exported
