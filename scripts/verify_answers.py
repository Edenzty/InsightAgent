"""Recompute the frozen public answer comparison without making model calls."""

from __future__ import annotations

import argparse
from collections import Counter
import csv
import hashlib
import io
import json
import math
from pathlib import Path
import re

ROOT = Path(__file__).resolve().parents[1]
ARCHIVE = ROOT / "docs/public-evaluation"
CONDITIONS = ("direct", "retrieved", "anchored")
METRICS = ("exact_match", "grounded_exact")


def require(condition, message):
    if not condition:
        raise ValueError(message)


def checked(path, expected):
    payload = path.read_bytes()
    require(
        hashlib.sha256(payload).hexdigest() == expected,
        "wrong SHA-256 for " + path.name,
    )
    return payload


def verify_cases(rows, summary):
    require(len(rows) == summary["paired_questions"] > 0, "unexpected sample size")
    for key in ("question_id", "gold_passage_sha256"):
        values = {r[key] for r in rows}
        require(len(values) == len(rows) and all(values), "missing or repeated " + key)
    for mode in CONDITIONS:
        data = [condition(row, mode) for row in rows]
        expected = summary["answers"][mode]
        require(expected["completed"] == len(rows), mode + " incomplete")
        for key, saved in [
            ("exact_match", "exact_matches"),
            ("grounded_exact", "grounded_exact_answers"),
        ]:
            require(sum(r[key] for r in data) == expected[saved], mode + " " + key)
        require(
            Counter(r["status"] for r in data) == expected["citation_statuses"],
            mode + " citation statuses",
        )
        require(
            sum(r["status"] == "verified" for r in data)
            == expected["verifiable_quotes"],
            mode + " verified",
        )
        require(
            math.isclose(
                sum(r["char_f1"] for r in data) / len(rows),
                expected["mean_char_f1"],
                abs_tol=1e-9,
            ),
            mode + " F1",
        )


def condition(row, mode):
    key = mode + "_"
    label = row["question_id"] + " " + mode
    for field in METRICS:
        require(row[key + field] in ("0", "1"), label + " invalid indicator")
    em = int(row[key + "exact_match"])
    grounded = int(row[key + "grounded_exact"])
    f1 = float(row[key + "char_f1"])
    status = row[key + "citation_status"]
    cited = row[key + "cited_passage_sha256"]
    gold = row["gold_passage_sha256"]
    require(re.fullmatch("[0-9a-f]{64}", gold), label + " invalid target")
    require(0 <= f1 <= 1, label + " invalid F1")
    require(
        not cited or re.fullmatch("[0-9a-f]{64}", cited), label + " invalid citation"
    )
    require((status == "verified") == bool(cited), label + " unverified citation")
    require(
        grounded == int(em and cited == gold), label + " incompatible grounded exact"
    )
    return {
        "exact_match": em,
        "grounded_exact": grounded,
        "status": status,
        "char_f1": f1,
        "cited": cited,
    }


def paired(rows, metric):
    groups = {(1, 1): "both", (0, 1): "gained", (1, 0): "lost", (0, 0): "neither"}
    ids = {name: [] for name in groups.values()}
    for row in rows:
        pair = tuple(
            int(row[mode + "_" + metric]) for mode in ("retrieved", "anchored")
        )
        ids[groups[pair]].append(row["question_id"])
    counts = {name: len(group) for name, group in ids.items()}
    return counts | {
        "difference_pp": round(
            100 * (counts["gained"] - counts["lost"]) / len(rows), 6
        ),
        "gain_ids": ids["gained"],
        "loss_ids": ids["lost"],
    }


def resample(rows, metric):
    import numpy as np
    from scipy import stats

    def diff(before, after, axis=-1):
        return np.mean(after - before, axis=axis)

    samples = tuple(
        np.array([int(r[m + "_" + metric]) for r in rows])
        for m in ("retrieved", "anchored")
    )
    result = stats.bootstrap(
        samples,
        diff,
        paired=True,
        vectorized=True,
        method="percentile",
        n_resamples=20000,
        batch=500,
        confidence_level=0.95,
        rng=np.random.default_rng(20261227),
    )
    interval = result.confidence_interval
    return [round(float(bound) * 100, 6) for bound in interval]


def audit(archive=ARCHIVE, *, statistics=False, raw_dir=None):
    summary = json.loads((archive / "summary.json").read_bytes())
    data = checked(archive / "cases.csv", summary["published_cases_sha256"])
    rows = list(csv.DictReader(io.StringIO(data.decode("utf-8-sig"), newline="")))
    verify_cases(rows, summary)
    report = {
        "archive_sha256": summary["published_cases_sha256"],
        "n": len(rows),
        "comparison": ["retrieved", "anchored"],
        "metrics": {name: paired(rows, name) for name in METRICS},
    }
    report["cross_checks"] = {}
    for mode in ("retrieved", "anchored"):
        group = [condition(r, mode) for r in rows]
        report["cross_checks"][mode] = {
            "exact_but_not_grounded": dict(
                Counter(
                    r["status"]
                    for r in group
                    if r["exact_match"] and not r["grounded_exact"]
                )
            ),
            "verified_but_not_exact": sum(
                r["status"] == "verified" and not r["exact_match"] for r in group
            ),
        }
    if statistics:
        import scipy
        import numpy as np

        report["paired_bootstrap"] = {
            "numpy": np.__version__,
            "scipy": scipy.__version__,
            "method": "percentile",
            "seed": 20261227,
            "samples": 20000,
            "intervals_95_pp": {metric: resample(rows, metric) for metric in METRICS},
        }
    if raw_dir is not None:
        report["local_replay"] = replay(summary, rows, raw_dir)
    return report


def replay(summary, rows, folder):
    """Recheck locally held original answers. Never select an alternative source."""
    import pyarrow as pa
    import pyarrow.parquet as parquet
    from insight_agent.answer_benchmark import score, verbatim_match, verify_citation
    from insight_agent.public_benchmark import build_cases, digest

    reports = {
        name: json.loads(checked(folder / name, sha))
        for name, sha in summary["raw_report_sha256"].items()
    }
    table = parquet.read_table(
        pa.BufferReader(
            checked(folder / "validation.parquet", summary["dataset_sha256"])
        ),
        columns=["id", "question", "context", "answers"],
    )
    raw = table.to_pylist()
    passages, cases = build_cases(raw, len(rows))
    by_id = {r["id"]: r for r in raw}
    by_hash = {p["chunk_id"]: p for p in passages}
    ranking = reports["report.json"]
    require(
        len(by_id) == len(raw) and len(passages) == summary["candidate_passages"],
        "wrong corpus size",
    )
    require(
        digest("\n".join(by_hash))
        == ranking["corpus_sha256"]
        == summary["corpus_sha256"],
        "corpus mismatch",
    )
    require(ranking["source_sha256"] == summary["dataset_sha256"], "dataset mismatch")
    require(
        ranking["model_fingerprint"] == summary["embedding_fingerprint"],
        "embedding mismatch",
    )
    regular = reports["answer-report-200.json"]
    anchored = reports["answer-report-200-anchored.json"]
    for report in (regular, anchored):
        require(
            report["dataset_sha256"] == summary["dataset_sha256"],
            "answer dataset mismatch",
        )
        require(
            report["retrieval_sha256"] == summary["raw_report_sha256"]["report.json"],
            "retrieval mismatch",
        )
        require(
            report["model"] == summary["generation_model"]
            and report["model_digest"] == summary["generation_weights_sha256"],
            "model mismatch",
        )
        require(report["planned_cases"] == len(rows), "incomplete answer report")
    declined = {"absent": [], "multiple": [], "unique": [], "empty": []}
    checked_quotes = Counter()
    no_selection = Counter()
    count = 0
    for row, case, rank, left, right in zip(
        rows, cases, ranking["rows"], regular["rows"], anchored["rows"], strict=True
    ):
        qid = row["question_id"]
        gold = row["gold_passage_sha256"]
        require(
            qid == case["id"] == rank["id"] == left["id"] == right["id"],
            "different order: " + qid,
        )
        require(
            gold
            == case["gold"]
            == rank["gold"]
            == left["gold_passage"]
            == right["gold_passage"],
            "different label: " + qid,
        )
        ids = rank["modes"]["bm25"]["top5"][:3]
        require(
            ids == left["retrieved_passages"] == right["retrieved_passages"],
            "different retrieval: " + qid,
        )
        selected = [by_hash[k] for k in ids]
        for mode in CONDITIONS:
            saved = (right if mode == "anchored" else left)["conditions"][mode]
            label = qid + " " + mode
            scorecard = condition(row, mode)
            actual = score(saved["answer"], by_id[qid]["answers"]["text"])
            require(
                actual["exact_match"]
                == saved["exact_match"]
                == scorecard["exact_match"],
                "answer mismatch: " + label,
            )
            require(
                math.isclose(actual["char_f1"], saved["char_f1"], abs_tol=1e-9)
                and math.isclose(actual["char_f1"], scorecard["char_f1"], abs_tol=1e-9),
                "F1 mismatch: " + label,
            )
            require(
                saved["citation_status"] == scorecard["status"]
                and (saved["cited_passage"] or "") == scorecard["cited"],
                "citation mismatch: " + label,
            )
            require(
                saved["grounded_exact"] == scorecard["grounded_exact"],
                "grounded score mismatch: " + label,
            )
            require(
                bool(saved["verifiable_quote"]) == bool(scorecard["cited"]),
                "verification mismatch: " + label,
            )
            count += 1
            if scorecard["cited"]:
                require(
                    mode != "direct" and scorecard["cited"] in ids,
                    "cited passage not retrieved: " + label,
                )
                proposed = {
                    "source": ids.index(scorecard["cited"]) + 1,
                    "answer": saved["answer"],
                    "quote": saved["quote"],
                }
                result = verify_citation(proposed, selected, mode == "anchored")
                require(
                    result == (scorecard["cited"], "verified", saved["quote"]),
                    "quote replay failed: " + label,
                )
                checked_quotes[mode] += 1
            elif mode != "direct" and "source_index" not in saved:
                no_selection[mode] += 1
            if (
                mode == "anchored"
                and scorecard["exact_match"]
                and scorecard["status"] == "anchor_rejected"
            ):
                # Selection was not recorded for rejected answers. This diagnostic
                # uses only the labelled paragraph, never as a substitute citation.
                state = verbatim_match(by_hash[gold]["text"], saved["answer"])
                declined[state].append(qid)
    return {
        "answer_scores": count,
        "reverified_quotes": dict(checked_quotes),
        "unverified_without_saved_selection": dict(no_selection),
        "exact_but_rejected_in_gold_only": declined,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--raw-dir",
        type=Path,
        help="Directory containing the original pinned reports and validation.parquet",
    )
    parser.add_argument(
        "--statistics",
        action="store_true",
        help="Optional paired intervals using SciPy",
    )
    parser.add_argument(
        "--output", type=Path, help="New JSON file. By default, print only."
    )
    args = parser.parse_args()
    report = audit(statistics=args.statistics, raw_dir=args.raw_dir)
    text = json.dumps(report, ensure_ascii=False, indent=2)
    if args.output:
        with args.output.open("x", encoding="utf-8", newline="\n") as file:
            file.write(text + "\n")
    else:
        print(text)


if __name__ == "__main__":
    main()
