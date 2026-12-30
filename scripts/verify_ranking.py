"""Check saved rankings with ir_measures. No application import or model required."""

import argparse
import hashlib
from importlib.metadata import version
import json
from math import isclose
from pathlib import Path

import ir_measures
from ir_measures import R, RR, nDCG

ROOT = Path(__file__).resolve().parents[1]
QUESTIONS = ROOT / "insight_agent" / "benchmark_cases.json"
DEFAULT_REPORTS = [
    ROOT / "docs/v3/retrieval-dev-final.json",
    ROOT / "docs/v3/retrieval-test.json",
]
METRICS = {
    R @ 5: ("recall_at_5", "section_recall_at_5"),
    RR @ 5: ("reciprocal_rank", "mrr"),
    nDCG @ 5: ("ndcg_at_5", "ndcg_at_5"),
}


def identity(section):
    # One judged document is a section, not an overlapping chunk.
    return json.dumps(
        [section["document_id"], section["section"]], separators=(",", ":")
    )


def ranking(results):
    """Preserve the original five positions even if two hits share a section."""
    if len(results) > 5:
        raise ValueError("expected at most five search results")
    hits = {}
    for i, result in enumerate(results, start=1):
        if result["rank"] != i:
            raise ValueError("inconsistent rank order")
        key = identity(result)
        if key in hits:
            # The slot still occupies its rank, with no extra relevance credit.
            key = f"duplicate-{i}"
        hits[key] = float(6 - i)
    return hits


def validated_rows(report):
    raw = QUESTIONS.read_bytes()
    if report["dataset_sha256"] != hashlib.sha256(raw).hexdigest():
        raise ValueError("unexpected question set")
    cases = [c for c in json.loads(raw)["cases"] if c["split"] == report["split"]]
    rows = {row["id"]: row for row in report["rows"]}
    if (
        not cases
        or len(rows) != len(report["rows"])
        or set(rows) != {c["id"] for c in cases}
    ):
        raise ValueError("missing or repeated question")
    methods = set(report["summary"])
    if not {"bm25", "vector", "hybrid"} <= methods or methods - {
        "bm25",
        "vector",
        "hybrid",
        "rerank",
    }:
        raise ValueError("unexpected retrieval methods")
    qrels = {}
    for case in cases:
        row = rows[case["id"]]
        if any(row[k] != v for k, v in case.items()) or set(row["methods"]) != methods:
            raise ValueError(f"{case['id']}: labels, question or methods changed")
        if case["relevant"]:
            qrels[case["id"]] = {identity(section): 1 for section in case["gold"]}
    counts = (report["cases"], report["positive_cases"], report["negative_cases"])
    if counts != (len(cases), len(qrels), len(cases) - len(qrels)):
        raise ValueError("unexpected denominators")
    return qrels, rows


def verify(report):
    qrels, rows = validated_rows(report)
    evidence = {}
    for method, summary in report["summary"].items():

        def row(qid):
            return rows[qid]["methods"][method]

        run = {qid: ranking(row(qid)["results"]) for qid in qrels}
        missing = {(qid, metric) for qid in qrels for metric in METRICS}
        for score in ir_measures.iter_calc(list(METRICS), qrels, run):
            missing.remove((score.query_id, score.measure))
            field = METRICS[score.measure][0]
            if not isclose(
                row(score.query_id)[field], score.value, abs_tol=1e-12, rel_tol=0
            ):
                raise ValueError(f"{method}/{score.query_id}/{field} differs")
        if missing:
            raise ValueError("incomplete external score output")
        totals = ir_measures.calc_aggregate(list(METRICS), qrels, run)
        for metric, (_, field) in METRICS.items():
            if not isclose(summary[field], totals[metric], abs_tol=1e-12, rel_tol=0):
                raise ValueError(f"{method}/{field} differs")
        evidence[method] = {
            **{str(measure): round(totals[measure], 6) for measure in METRICS},
            "incomplete_at_5": [qid for qid in qrels if row(qid)["recall_at_5"] < 1],
        }
    return {
        "split": report["split"],
        "snapshot": report["snapshot"]["id"],
        "ranking_questions": len(qrels),
        "not_ranked": len(rows) - len(qrels),
        "methods": evidence,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("reports", type=Path, nargs="*", default=DEFAULT_REPORTS)
    args = parser.parse_args()
    result = {
        "ir-measures": version("ir-measures"),
        "pytrec-eval-terrier": version("pytrec-eval-terrier"),
        "reports": [],
    }
    for path in args.reports:
        raw = path.read_bytes()
        result["reports"].append(
            {"sha256": hashlib.sha256(raw).hexdigest(), **verify(json.loads(raw))}
        )
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
