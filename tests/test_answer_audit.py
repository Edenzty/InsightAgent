"""Only public per-question flags are needed by the usual offline suite."""

import csv
import json

import pytest

from scripts.verify_answers import ARCHIVE, audit, condition, verify_cases


def load_archive():
    with (ARCHIVE / "cases.csv").open(encoding="utf-8-sig", newline="") as f:
        rows = list(csv.DictReader(f))
    return rows, json.loads((ARCHIVE / "summary.json").read_bytes())


def test_compare_same_questions_and_preserve_both_directions():
    report = audit()
    assert report["n"] == 200
    for name, expected in [
        ("exact_match", (86, 49, 15, 50, 17)),
        ("grounded_exact", (47, 45, 20, 88, 12.5)),
    ]:
        values = report["metrics"][name]
        assert (
            tuple(
                values[k]
                for k in ("both", "gained", "lost", "neither", "difference_pp")
            )
            == expected
        )
        gained, lost = set(values["gain_ids"]), set(values["loss_ids"])
        assert len(gained) == expected[1] and len(lost) == expected[2]
        assert gained.isdisjoint(lost)
    assert report["cross_checks"]["anchored"] == {
        "exact_but_not_grounded": {"anchor_rejected": 43},
        "verified_but_not_exact": 51,
    }


def test_unverified_cannot_be_counted_as_grounded():
    rows, _ = load_archive()
    first = rows[0]
    assert first["anchored_citation_status"] == "anchor_rejected"
    with pytest.raises(ValueError, match="grounded"):
        condition(first | {"anchored_grounded_exact": "1"}, "anchored")
    with pytest.raises(ValueError, match="unverified"):
        condition(
            first | {"anchored_cited_passage_sha256": first["gold_passage_sha256"]},
            "anchored",
        )
    with pytest.raises(ValueError, match="F1"):
        condition(first | {"anchored_char_f1": "nan"}, "anchored")


def test_reject_mixed_or_edited_archives(tmp_path):
    rows, summary = load_archive()
    with pytest.raises(ValueError, match="sample size"):
        verify_cases(rows[:-1], summary)
    with pytest.raises(ValueError, match="repeated"):
        verify_cases(rows[:-1] + [rows[0]], summary)
    summary["answers"]["anchored"]["grounded_exact_answers"] += 1
    with pytest.raises(ValueError, match="grounded"):
        verify_cases(rows, summary)
    (tmp_path / "summary.json").write_bytes((ARCHIVE / "summary.json").read_bytes())
    (tmp_path / "cases.csv").write_bytes((ARCHIVE / "cases.csv").read_bytes() + b" ")
    with pytest.raises(ValueError, match="SHA-256"):
        audit(tmp_path)


def test_public_replay_checks_inputs_before_loading_corpus(tmp_path):
    pytest.importorskip("pyarrow")
    for name in (
        "report.json",
        "answer-report-200.json",
        "answer-report-200-anchored.json",
    ):
        (tmp_path / name).write_text("{}")
    with pytest.raises(ValueError, match="SHA-256"):
        audit(raw_dir=tmp_path)


def test_published_changes_match_the_public_rows():
    saved = json.loads((ARCHIVE / "paired.json").read_bytes())
    stats = saved.pop("paired_bootstrap")
    raw = saved.pop("local_replay")
    assert saved == audit()
    assert set(stats["intervals_95_pp"]) == set(saved["metrics"])
    diagnostic = raw["exact_but_rejected_in_gold_only"]
    ids = [item for group in diagnostic.values() for item in group]
    rows, _ = load_archive()
    rejected = {
        r["question_id"]
        for r in rows
        if r["anchored_exact_match"] == "1"
        and r["anchored_citation_status"] == "anchor_rejected"
    }
    assert set(ids) == rejected and len(ids) == len(rejected)
