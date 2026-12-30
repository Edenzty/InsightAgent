"""Check the actual quotes, not just the retrieval hit or the section title."""

from insight_agent.agent import Investigator
from insight_agent.citations import citation_checks
from insight_agent.excerpts import focused_quote, http_codes, select_excerpts
from insight_agent.insights import reason
from insight_agent.store import Store


def ask(store, question):
    sid = store.new_session()["id"]
    task = store.create_run(sid, question, "offline", "excerpt-" + sid)
    run = Investigator(store).execute(task["id"])
    assert run["status"] == "SUCCEEDED", run["error"]
    return run["result"], store.markdown(task["id"])


def test_focus_and_export_late_sentence_instead_of_boilerplate(tmp_path):
    store = Store(tmp_path / "manual.db")
    intro = "本章介绍设备编号、使用环境、登记地点和办公室位置。"
    deadline = "设备故障登记后应在 25 分钟内联系值班员。节假日延至次日。"
    store.stage("desktop", "办公手册", intro * 9 + "\n" + deadline)
    store.publish("desktop", 1, None)
    result, markdown = ask(store, "设备故障登记后应在几分钟内联系值班员？")
    assert result["decision"] == "answer"
    claim = result["claims"][0]
    assert deadline in claim["quote"] == claim["text"]
    assert deadline in markdown
    assert citation_checks(result)[0]["quote_lines"] == [[1, 1]]


def test_two_questions_can_use_distant_parts_of_one_read(tmp_path):
    store = Store(tmp_path / "two.db")
    first = "仓库发货时间固定为上午九点。"
    last = "货损赔付申请需要保留快递面单。"
    store.stage("orders", "发货处理", first + "库存按周盘点并报告。" * 25 + last)
    store.publish("orders", 1, None)
    result, _ = ask(store, "仓库发货时间固定为几点？货损赔付申请需要保留什么？")
    assert result["decision"] == "answer"
    claims = result["claims"]
    assert any(first in c["quote"] for c in claims)
    assert any(last in c["quote"] for c in claims)
    assert len({c["chunk_id"] for c in claims}) == 1
    assert all(c["quote"] in result["evidence"][0]["text"] for c in claims)


def test_short_high_ranked_snippet_does_not_break_answer_validation(tmp_path):
    store = Store(tmp_path / "short.db")
    store.stage("limit", "报销凭证最长保留期限", "七天。")
    store.publish("limit", 1, None)
    result, markdown = ask(store, "报销凭证最长保留期限是多久？")
    assert result["decision"] == "needs_info" and result["questions"]
    assert not result["claims"] and "## 引用来源" not in markdown


def test_weak_second_hit_is_still_read_but_not_presented_as_a_citation(tmp_path):
    store = Store(tmp_path / "weak.db")
    result, markdown = ask(store, "TLS 证书校验失败该查什么？")
    first, second = result["evidence"]
    assert second["bm25_score"] < 4.9 <= first["bm25_score"]
    assert [claim["chunk_id"] for claim in result["claims"]] == [first["chunk_id"]]
    assert second["chunk_id"] in markdown.split("## 已读但未引用的资料")[1]


def test_keep_both_sources_when_terms_match_even_if_deadlines_differ():
    hits = [
        {"chunk_id": name, "text": text, "section": "登记", "bm25_score": 8}
        for name, text in [("a", "登记后等 3 天。"), ("b", "登记后等 5 天。")]
    ]
    lookup = {"query": "登记后等几天", "mode": "bm25", "results": hits}
    assert len(select_excerpts([lookup, lookup], hits)[0]) == 2
    assert not select_excerpts([lookup], [])[0]


def test_no_invented_ellipsis_or_broken_sentence_when_no_short_window_fits():
    line = "本机离线运行，" + "附加限制，" * 40 + "不能同步到外部。"
    assert focused_quote("另见说明。\n" + line, "本机离线运行") == line
    assert focused_quote(line, "仅匹配标题") == line


def test_do_not_answer_an_unseen_http_code_with_a_different_one(tmp_path):
    store = Store(tmp_path / "http.db")
    result, markdown = ask(store, "HTTP 404 权限不足怎么排查？")
    assert result["decision"] == "needs_info" and not result["claims"]
    assert reason(result["engine"], result["summary"]) == "missing_detail_evidence"
    assert "404" in result["questions"][0]
    assert "## 引用来源" not in markdown
    assert "403 权限不足" in markdown.split("## 已读但未引用的资料")[1]


def test_comparisons_need_each_code_and_do_not_mix_unrelated_advice(tmp_path):
    store = Store(tmp_path / "compare.db")
    result, _ = ask(store, "HTTP 401 和 403 有什么区别？")
    quotes = [c["quote"] for c in result["claims"]]
    assert len(quotes) == 2
    assert all(any(code in q for q in quotes) for code in ("401", "403"))
    result, _ = ask(store, "HTTP 403 和 404 有什么区别？")
    assert result["decision"] == "needs_info" and not result["claims"]
    result, _ = ask(store, "HTTP 403 权限不足怎么排查？")
    assert len(result["claims"]) == 1 and "403" in result["claims"][0]["quote"]


def test_action_absent_from_a_matching_handbook_does_not_pass(tmp_path):
    store = Store(tmp_path / "topic.db")
    store.stage("vpn", "访客通行证", "访客通行证在一楼登记后领取。")
    store.publish("vpn", 1, None)
    result, _ = ask(store, "访客通行证能否延期生效？")
    assert result["decision"] == "needs_info" and not result["claims"]
    assert "延期生效" in result["questions"][0]
    result, _ = ask(store, "访客通行证能否在一楼登记？")
    assert result["decision"] == "answer" and "一楼" in result["claims"][0]["quote"]


def test_one_unmatched_action_prevents_a_partial_compound_answer(tmp_path):
    store = Store(tmp_path / "compound.db")
    result, _ = ask(store, "HTTP 403 权限不足怎么排查？SQL 事务能否导出照片？")
    assert result["decision"] == "needs_info" and not result["claims"]
    assert "导出照片" in result["questions"][0]


def test_http_code_selection_skips_durations_and_longer_identifiers():
    assert http_codes("HTTP 403、401 与 HTTP 404") == {"401", "403", "404"}
    assert http_codes("http状态码：504") == {"504"}
    assert not http_codes("HTTP 500 毫秒，HTTP 4000，HTTP 500ms，HTTP 429 次")
