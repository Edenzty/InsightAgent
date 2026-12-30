"""Exact feature questions should not borrow a nearby capability."""

import pytest

from insight_agent.excerpts import excerpt_answer


def ask(mode, query, text):
    chunk = {"chunk_id": "C-test", "section": "登录", "text": text}
    return excerpt_answer([{"query": query, "mode": mode, "results": [chunk]}], [chunk])


@pytest.mark.parametrize("mode", ["bm25", "vector", "hybrid"])
def test_require_the_named_feature_in_the_actual_excerpt(mode):
    question = "客户端支持扫码登录吗"
    refused = ask(mode, question, "客户端支持账号和密码登录。")
    assert refused["decision"] == "needs_info" and not refused["claims"]
    assert "扫码登录" in refused["questions"][0]
    denied = ask(mode, question, "客户端暂不支持扫码登录。")
    assert denied["decision"] == "answer"
    assert "不支持扫码登录" in denied["claims"][0]["quote"]
    assert ask(mode, "客户端支持 USB 接口吗", "仅允许使用 usb接口。")["claims"]


@pytest.mark.parametrize("mode", ["vector", "hybrid"])
def test_nearby_action_alone_is_insufficient(mode):
    actual = ask(mode, "机器证书能否补发", "机器证书可在此页面申请。")
    assert actual["decision"] == "needs_info"
    assert ask(mode, "机器证书能否补发", "机器证书可以申请补发。")["claims"]


def test_technical_support_subject_is_not_a_request_for_a_feature():
    actual = ask("bm25", "技术支持需要登录工单平台吗", "技术支持需要先登录系统。")
    assert actual["decision"] == "answer"
