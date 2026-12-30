import json

from insight_agent.decision_audit import CASES, DECISIONS, score, summarize
from insight_agent.evaluation import CASES as PRIOR
from insight_agent.store import Store


def test_new_questions_and_targets_are_well_formed(tmp_path):
    cases = json.loads(CASES.read_bytes())
    previous = json.loads(CASES.with_name("benchmark_cases.json").read_bytes())["cases"]
    old = {r["question"] for r in previous} | {r[0] for r in PRIOR}
    assert len({r[0] for r in cases}) == len({r[1] for r in cases}) == len(cases) == 20
    assert not old.intersection(r[1] for r in cases)
    sections = {
        c["document_id"] + "/" + c["section"]
        for c in Store(tmp_path / "test.db").snapshot()["chunks"]
    }
    for _, _, expected, gold in cases:
        assert (
            expected in DECISIONS
            and bool(gold) == (expected == "answer")
            and set(gold) <= sections
        )


def test_reading_the_right_source_does_not_count_as_citing_it():
    chunks = [
        {"chunk_id": c, "document_id": "doc", "section": c, "text": "original"}
        for c in ("a", "b")
    ]
    result = {
        "decision": "answer",
        "evidence": chunks,
        "claims": [{"chunk_id": "a", "quote": "original"}],
    }
    run = {"result": result, "status": "SUCCEEDED"}
    assert score("answer", ["doc/a"], run)["passed"]
    assert not score("answer", ["doc/a", "doc/b"], run)["passed"]
    result["claims"][0]["quote"] = "invented"
    assert not score("answer", ["doc/a"], run)["passed"]


def test_failure_is_not_a_correct_refusal():
    row = {
        "expected": "out_of_scope",
        "id": "X",
        **score("out_of_scope", [], {"status": "FAILED"}),
    }
    assert summarize([row])["by_decision"]["out_of_scope"] == {
        "cases": 1,
        "passed": 0,
        "actual": {"failed": 1},
    }
    assert not score(
        "needs_info",
        [],
        {"status": "SUCCEEDED", "result": {"decision": "needs_info", "questions": []}},
    )["passed"]


def test_static_advice_and_live_measurements_are_distinct():
    from insight_agent.agent import asks_for_live_data

    assert asks_for_live_data("请查此刻接口失败率是多少")
    assert asks_for_live_data("当前队列有几个请求")
    assert not asks_for_live_data("如何排查当前队列有几个请求？")
    assert not asks_for_live_data("我的账号出现 403 应检查什么权限")
    assert not asks_for_live_data("每次最多可以调用多少次工具")


def test_partial_compound_question_names_missing_part(tmp_path):
    from insight_agent.agent import Investigator

    store = Store(tmp_path / "partial.db")
    task = store.create_run(
        store.new_session()["id"],
        "SQL 事务失败怎么回滚；游泳馆几点开门？",
        "offline",
        "partial-case",
    )
    answer = Investigator(store).execute(task["id"])["result"]
    assert answer["decision"] == "needs_info" and not answer["claims"]
    assert "游泳馆" in answer["questions"][0]


def test_live_quantity_question_cannot_use_a_manual_as_current_data(tmp_path):
    from insight_agent.agent import Investigator

    store = Store(tmp_path / "live.db")
    task = store.create_run(
        store.new_session()["id"],
        "目前网关超时，当前 HTTP 504 请求有多少？",
        "offline",
        "live-case",
    )
    answer = Investigator(store).execute(task["id"])["result"]
    assert answer["decision"] == "out_of_scope" and not answer["claims"]


def test_holdout_questions_are_separate():
    holdout = json.loads(CASES.with_name("decision_holdout.json").read_bytes())
    prior = json.loads(CASES.read_bytes())
    seen = {r[1] for r in prior} | {r[0] for r in PRIOR}
    seen.update(
        r["question"]
        for r in json.loads(CASES.with_name("benchmark_cases.json").read_bytes())[
            "cases"
        ]
    )
    questions = {r[1] for r in holdout}
    assert len(holdout) == len(questions) == len({r[0] for r in holdout}) == 12
    assert not seen & questions
    assert all(sum(r[2] == kind for r in holdout) == 4 for kind in DECISIONS)


def test_long_conversation_prefix_cannot_replace_the_new_question():
    from insight_agent.agent import plan_offline_queries

    previous = [{"question": "先查一下接口。" * 80}]
    followup = "刚才提到的版本需要检查哪些配置？"
    queries, clarification = plan_offline_queries(followup, previous)
    assert queries == []
    assert clarification[0] == "rewrite_followup"

    queries, clarification = plan_offline_queries("HTTP 403？TLS 证书？", previous)
    assert queries == ["HTTP 403", "TLS 证书"]
    assert clarification is None
