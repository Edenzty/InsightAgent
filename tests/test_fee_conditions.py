"""A normal rate for an item cannot imply the charge for a different event."""

import pytest

from insight_agent.excerpts import excerpt_answer

EVENTS = [
    (
        "钥匙遗失",
        "更衣室鞋柜钥匙丢了要赔多少钱？",
        "更衣室鞋柜钥匙遗失需赔偿 15 元。",
        "更衣室鞋柜面向所有学员免费开放。",
    ),
    (
        "损坏赔偿",
        "借用的显示器损坏需要赔多少钱？",
        "显示器损坏后赔偿 500 元。",
        "借用显示器的押金为 500 元。",
    ),
    (
        "超期归还",
        "图书逾期归还怎么收费？",
        "图书超期归还按天收取 1 元。",
        "图书归还免费，逾期处理方式另行通知。",
    ),
    (
        "补办证件",
        "补办出入证要多少钱？",
        "出入证补领的工本费为 10 元。",
        "出入证首次领取免费。",
    ),
    (
        "续办年卡",
        "健身年卡续费要多少钱？",
        "健身年卡续期需支付 360 元。",
        "健身年卡首次购买只需 300 元。",
    ),
    (
        "取消预约",
        "取消场地预约需要多少钱？",
        "取消场地预约免收手续费。",
        "场地预约费用为 80 元。",
    ),
]


@pytest.mark.parametrize("mode", ["bm25", "hybrid", "vector"])
@pytest.mark.parametrize("case", EVENTS, ids=[c[0] for c in EVENTS])
def test_matching_charge_event_is_required(mode, case):
    _, q, good, bad = case

    def ask(text):
        hit = {
            "text": text,
            "chunk_id": "C-fee",
            "section": "办理说明",
            "bm25_score": 10,
        }
        return excerpt_answer([{"query": q, "mode": mode, "results": [hit]}], [hit])

    assert ask(good)["decision"] == "answer"
    assert ask(bad)["decision"] == "needs_info"


@pytest.mark.parametrize(
    "q,text",
    [
        ("图书超期怎么收费？", "图书逾期后，每天 1 元。"),
        ("补办胸卡多少钱？", "胸卡需要补办，工本费为 15 元。"),
        ("会议室取消预约怎么收费？", "取消会议室预约，免收手续费。"),
    ],
)
def test_previous_clause_can_supply_an_unpriced_condition(q, text):
    from insight_agent.details import requested_detail

    assert requested_detail(q).matches(text)


@pytest.mark.parametrize(
    "q,text",
    [
        ("补办胸卡需要多少钱？", "补办胸卡请先登记。首次办卡免费。"),
        ("健身卡续费多少钱？", "健身卡续费请联系前台，首年价格为 200 元。"),
        ("图书遗失要赔多少钱？", "图书遗失请登记，超期归还每天 1 元。"),
    ],
)
def test_another_price_cannot_be_borrowed(q, text):
    from insight_agent.details import requested_detail

    assert not requested_detail(q).matches(text)


def test_service_fee_is_not_a_renewal_and_phrase_must_follow_the_event():
    from insight_agent.details import requested_detail

    assert not requested_detail("手续费是多少？").events
    question = requested_detail("图书超期要多少钱？")
    text = "图书借阅免费，超期后，每日 2 元。"
    assert question.supports_phrase(text, "2 元")
    assert not question.supports_phrase(text, "免费")


@pytest.mark.parametrize(
    "query,other",
    [
        ("帐篷逾期归还怎么收费？", "自行车超时归还按小时收取 4 元。"),
        ("借用相机损坏要赔多少钱？", "借用镜头损坏要赔 300 元。"),
        ("补办借书证要多少钱？", "补办出入证需交 50 元。"),
        ("电动车逾期归还怎么收费？", "电动车租赁请提前登记。照相机超期归还每天 8 元。"),
    ],
)
def test_action_alone_is_not_a_subject(query, other):
    from insight_agent.details import requested_detail

    assert not requested_detail(query).matches(other)
