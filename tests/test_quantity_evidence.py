"""Paired offline development cases. Change one policy detail, keep the question."""

import pytest

from insight_agent.agent import Investigator, plan_offline_queries
from insight_agent.citations import citation_checks
from insight_agent.store import Store


PAIRS = [
    (
        "visitors",
        "访客预约单",
        "每个访客预约单最多能登记多少位访客？",
        "每个访客预约单最多登记 6 位访客。",
        "每位访客最多能登记 6 个访客预约单。",
    ),
    (
        "rooms",
        "机房管理",
        "每间机房最多能容纳多少台服务器？",
        "每间机房最多能容纳二十台服务器。",
        "每间机房最多能容纳二十台交换机。服务器必须登记。",
    ),
    (
        "cycles",
        "电池养护",
        "备用电池允许重复充电多少次？",
        "备用电池允许重复充电 500 次。",
        "备用电池允许重复充电。仓库每周巡检 3 次。",
    ),
    (
        "wait",
        "工单联系",
        "催办工单后应在几分钟内回复客户？",
        "催办工单后应在 15 分钟内回复客户。",
        "催办工单后应在 15 分钟内通知主管。",
    ),
    (
        "retention",
        "日志保留",
        "订单日志保留期限为多少天？",
        "订单日志保留期限为 30 天。",
        "订单日志保留期限为 30 小时。",
    ),
    (
        "images",
        "图片上传",
        "单次上传最多能提交多少张图片？",
        "单次上传最多能提交 12 张图片。",
        "单次上传最多能提交 12 张表单，每张表单都可附图片。",
    ),
    (
        "retries",
        "仓库终端",
        "终端连续扫描失败几次后需要重新校准？",
        "终端连续扫描失败 3 次后需要重新校准。",
        "终端连续扫描失败 3 次后提示网络异常。",
    ),
    (
        "duration",
        "会客通行",
        "访客二维码的有效期是多久？",
        "访客二维码的有效期是两小时。",
        "访客二维码的有效期由前台确认。二维码生成耗时 2 秒。",
    ),
    (
        "staff",
        "随行人员",
        "每个班次最多可以安排多少人？",
        "每个班次最多可以安排 4 人。",
        "每人最多可以安排 4 个班次。",
    ),
    (
        "copies",
        "资料复印",
        "每份申请材料可以复印几份副本？",
        "每份申请材料可以复印两份副本。",
        "每份申请材料可以复印副本。每次可领取两份表格。",
    ),
]


def run_question(db, question):
    sid = db.new_session()["id"]
    task = db.create_run(sid, question, "offline", "number-" + sid)
    run = Investigator(db).execute(task["id"])
    assert run["status"] == "SUCCEEDED", run["error"]
    assert db.budget()["used"] == 0
    return run


@pytest.mark.parametrize("positive", [True, False], ids=["given", "missing"])
@pytest.mark.parametrize("case", PAIRS, ids=[row[0] for row in PAIRS])
def test_answer_needs_the_requested_quantity(tmp_path, case, positive):
    doc_id, title, question, good, bad = case
    db = Store(tmp_path / "case.db")
    db.stage(doc_id, title, good if positive else bad)
    db.publish(doc_id, 1, None)
    run = run_question(db, question)
    result = run["result"]
    if positive:
        assert result["decision"] == "answer", result
        assert [row["quote"] for row in result["claims"]] == [good]
        assert all(check["quote_lines"] for check in citation_checks(result))
    else:
        assert result["decision"] in {"out_of_scope", "needs_info"}, result["claims"]
        assert not result["claims"]
        assert "## 引用来源" not in db.markdown(run["id"])


@pytest.mark.parametrize(
    "question,text",
    [
        ("出库记录保存几天", "入库记录保存 30 天。"),
        ("销售订单最多可以退款几次", "采购订单最多可以退款 10 次。"),
        ("宿舍门禁卡有效期多久", "宿舍门禁卡办理一般需要 2 小时。"),
        ("员工档案的保存期限是多久", "员工档案有效期为 5 天，保存期限待确认。"),
        (
            "每批货物最多安排多少名司机",
            "每批货物由项目组审核，分公司最多安排 3 名司机。",
        ),
        ("参观团最多安排多少名领队", "参观团至少安排 3 名领队。"),
        ("每份报告有几张图", "每份报告的第2张图是区域图。"),
        ("退款申请后要等几天", "退款申请后要等 3 个工作日。"),
    ],
)
def test_same_unit_does_not_override_a_different_role_or_condition(question, text):
    from insight_agent.quantity import requested_quantity

    assert requested_quantity(question).passage(text) is None


@pytest.mark.parametrize(
    "question,text",
    [
        ("每批货物最多安排多少名司机", "每批货物均需装箱，最多安排 3 名司机。"),
        (
            "员工工牌编号最长允许几个字符",
            "员工工牌编号只限数字和字母，最长 12 个字符。",
        ),
        ("仓库报警后多久响应", "仓库报警后要求 2 分钟内响应。"),
        ("PDF 文件的上限为多少 MB", "PDF 文件大小不超过 10 MB。"),
    ],
)
def test_local_subject_can_be_shared_with_a_limit(question, text):
    from insight_agent.quantity import requested_quantity

    assert requested_quantity(question).passage(text) is not None


def ranked(mode, score=9):
    hits = [
        {
            "text": text,
            "chunk_id": "C-test" + str(i),
            "section": "登记说明",
            "bm25_score": value,
        }
        for i, (text, value) in enumerate(
            [
                ("申请单的复印件登记没有上限。", 16),
                ("申请单可在 3 天内登记。", 13),
                (
                    "申请单附有其他登记说明。" * 19 + "\n申请单最多登记 6 名代表。",
                    score,
                ),
            ]
        )
    ]
    return {
        "mode": mode,
        "query": "申请单最多登记几名代表",
        "results": hits,
        "gate_policy": {"bm25_min": 4.9},
    }


@pytest.mark.parametrize("mode", ["bm25", "vector", "hybrid"])
def test_lower_ranked_correct_clause_must_be_read_before_use(mode):
    from insight_agent.excerpts import excerpt_answer, excerpt_hits

    search = ranked(mode)
    selected = excerpt_hits(search)
    assert [r["chunk_id"] for r in selected] == ["C-test2"]
    assert not excerpt_answer([search], search["results"][:2])["claims"]
    (claim,) = excerpt_answer([search], selected)["claims"]
    assert claim["quote"] == "申请单最多登记 6 名代表。"
    assert claim["chunk_id"] == selected[0]["chunk_id"]


def test_lower_ranked_item_below_threshold_cannot_supply_the_number():
    from insight_agent.excerpts import excerpt_answer, excerpt_hits

    search = ranked("bm25", 2)
    selected = excerpt_hits(search)
    assert selected == search["results"][:2]
    assert not excerpt_answer([search], selected)["claims"]


def test_one_missing_quantity_prevents_a_successful_compound_answer(tmp_path):
    db = Store(tmp_path / "pair.db")
    db.stage("rooms", "机房管理", "每间机房最多能容纳二十台交换机。服务器必须登记。")
    db.publish("rooms", 1, None)
    run = run_question(
        db, "HTTP 403 权限不足怎么排查？每间机房最多能容纳多少台服务器？"
    )
    assert run["result"]["decision"] == "needs_info"
    assert run["result"]["claims"] == []
    assert "服务器" in run["result"]["questions"][0]


def test_two_quantities_must_not_share_a_single_measurement():
    first = "订单日志保留几天"
    second = "订单日志最多能备份几次"
    parts, prompt = plan_offline_queries(first + "，" + second, [])
    assert not parts and prompt[0] == "split_question"
    assert "用问号分开" in prompt[1]
    assert plan_offline_queries(first + "？" + second, []) == ([first, second], None)
