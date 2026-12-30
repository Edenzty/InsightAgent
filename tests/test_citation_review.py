import pytest
from fastapi.testclient import TestClient

from insight_agent.agent import check_answer
from insight_agent.app import create_app
from insight_agent.citations import citation_checks
from insight_agent.store import digest


@pytest.mark.parametrize(
    "text,quote,expected",
    [
        ("48 小时", "复核时限 24 小时。", "quantity"),
        ("2 小时", "复核时限 12 小时。", "quantity"),
        ("24 天", "复核时限 24 小时。", "quantity"),
        ("1 天", "复核时限 24 小时。", "quantity"),
        ("1.5秒", "时限 １.５ 秒。", "paraphrase"),
        ("401 身份认证", "401 身份认证先核对令牌。", "excerpt"),
        ("允许提交", "禁止提交申请。", "paraphrase"),
        ("    ", "禁止提交申请。", "empty"),
    ],
)
def test_hints_do_not_claim_semantic_verification(text, quote, expected):
    result = {"claims": [{"text": text, "quote": quote}]}
    assert citation_checks(result)[0]["kind"] == expected


@pytest.mark.parametrize("field", ["quote", "text", "summary"])
def test_blank_but_long_enough_fields_are_invalid(field):
    claim = {"chunk_id": "C-guide", "text": "申请时限", "quote": "申请时限为 24 小时。"}
    value = {
        "decision": "answer",
        "summary": "有资料",
        "claims": [claim],
        "questions": [],
    }
    (value if field == "summary" else claim)[field] = "     "
    with pytest.raises(ValueError, match="blank"):
        check_answer(value, {"C-guide": {"text": "     申请时限为 24 小时。"}})


def test_empty_followup_is_not_a_clarification():
    with pytest.raises(ValueError, match="blank"):
        check_answer(
            {
                "decision": "needs_info",
                "summary": "请补充",
                "claims": [],
                "questions": [" "],
            },
            {},
        )


def test_two_claims_on_one_source_keep_their_own_checks_and_review_hash(tmp_path):
    with TestClient(create_app(tmp_path / "review.db")) as client:
        store = client.app.state.store
        quote = "复核申请时限为 24 小时。"
        store.stage("guide", "手册", quote)
        store.publish("guide", 1, None)
        run = store.create_run(
            store.new_session()["id"],
            "复核时限是多少？",
            "offline",
            "two-claims",
            document_ids=["guide"],
        )
        (chunk,) = run["snapshot"]["chunks"]
        claims = [
            {"text": t, "quote": quote, "chunk_id": chunk["chunk_id"]}
            for t in ("24 小时", "48 小时")
        ]
        result = check_answer(
            {
                "decision": "answer",
                "summary": "已找到资料",
                "claims": claims,
                "questions": [],
            },
            {chunk["chunk_id"]: chunk},
        )
        result.update(engine="synthetic", evidence=[chunk])
        rid = run["id"]
        assert store.claim_run(rid)
        store.complete(rid, result, [])
        store.review(rid, "partially_supported")
        path = f"/api/runs/{rid}"
        saved = store.save_note(rid)
        record = client.get(path).json()
        first, second = record["citation_checks"]
        assert first["kind"] == "excerpt" and second["kind"] == "quantity"
        assert "48小时" in second["message"]
        assert second["message"] in client.get(path + "/export").text
        note = client.get("/api/notes").json()[0]
        assert note["citation_checks"] == [first, second]
        assert note["markdown"] == saved["markdown"]
        assert record["result"] == result and record["feedback"][
            "result_hash"
        ] == digest(result)


@pytest.mark.parametrize(
    "source,quote,lines",
    [
        ("未通过\n需复核。\n未通过\n需复核。", "未通过\n需复核。", [[0, 1], [2, 3]]),
        ("aaaaaa", "aaaaa", [[0, 0], [0, 0]]),
        ("另一条\n需复核。\n", "需复核。\n", [[1, 1]]),
        ("另一条\n需复核。", "不存在的引文", []),
    ],
)
def test_quote_occurrences_are_relative_to_the_read_chunk(source, quote, lines):
    result = {
        "claims": [{"chunk_id": "C-one", "text": "需复核", "quote": quote}],
        "evidence": [
            {"chunk_id": "C-one", "text": source},
            {"chunk_id": "C-other", "text": quote},
        ],
    }
    (check,) = citation_checks(result)
    assert check["quote_lines"] == lines
    assert ("2 处相同引文" in check["message"]) == (len(lines) == 2)
    assert ("未能定位" in check["message"]) == (not lines)


def test_ambiguous_explicit_quote_is_flagged_without_modifying_stored_results(tmp_path):
    with TestClient(create_app(tmp_path / "multi.db")) as client:
        store = client.app.state.store
        quote = "需在 24 小时内提交。"
        store.stage(
            "hours", "提交规则", f"## 时限\n工作日{quote}\n请区分场景。\n节假日{quote}"
        )
        store.publish("hours", 1, None)
        run = store.create_run(
            store.new_session()["id"],
            "工作日提交时限是多少？",
            "offline",
            "multi-quote-check",
            document_ids=["hours"],
        )
        (chunk,) = run["snapshot"]["chunks"]
        claim = {"chunk_id": chunk["chunk_id"], "text": "24 小时", "quote": ""}
        value = {
            "decision": "answer",
            "summary": "合成校验",
            "claims": [claim],
            "questions": [],
        }
        pool = {chunk["chunk_id"]: chunk}
        with pytest.raises(ValueError, match="extractive_answer_not_unique"):
            check_answer(value, pool)
        claim["quote"] = quote
        result = check_answer(value, pool)
        result.update(engine="synthetic", evidence=[chunk])
        rid = run["id"]
        assert store.claim_run(rid)
        store.complete(rid, result, [])
        store.review(rid, "partially_supported")
        saved = store.save_note(rid)
        path = f"/api/runs/{rid}"
        record = client.get(path).json()
        (check,) = record["citation_checks"]
        assert check["kind"] == "excerpt"
        assert check["quote_lines"] == [[0, 0], [2, 2]]
        assert "2 处相同引文" in check["message"]
        assert check["message"] in client.get(path + "/export").text
        (note,) = client.get("/api/notes").json()
        assert note["citation_checks"] == [check]
        assert note["markdown"] == saved["markdown"]
        assert record["result"] == result
        assert record["feedback"]["result_hash"] == digest(result)


def test_legacy_source_without_saved_text_does_not_invent_a_location():
    result = {
        "claims": [{"chunk_id": "C-old", "text": "48 小时", "quote": "时限 24 小时。"}],
        "evidence": [{"chunk_id": "C-old"}],
    }
    (check,) = citation_checks(result)
    assert check["kind"] == "quantity" and "quote_lines" not in check
