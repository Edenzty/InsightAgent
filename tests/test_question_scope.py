"""The same words can be out of scope or documented in the user's own manuals."""

import pytest

from insight_agent.agent import Investigator, plan_offline_queries
from insight_agent.excerpts import http_codes
from insight_agent.insights import reason
from insight_agent.store import Store


@pytest.fixture
def workspace(tmp_path):
    store = Store(tmp_path / "focus.db")
    return store, Investigator(store)


def ask(workspace, q, docs=None):
    store, agent = workspace
    sid = store.new_session()["id"]
    task = store.create_run(sid, q, "offline", "probe-" + sid, document_ids=docs)
    completed = agent.execute(task["id"])
    assert completed["status"] == "SUCCEEDED"
    return completed["result"]


@pytest.mark.parametrize(
    ("question", "expected"),
    [
        ("数据库课程的补考是哪一天？", "4月18日"),
        ("请列出本周刚发布的电影", "海边的信"),
    ],
)
def test_current_manual_can_supply_the_requested_subject(workspace, question, expected):
    store, _ = workspace
    missing = ask(workspace, question)
    assert missing["decision"] == "out_of_scope" and not missing["claims"]
    assert reason(missing["engine"], missing["summary"]) == "missing_subject"
    store.stage(
        "campus",
        "校内安排",
        "## 数据库课程\n数据库课程的补考安排在4月18日。\n## 文化中心\n本周刚发布的电影包括《海边的信》。",
    )
    store.publish("campus", 1, None)
    present = ask(workspace, question)
    assert present["decision"] == "answer"
    assert any(expected in c["quote"] for c in present["claims"])
    assert all(c["document_id"] == "campus" for c in present["evidence"])
    limited = ask(workspace, question, ["sql", "knowledge"])
    assert limited["decision"] != "answer"
    assert all(c["document_id"] != "campus" for c in limited.get("evidence", []))


def test_a_date_for_another_event_is_not_a_date_for_this_event(workspace):
    store, _ = workspace
    store.stage(
        "calendar",
        "教务公告",
        "## 数据库课程\n数据库课程的补考时间另行通知。报名时间为4月23日。",
    )
    store.publish("calendar", 1, None)
    result = ask(workspace, "数据库课程的补考是哪一天？")
    assert result["decision"] == "needs_info" and not result["claims"]
    assert "补考" in result["questions"][0]


def test_unrelated_course_does_not_satisfy_the_event(workspace):
    store, _ = workspace
    store.stage("calendar", "教务公告", "## 课程安排\n电路课程的补考在3月8日举行。")
    store.publish("calendar", 1, None)
    result = ask(workspace, "数据库课程的补考是哪一天？")
    assert result["decision"] != "answer"


def test_context_replacement_comparison_and_unrelated_numbers():
    prior = [{"question": "HTTP 401 身份认证怎么排查"}]
    for query in (
        "那 403 呢？",
        "刚才写错了，其实是 HTTP 403",
        "不是 HTTP 401，是 HTTP 403",
    ):
        parts, clarification = plan_offline_queries(query, prior)
        assert not clarification and http_codes(parts[0]) == {"403"}
    for query in ("那 HTTP 401 和 403 呢？", "上面的和 HTTP 403 有什么区别？"):
        parts, _ = plan_offline_queries(query, prior)
        assert http_codes(parts[0]) == {"401", "403"}
    assert plan_offline_queries("那403元呢？", prior)[0] == ["那403元呢"]
    assert plan_offline_queries("那403呢？", [{"question": "租金多少？"}])[0] == [
        "那403呢"
    ]


def test_generic_plea_with_an_actual_subject_still_searches():
    assert plan_offline_queries("一直不行能帮忙看看吗？", [])[1][0] == "missing_details"
    assert plan_offline_queries("网络还是不行，帮忙看看", [])[1] is None
    assert plan_offline_queries("还是不行", [{"question": "HTTP 401"}])[0] == [
        "HTTP 401 还是不行"
    ]
