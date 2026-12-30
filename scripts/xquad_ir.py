"""Recalculate external XQuAD ranking metrics using the repository's IR dependencies."""

import argparse
import json
from pathlib import Path
from math import isclose


def verify(report):
    import ir_measures as ir

    cases = [r for r in report["rows"] if r["kind"] == "positive"]
    qrels = {r["id"]: {r["gold"]: 1} for r in cases}
    if len(qrels) != 1190 or len(qrels) != len(cases):
        raise ValueError("expected all 1190 distinct queries")
    totals = {}
    for mode in ("bm25", "vector", "hybrid"):
        run = {}
        expected = {}
        for row in cases:
            qid = row["id"]
            top = row["modes"][mode]["top5"]
            if len(top) > 5 or len(top) != len(set(top)):
                raise ValueError("invalid retrieved list")
            run[qid] = {doc: 5 - i for i, doc in enumerate(top)}
            for k in (1, 3, 5):
                expected[qid, ir.R @ k] = float(row["gold"] in top[:k])
            expected[qid, ir.RR @ 5] = (
                1 / (top.index(row["gold"]) + 1) if row["gold"] in top else 0.0
            )
        metrics = [ir.R @ 1, ir.R @ 3, ir.R @ 5, ir.RR @ 5]
        for value in ir.iter_calc(metrics, qrels, run):
            if not isclose(
                value.value, expected.pop((value.query_id, value.measure)), abs_tol=1e-9
            ):
                raise ValueError(f"metric disagreement: {mode} {value.query_id}")
        if expected:
            raise ValueError("incomplete IR scores")
        totals[mode] = {
            str(k): v for k, v in ir.calc_aggregate(metrics, qrels, run).items()
        }
    return totals


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("ranking", type=Path)
    args = p.parse_args()
    print(json.dumps(verify(json.loads(args.ranking.read_text("utf8"))), indent=2))
