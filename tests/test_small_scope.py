"""Regression for a single short handbook excerpt, independent of the BGE model."""

import pytest
from insight_agent.semantic import Retriever, _single_numeric_match
from insight_agent.store import Store


def test_exact_quantity_has_a_visible_reason_without_changing_the_normal_cutoff(
    tmp_path,
):
    store = Store(tmp_path / "guide.db", seed=False)
    store.stage(
        "returns",
        "退货复核",
        "# 退货复核\n退货复核申请时限为 24 小时，请在预约系统提交退货复核申请。",
    )
    store.publish("returns", 1, None)
    store.stage("outside", "另一本", "其他业务时限为 12 小时。")
    store.publish("outside", 1, None)
    snapshot = store.snapshot()
    engine = Retriever(store)
    question = "退货复核申请时限为多少小时？"
    hit = engine.retrieve(snapshot, question, document_ids=["returns"])
    assert hit["results"][0]["bm25_score"] < hit["gate_policy"]["bm25_min"] == 4.9
    assert hit["evidence_gate"] and hit["gate_reason"] == "single_numeric_match"
    assert [r["document_id"] for r in hit["results"]] == ["returns"]
    miss = engine.retrieve(snapshot, question, document_ids=["outside"])
    assert not miss["evidence_gate"]
    assert engine.retrieve(snapshot, question)["gate_reason"] != "single_numeric_match"


@pytest.mark.parametrize(
    "text",
    [
        "退货复核申请时限为 24 天。",
        "退货复核申请时限为 24 小时。退货复核申请时限为 12 小时。",
        "退货复核申请时限为多少小时？",
        "退货复核申请时限为 12 至 24 小时。",
        "退款复核申请时限为 24 小时。",
    ],
)
def test_unit_ambiguity_or_subject_mismatch_cannot_supply_extra_evidence(text):
    assert not _single_numeric_match("退货复核申请时限为多少小时？", text)


def test_other_subjects_and_decimal_values():
    assert _single_numeric_match("设备巡检周期是多少天？", "设备巡检周期是 1.5 天。")
    assert not _single_numeric_match("周期是多少天？", "周期是 2 天。")
    assert not _single_numeric_match(
        "设备巡检周期是多少天？", "设备巡检周期是 2 天或 3 天。"
    )


@pytest.mark.parametrize(
    "question,text",
    [
        (
            "每间机房最多能容纳多少台交换机？",
            "每间机房最多能容纳二十台交换机。服务器必须登记。",
        ),
        ("每份申请至少提交几张照片", "每份申请至少提交 3 张照片。"),
        ("每班列车最多搭载几名乘客", "每班列车最多搭载 100 名乘客"),
    ],
)
def test_short_exact_count_passes_only_with_the_same_scope(tmp_path, question, text):
    db = Store(tmp_path / "limited.db", seed=False)
    db.stage("rules", "使用规则", text)
    db.publish("rules", 1, None)
    hit = Retriever(db).retrieve(db.snapshot(), question)
    assert hit["results"][0]["bm25_score"] < hit["gate_policy"]["bm25_min"]
    assert hit["evidence_gate"] and hit["gate_reason"] == "single_numeric_match"


@pytest.mark.parametrize(
    "text",
    [
        "每间机房最多能容纳二十台服务器。交换机必须登记。",
        "每间机房至少能容纳 20 台交换机。",
        "每间机房最多能容纳 5 到 20 台交换机。",
        "每间机房最多能容纳二十台交换机，但周末除外。",
        "每间机房最多能容纳二十台交换机。应急期间除外。",
        "每间机房最多能容纳二十台交换机。此规定已取消。",
        "每间机房最多能容纳二十台交换机。新机房最多能容纳三十台交换机。",
        "每间机房最多能容纳 20 台交换机。交换机需报批。",
        "每间机房最多能容纳 -5 台交换机。",
        "每间机房最多能容纳 20.5 台交换机。",
        "每间机房最多能容纳多少台交换机？",
    ],
)
def test_short_count_cannot_bypass_the_gate_with_exceptions(text):
    assert not _single_numeric_match("每间机房最多能容纳多少台交换机？", text)


def test_single_deadline_has_subject_action_and_unit(tmp_path):
    store = Store(tmp_path / "deadline.db", seed=False)
    store.stage(
        "support",
        "支持部故障登记流程",
        "# 支持部故障登记流程\n## 处理时间\n技术支持收到故障登记后在 16 分钟内处理。",
    )
    store.publish("support", 1, None)
    question = "技术支持收到故障登记后应在几分钟内处理？"
    hit = Retriever(store).retrieve(store.snapshot(), question)
    assert hit["results"][0]["bm25_score"] < 4.9
    assert hit["evidence_gate"] and hit["gate_reason"] == "single_numeric_match"
    assert _single_numeric_match(
        "售后收到申请后需在多少小时内答复", "售后收到申请后应在 2 小时内答复。"
    )


@pytest.mark.parametrize(
    "text",
    [
        "技术支持收到故障登记后在 16 天内处理。",
        "技术支持收到故障登记后在 16 分钟内登记。",
        "财务收到故障登记后在 16 分钟内处理。",
        "技术支持收到故障登记后不必在 16 分钟内处理。",
        "技术支持收到故障登记后在 16 至 18 分钟内处理。",
        "技术支持收到故障登记后在 16 分钟内处理。特殊情况在 30 分钟内处理。",
        "技术支持收到故障登记后在 16 分钟内处理，但周末除外。",
    ],
)
def test_ambiguous_or_different_deadlines_do_not_lower_threshold(text):
    assert not _single_numeric_match("技术支持收到故障登记后应在几分钟内处理？", text)


@pytest.mark.parametrize("provider", ["offline", "deepseek"])
def test_withheld_candidates_do_not_become_readable_evidence(tmp_path, provider):
    from insight_agent.agent import Tools
    from insight_agent.store import Problem

    db = Store(tmp_path / "short.db", seed=False)
    db.stage("blue", "领用规则", "BLUEVALID 凭证凭号领取。")
    db.publish("blue", 1, None)
    query = "BLUEVALID 能否续期？"
    run = db.create_run(db.new_session()["id"], query, provider, "check-weak-match")
    (chunk,) = run["snapshot"]["chunks"]
    tools = Tools(run, retriever=Retriever(db))
    response = tools.search(query)
    assert not response["evidence_gate"] and response["results"] == []
    assert chunk["chunk_id"] not in str(response) and "凭号领取" not in str(response)
    if provider == "offline":
        assert response["withheld_count"] == 1
        (item,) = tools.trace[0]["candidates"]
        assert item["chunk_id"] == chunk["chunk_id"] and "text" not in item
    else:
        assert "withheld_count" not in response and "candidates" not in tools.trace[0]
    # It must remain inaccessible even after restoring a tool checkpoint.
    for instance in (tools, Tools(run | {"trace": list(tools.trace)})):
        with pytest.raises(Problem, match="read_only_retrieved_ids"):
            instance.read_chunks([chunk["chunk_id"]])
        assert instance.read == {}
