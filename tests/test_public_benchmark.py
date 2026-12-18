from insight_agent.public_benchmark import build_cases


def test_preserves_candidate_pool_and_rejects_unverified_answer_offsets():
    first = {
        "id": "first",
        "context": "示例城市位于山谷。",
        "question": "城市位于哪里？",
        "answers": {"text": ["山谷"], "answer_start": [6]},
    }
    second = {
        "id": "second",
        "context": first["context"],
        "question": "城市所处的地形是什么？",
        "answers": first["answers"],
    }
    invalid = {
        "id": "invalid",
        "context": "示例河流流向大海。",
        "question": "河流流向哪里？",
        "answers": {"text": ["大海"], "answer_start": [0]},
    }
    rows = [first, second, invalid]
    chunks, cases = build_cases(rows, maximum=5)
    assert len(chunks) == 2
    assert len(cases) == 1 and cases[0]["id"] in {"first", "second"}
    assert cases[0]["gold"] in {chunk["chunk_id"] for chunk in chunks}
    assert (chunks, cases) == build_cases(list(reversed(rows)), maximum=5)
