"""Old citations must remain inspectable without silently recommending old advice."""

import pytest
from fastapi.testclient import TestClient

from insight_agent.app import create_app
from insight_agent.store import Store, digest


def answer(store):
    for did in ("refund", "other"):
        store.stage(did, "处理手册", "# 操作\n请在 24 小时内提交复核。")
        store.publish(did, 1, None)
    sid = store.new_session()["id"]
    run = store.create_run(sid, "何时提交复核？", "offline", "review-cited-version")
    evidence = [
        c for c in run["snapshot"]["chunks"] if c["document_id"] in ("refund", "other")
    ]
    cid = next(c["chunk_id"] for c in evidence if c["document_id"] == "refund")
    result = {
        "decision": "answer",
        "summary": "提交复核",
        "engine": "fixture",
        "claims": [
            {"chunk_id": cid, "text": "24 小时", "quote": "请在 24 小时内提交复核。"}
        ],
        "evidence": evidence,
    }
    store.claim_run(run["id"])
    store.complete(run["id"], result, [])
    return run["id"], result


@pytest.fixture
def example(tmp_path):
    store = Store(tmp_path / "test.db", seed=False)
    rid, original = answer(store)
    return store, rid, original


def test_drafts_or_read_but_uncited_sources_do_not_raise_alerts(example):
    store, _, result = example
    store.stage("refund", "处理手册", "请在 12 小时内提交。")
    store.retire("other", 1)
    assert store.source_alerts(result) == []
    assert store.source_alerts(None) == []
    assert store.source_alerts({"claims": [], "evidence": result["evidence"]}) == []


def test_retirement_takes_precedence_and_rollback_clears_warning(example):
    store, rid, result = example
    store.stage("refund", "手册", "请在 12 小时内处理。")
    store.publish("refund", 2, 1)
    store.retire("refund", 2)
    assert store.source_alerts(result)[0]["reason"] == "retired"
    assert "已退役" in store.markdown(rid)
    store.publish("refund", 1, 2)
    assert store.source_alerts(result) == []
    assert "复用前" not in store.markdown(rid)


def test_repeat_citations_group_by_source_version(example):
    store, _, result = example
    store.retire("refund", 1)
    result["evidence"] *= 2
    result["claims"] *= 2
    assert len(store.source_alerts(result)) == 1
    assert Store._source_alerts(result, {})[0]["reason"] == "unavailable"


def test_reopening_note_and_export_reflect_live_version_without_overwriting(tmp_path):
    with TestClient(create_app(tmp_path / "test.db")) as client:
        store = client.app.state.store
        rid, original = answer(store)
        review = store.review(rid, "supported")
        note = store.save_note(rid)
        path = "/api/runs/" + rid
        assert not client.get(path).json()["source_alerts"]
        store.stage("refund", "手册", "新规定为 12 小时。")
        store.publish("refund", 2, 1)
        record = client.get(path).json()
        (alert,) = record["source_alerts"]
        assert (alert["reason"], alert["cited_revision"], alert["active_revision"]) == (
            "changed",
            1,
            2,
        )
        assert record["result"] == original
        assert (
            record["feedback"]["result_hash"]
            == review["result_hash"]
            == digest(original)
        )
        saved = client.get("/api/notes").json()[0]
        assert saved["markdown"] == note["markdown"]
        assert saved["source_alerts"] == [alert]
        exported = client.get(path + "/export").text
        assert "24 小时" in exported and alert["message"] in exported
        assert store.save_note(rid)["id"] == note["id"]


def test_export_distinguishes_used_from_merely_read_material(example):
    store, rid, result = example
    cited = result["claims"][0]["chunk_id"]
    uncited = next(e["chunk_id"] for e in result["evidence"] if e["chunk_id"] != cited)
    for text in (store.markdown(rid), store.save_note(rid)["markdown"]):
        sources = text.split("## 引用来源", 1)[1]
        used, other = sources.split("## 已读但未引用的资料")
        assert cited in used and uncited not in used
        assert uncited in other and cited not in other
        assert "引文存在性已经程序核对" in text
