"""Replay the default retriever, without a model, against the paired manual archive."""

import hashlib
import json
from pathlib import Path

from insight_agent.semantic import Retriever
from insight_agent.store import Store

ROOT = Path(__file__).resolve().parents[1]


def positions(gold, results):
    """Retain each labelled section's first position, including partial misses."""
    ranks = {}
    for rank, chunk in enumerate(results[:5], 1):
        ranks.setdefault((chunk["document_id"], chunk["section"]), rank)
    return {
        (g["document_id"], g["section"]): ranks.get((g["document_id"], g["section"]))
        for g in gold
    }


def test_frozen_bm25_per_question_no_new_misses_or_gate_errors(tmp_path):
    saved = json.loads((ROOT / "docs/v3/retrieval-test.json").read_text("utf-8"))
    dataset = (ROOT / "insight_agent/benchmark_cases.json").read_bytes()
    assert hashlib.sha256(dataset).hexdigest() == saved["dataset_sha256"]
    cases = {c["id"]: c for c in json.loads(dataset)["cases"] if c["split"] == "test"}
    assert len(cases) == len(saved["rows"]) == 40
    assert {row["id"] for row in saved["rows"]} == set(cases)
    store = Store(tmp_path / "frozen.db")
    engine = Retriever(store)
    snapshot = store.snapshot()
    corpus = json.dumps(snapshot, sort_keys=True, ensure_ascii=False).encode()
    assert hashlib.sha256(corpus).hexdigest() == saved["corpus_sha256"]

    regressions = []
    for row in saved["rows"]:
        case = cases[row["id"]]
        assert all(case[k] == row[k] for k in ("question", "relevant", "gold"))
        old = row["methods"]["bm25"]
        new = engine.retrieve(snapshot, case["question"])
        assert new["mode"] == "bm25"
        if (
            old["evidence_gate"] == case["relevant"]
            and new["evidence_gate"] != case["relevant"]
        ):
            regressions.append(
                (row["id"], "gate", old["evidence_gate"], new["evidence_gate"])
            )
        before = positions(case["gold"], old["results"])
        after = positions(case["gold"], new["results"])
        for section, rank in before.items():
            if rank and (not after[section] or after[section] > rank):
                regressions.append((row["id"], section, rank, after[section]))
    assert not regressions, regressions
