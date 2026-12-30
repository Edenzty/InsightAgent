from concurrent.futures import ThreadPoolExecutor
import pytest
from insight_agent.retrieval import split_document
from insight_agent.store import Store, Problem


@pytest.fixture
def store(tmp_path):
    return Store(tmp_path / "knowledge.sqlite3")


def test_stage_publish_rollback_and_old_snapshot(store):
    original = store.snapshot()
    v = store.stage(
        "http", "HTTP更新", "# HTTP\n## 更新\n新版资料必须先发布再用于检索。", "test"
    )
    assert store.snapshot()["id"] == original["id"]
    store.publish("http", v["revision"], 1)
    assert store.snapshot()["id"] != original["id"]
    with pytest.raises(Problem):
        store.publish("http", 1, 1)
    store.publish("http", 1, v["revision"])
    assert store.snapshot() == original


def test_identical_import_is_not_new_revision(store):
    a = store.stage("note", "资料", "# 标题\n资料正文内容。", "personal")
    b = store.stage("note", "资料", "# 标题\n资料正文内容。", "personal")
    assert a["revision"] == b["revision"] == 1 and b["unchanged"]
    assert store.document("note")["active_revision"] is None


@pytest.mark.parametrize("did", ["../secret", "a/b", "", "x" * 65])
def test_document_ids_are_not_paths(store, did):
    with pytest.raises(Problem):
        store.stage(did, "t", "valid content", "test")


def test_retire_affects_new_tasks_but_not_history(store):
    sid = store.new_session()["id"]
    run = store.create_run(sid, "HTTP权限排查", "offline", "retire-run-key")
    store.retire("http", 1)
    assert not any(c["document_id"] == "http" for c in store.snapshot()["chunks"])
    assert any(
        c["document_id"] == "http" for c in store.run(run["id"])["snapshot"]["chunks"]
    )
    store.publish("http", 1, 1)
    assert any(c["document_id"] == "http" for c in store.snapshot()["chunks"])


def test_run_request_key_binds_content_and_session(store):
    sid = store.new_session()["id"]
    first = store.create_run(sid, "HTTP 401", "offline", "request-id-1")
    again = store.create_run(sid, "HTTP 401", "offline", "request-id-1")
    assert first["id"] == again["id"]
    with pytest.raises(Problem):
        store.create_run(sid, "HTTP 403", "offline", "request-id-1")
    with pytest.raises(Problem):
        store.create_run("other", "HTTP 401", "offline", "other-id-1")


def test_concurrent_model_budget_never_exceeds_limit(store):
    def consume(i):
        try:
            store.consume_model_attempt("synthetic-run")
            return True
        except Problem:
            return False

    with ThreadPoolExecutor(max_workers=6) as pool:
        accepted = list(pool.map(consume, range(48)))
    assert sum(accepted) == 40 and store.budget()["used"] == 40


def test_restart_marks_interrupted_requires_explicit_retry(store):
    sid = store.new_session()["id"]
    run = store.create_run(sid, "HTTP 401", "offline", "interrupt-1")
    assert store.claim_run(run["id"])
    restarted = Store(store.path)
    assert restarted.recover() == 1 and restarted.run(run["id"])["status"] == "FAILED"
    assert restarted.retry(run["id"])["status"] == "QUEUED"


def test_snapshot_identity_ignores_import_wall_clock(store):
    before = store.snapshot()["id"]
    with store.connection(True) as db:
        db.execute("UPDATE revisions SET created_at='different-import-time'")
    assert store.snapshot()["id"] == before


def test_source_lines_follow_original_crlf_and_chunk_offsets():
    content = "\r\n".join(
        [
            "# 手册",
            "",
            "## 配置",
            "",
            "### 写入",
            "",
            "   " + "甲" * 339,
            "乙" * 370,
            "",
            "## 其他",
            "其他正文",
        ]
    )
    old_shape = split_document("sample", 1, "手册", content)
    chunks = split_document("sample", 1, "手册", content, include_location=True)
    assert [
        {k: v for k, v in c.items() if k != "location"} for c in chunks
    ] == old_shape
    assert [
        (c["location"]["start_line"], c["location"]["end_line"]) for c in chunks
    ] == [(7, 8), (8, 8), (8, 8), (11, 11)]
    assert chunks[0]["location"]["section_path"] == ["手册", "配置", "写入"]
    assert chunks[-1]["location"]["section_path"] == ["手册", "其他"]


def test_only_one_editor_can_append_to_the_same_base(store):
    store.stage("manual", "编辑", "内容", expected_latest=0)

    def save(content):
        try:
            return store.stage("manual", "编辑", content, expected_latest=1)["revision"]
        except Problem as err:
            return err.code

    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(save, ["A", "B", "C", "D"]))
    assert results.count(2) == 1
    assert results.count("latest_revision_changed") == 3
    assert len(store.document("manual")["revisions"]) == 2
