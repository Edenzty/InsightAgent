"""Recount the paired offline archive. No model calls, downloads or database access."""

import csv
import hashlib
import json
from collections import Counter
from pathlib import Path

import pytest

DATA = Path(__file__).resolve().parents[1] / "docs" / "public-evaluation"


@pytest.fixture(scope="module")
def archive():
    index = json.loads((DATA / "summary.json").read_text(encoding="utf-8"))
    path = DATA / "cases.csv"
    assert (
        hashlib.sha256(path.read_bytes()).hexdigest() == index["published_cases_sha256"]
    )
    with path.open(encoding="utf-8-sig", newline="") as stream:
        rows = list(csv.DictReader(stream))
    assert len(rows) == index["paired_questions"] == 200
    assert len({row["question_id"] for row in rows}) == len(rows)
    assert all(row["question_id"] and row["gold_passage_sha256"] for row in rows)
    return rows, index


@pytest.mark.parametrize("method", ["bm25", "vector", "hybrid"])
def test_retrieval_metrics_include_misses(archive, method):
    rows, summary = archive
    ranks = [int(r[f"{method}_rank_at_5"] or 0) for r in rows]
    assert all(0 <= rank <= 5 for rank in ranks)
    hits = sum(bool(rank) for rank in ranks)
    saved = summary["retrieval"][method]
    assert hits == saved["hits_at_5"]
    assert saved["recall_at_5"] == pytest.approx(hits / len(rows))
    assert saved["mrr_at_5"] == pytest.approx(
        sum(1 / rank for rank in ranks if rank) / len(rows)
    )


def joint(row, name):
    return (
        row[f"{name}_exact_match"] == "1"
        and row[f"{name}_citation_status"] == "verified"
        and row[f"{name}_cited_passage_sha256"] == row["gold_passage_sha256"]
    )


@pytest.mark.parametrize("name", ["direct", "retrieved", "anchored"])
def test_citations_and_answer_accuracy_are_separate(archive, name):
    rows, summary = archive
    saved = summary["answers"][name]
    for r in rows:
        assert r[f"{name}_exact_match"] in {"0", "1"}
        assert r[f"{name}_grounded_exact"] == str(int(joint(r, name))), r["question_id"]
    statuses = Counter(r[f"{name}_citation_status"] for r in rows)
    assert statuses == saved["citation_statuses"]
    assert statuses["verified"] == saved["verifiable_quotes"]
    assert sum(int(r[f"{name}_exact_match"]) for r in rows) == saved["exact_matches"]
    assert sum(joint(r, name) for r in rows) == saved["grounded_exact_answers"]


def test_changes_in_both_directions_remain_visible(archive):
    rows, _ = archive
    changes = Counter((joint(r, "retrieved"), joint(r, "anchored")) for r in rows)
    assert changes[False, True] == 45
    assert changes[True, False] == 20
