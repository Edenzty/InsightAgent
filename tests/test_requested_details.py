"""Contrast missing and explicit conditions without changing the question."""

import pytest

from insight_agent.agent import Investigator
from insight_agent.citations import citation_checks
from insight_agent.store import Store


PAIRS = [
    (
        "reading",
        "阅览室",
        "节假日阅览室在哪栋楼开放？",
        "节假日阅览室在东楼开放。",
        "周末阅览室在东楼开放。",
    ),
    (
        "clinic",
        "值班窗口",
        "周末值班窗口在哪个大厅？",
        "周末值班窗口在一楼大厅。",
        "工作日值班窗口在一楼大厅。",
    ),
    (
        "pool",
        "体育馆",
        "周六游泳池从哪个入口进入？",
        "周末游泳池从侧门进入。",
        "周日游泳池从侧门进入。",
    ),
    (
        "dispatch",
        "送货区域",
        "工作日包裹可以送到哪里？",
        "工作日包裹可以送到前台。",
        "非工作日包裹可以送到前台。",
    ),
    (
        "parking",
        "地库管理",
        "访客停车怎么收费？",
        "访客停车每小时收费 5 元。",
        "访客停车时需要刷卡进入收费区。",
    ),
    (
        "badge",
        "胸卡补领",
        "胸卡补领需要多少钱？",
        "胸卡补领免费。",
        "胸卡补领需要到服务点排队。",
    ),
    (
        "courier",
        "寄送说明",
        "合同寄送是否免运费？",
        "合同寄送不收取运费。",
        "合同寄送必须本人签收。",
    ),
    (
        "deposit",
        "储物箱租赁",
        "租用储物箱需要交多少押金？",
        "租用储物箱需要交 50 元押金。",
        "租用储物箱租金 50 元，押金金额待定。",
    ),
]


@pytest.mark.parametrize("positive", [True, False], ids=["given", "missing"])
@pytest.mark.parametrize("case", PAIRS, ids=[row[0] for row in PAIRS])
def test_requires_the_stated_condition(tmp_path, case, positive):
    key, title, query, good, bad = case
    db = Store(tmp_path / "audit.db")
    db.stage(key, title, good if positive else bad)
    db.publish(key, 1, None)
    task = db.create_run(db.new_session()["id"], query, "offline", "detail-" + key)
    run = Investigator(db).execute(task["id"])
    assert run["status"] == "SUCCEEDED"
    result = run["result"]
    if positive:
        assert result["decision"] == "answer", result["summary"]
        assert [c["quote"] for c in result["claims"]] == [good]
        assert all(c["quote_lines"] for c in citation_checks(result))
    else:
        assert result["decision"] in {"needs_info", "out_of_scope"}, result["claims"]
        assert not result["claims"]


@pytest.mark.parametrize(
    "query, text, outcome",
    [
        ("星期天是否开放器材室", "周末器材室仅上午开放。", True),
        ("双休日是否开放器材室", "周六器材室开放。", False),
        ("节假日能办理签注吗", "工作日办理签注，周日不受理。", False),
        ("押金是多少", "租金 100 元且押金另行通知。", False),
        ("周末洗车怎么收费", "工作日洗车 30 元，周末价格另定。", False),
        ("餐厅周日提供早餐吗", "周日服务台有人值班。", False),
        ("访客停车收费吗", "员工健身免费。", False),
        ("办理会员卡要花多少钱", "会员卡每张 12 元。", True),
    ],
)
def test_detail_in_the_wrong_context(query, text, outcome):
    from insight_agent.details import requested_detail

    assert requested_detail(query).matches(text) is outcome


def test_duration_is_not_a_workday_schedule():
    from insight_agent.details import requested_detail

    assert requested_detail("退货后几个工作日内到账？") is None
    assert requested_detail("报修需要几工作日？") is None


def test_filtered_hits_still_need_read_evidence():
    from insight_agent.excerpts import excerpt_answer, excerpt_hits

    items = [
        {"chunk_id": "C-wrong", "text": "工作日租金为 30 元。", "section": "租金"},
        {"chunk_id": "C-right", "text": "双休日租金为 40 元。", "section": "租金"},
    ]
    search = {"query": "周末租金是多少？", "mode": "vector", "results": items}
    assert excerpt_hits(search) == [items[1]]
    assert not excerpt_answer([search], items[:1])["claims"]
    assert excerpt_answer([search], items)["claims"][0]["chunk_id"] == "C-right"


def test_original_denominator_includes_excerpts_skipped_before_review():
    from scripts.review_audit import breakdown

    rows = [
        {
            "id": case,
            "status": status,
            "baseline_ok": status == "not_eligible",
            "review_ok": status == "insufficient",
        }
        for case, status in enumerate(
            ["not_eligible", "insufficient", "error", "unverified"]
        )
    ]
    report = breakdown(rows)
    assert (report["total"], report["review_attempts"], report["review_ok"]) == (
        4,
        3,
        1,
    )
    assert report["baseline"] == 1 and report["review_misses"] == [0, 2, 3]
