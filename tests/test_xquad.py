from copy import deepcopy
import pytest
from scripts.xquad_zh import negatives, snapshot, VARIANTS
from scripts.xquad_results import check_rank, check_answer, paired
from insight_agent.answer_benchmark import assess_output


def example():
    chunks = [
        {
            "chunk_id": "a",
            "text": "手册的修订号是 R17，旧记录仍可查。",
            "document_id": "a",
            "revision": 1,
            "section": "",
            "title": "",
        },
        {"chunk_id": "b", "text": "其他内容"},
    ]
    q = {
        "id": "one",
        "topic": 0,
        "gold": "a",
        "question": "修订号？",
        "labels": ["R17"],
    }
    ident = {k: q[k] for k in ("id", "topic", "gold")}
    ranking = dict(
        **ident,
        kind="positive",
        snapshot=snapshot(chunks)["id"],
        modes={m: dict(top5=["a"], gate=True) for m in ("bm25", "vector", "hybrid")},
    )
    raw = {"answer": "R17", "quote": "手册的修订号是 R17", "source": 1}
    conditions = {
        v: assess_output(
            raw, [] if v == "direct" else chunks[:1], v == "anchored", q["labels"], "a"
        )
        for v in VARIANTS
    }
    return chunks, q, ranking, dict(**ident, sources=["a"], conditions=conditions)


def test_removed_pool_excludes_whole_topic_and_answer_alias():
    chunks, q, _, _ = example()
    probes = [q, dict(q, topic=1, gold="b", id="two", labels=["其他内容"])]
    assert [s["chunks"] for _, s in negatives(chunks, probes)] == [
        [chunks[1]],
        [chunks[0]],
    ]
    chunks[1]["text"] += " ｒ１７ "
    assert [p["id"] for p, _ in negatives(chunks, probes)] == ["two"]
    probes[1]["topic"] = 0
    assert all(not s["chunks"] for _, s in negatives(chunks, probes))


@pytest.mark.parametrize("problem", ["shifted", "outside", "duplicate", "gate", "pool"])
def test_rank_check_rejects_wrong_pool_or_candidate(problem):
    chunks, q, r, _ = example()
    pool = snapshot(chunks)
    assert check_rank(r, q, pool, "positive")["bm25"]["rank"] == 1
    if problem == "shifted":
        r["id"] = "other"
    if problem == "outside":
        r["modes"]["bm25"]["top5"] = ["c"]
    if problem == "duplicate":
        r["modes"]["hybrid"]["top5"] = ["a", "a"]
    if problem == "gate":
        r["modes"]["vector"]["gate"] = 1
    if problem == "pool":
        pool["id"] = "old"
    with pytest.raises(ValueError):
        check_rank(r, q, pool, "positive")


@pytest.mark.parametrize("problem", ["switched", "score", "omitted", "credited"])
def test_answers_are_rescored_before_summarizing(problem):
    chunks, q, r, a = example()
    source = {c["chunk_id"]: c for c in chunks}
    check_answer(a, q, r, source)
    if problem == "switched":
        a["sources"] = ["b"]
    if problem == "score":
        a["conditions"]["anchored"]["char_f1"] = 0
    if problem == "omitted":
        del a["conditions"]["direct"]
    if problem == "credited":
        a["conditions"]["retrieved"]["error"] = "Timeout"
    with pytest.raises(ValueError):
        check_answer(a, q, r, source)


def test_paired_retains_both_directions_of_change():
    *_, a = example()
    rows = []
    for i in range(4):
        r = deepcopy(a)
        r["id"] = str(i)
        r["conditions"]["anchored"]["grounded_exact"] = bool(i & 1)
        r["conditions"]["retrieved"]["grounded_exact"] = bool(i & 2)
        rows.append(r)
    assert paired(rows) == {
        "lost": ["2"],
        "gained": ["1"],
        "both": ["3"],
        "neither": ["0"],
    }
