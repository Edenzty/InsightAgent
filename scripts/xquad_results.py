"""Verify XQuAD rankings, independently rescore local outputs and report regressions."""

import argparse
from collections import Counter
from pathlib import Path
import json
from statistics import mean

from scripts.xquad_zh import (
    MODES,
    VARIANTS,
    DEFAULT_MODEL,
    assess_output,
    canonical,
    freeze,
    load_source,
    negatives,
    require,
    sha,
    snapshot,
)


def read(path):
    return json.loads(path.read_text("utf-8-sig"))


def check_rank(row, question, pool, kind):
    require(
        row["kind"] == kind
        and all(row[key] == question[key] for key in ("id", "gold", "topic")),
        "shifted question or gold label",
    )
    require(row["snapshot"] == pool["id"], "wrong index snapshot")
    available = {c["chunk_id"] for c in pool["chunks"]}
    require((row["gold"] in available) == (kind == "positive"), "wrong contrast")
    require(set(row["modes"]) == set(MODES), "missing mode")
    metrics = {}
    for mode in MODES:
        result = row["modes"][mode]
        ids = result["top5"]
        require(
            len(ids) <= 5 and len(ids) == len(set(ids)) and set(ids) <= available,
            "bad candidates",
        )
        require(type(result["gate"]) is bool, "bad gate")
        metrics[mode] = dict(
            rank=(ids.index(row["gold"]) + 1 if row["gold"] in ids else 0),
            gate=result["gate"],
        )
    return metrics


def check_answer(row, question, positive, by_id):
    require(
        all(row[key] == question[key] for key in ("id", "gold", "topic")),
        "answer order changed",
    )
    require(
        row["sources"] == positive["modes"]["bm25"]["top5"][:3], "retrieval not paired"
    )
    require(set(row["conditions"]) == set(VARIANTS), "incomplete model outputs")
    for mode, observation in row["conditions"].items():
        if "error" in observation:
            require(
                all(
                    observation.get(k) == v
                    for k, v in {
                        "char_f1": 0.0,
                        "grounded_exact": False,
                        "exact_match": False,
                        "verifiable_quote": False,
                        "citation_status": "failed",
                    }.items()
                ),
                "failed call credited",
            )
            continue
        sources = [] if mode == "direct" else [by_id[i] for i in row["sources"]]
        raw = {
            "answer": observation["answer"],
            "source": observation["source_index"],
            "quote": observation["submitted_quote"],
        }
        again = assess_output(
            raw, sources, mode == "anchored", question["labels"], question["gold"]
        )
        require(
            all(observation[k] == value for k, value in again.items()),
            "answer evidence or score changed",
        )


def paired(rows):
    changes = {}
    for prior, now, label in (
        (False, True, "gained"),
        (True, False, "lost"),
        (True, True, "both"),
        (False, False, "neither"),
    ):
        changes[label] = [
            r["id"]
            for r in rows
            if r["conditions"]["retrieved"]["grounded_exact"] is prior
            and r["conditions"]["anchored"]["grounded_exact"] is now
        ]
    require(sum(map(len, changes.values())) == len(rows), "invalid decision flags")
    return changes


def summarize(directory, dataset, cmrc):
    plan = read(directory / "plan.json")
    require(plan == freeze(dataset, cmrc), "plan, input or product changed")
    chunks, cases, selected, probes = load_source(dataset)
    by_id = {c["chunk_id"]: c for c in chunks}
    positive = snapshot(chunks)
    ranking = read(directory / "ranking.json")
    answers = read(directory / "answers.json")
    fingerprint = sha(directory / "plan.json")
    require(
        answers["header"]["plan"] == ranking["header"]["plan"] == fingerprint,
        "mixed plan",
    )
    require(
        answers["header"]["model"] == DEFAULT_MODEL
        and answers["header"]["model_digest"]
        and ranking["header"]["model"],
        "model identity missing",
    )
    records = ranking["rows"]
    posrows = records[: len(cases)]
    pos = {
        q["id"]: check_rank(r, q, positive, "positive")
        for r, q in zip(posrows, cases, strict=True)
    }
    missing = {
        q["id"]: check_rank(r, q, s, "removed")
        for r, (q, s) in zip(
            records[len(cases) :], negatives(chunks, probes), strict=True
        )
    }
    metrics = {}
    for m in MODES:
        ranks = [r[m]["rank"] for r in pos.values()]
        metrics[m] = {
            "n": len(pos),
            "hits": [sum(0 < rank <= k for rank in ranks) for k in (1, 3, 5)],
            "mrr5": mean(1 / r if r else 0 for r in ranks),
            "gate_passed": sum(r[m]["gate"] for r in pos.values()),
            "missed5": [k for k, r in pos.items() if not r[m]["rank"]],
            "probe_n": len(missing),
            "before_removal": sum(pos[k][m]["gate"] for k in missing),
            "after_removal": sum(r[m]["gate"] for r in missing.values()),
            "removed_accepted": [k for k, r in missing.items() if r[m]["gate"]],
        }
    ranked_by_id = {row["id"]: row for row in posrows}
    for row, q in zip(answers["rows"], selected, strict=True):
        check_answer(row, q, ranked_by_id[q["id"]], by_id)
    answer_stats = {}
    for m in VARIANTS:
        results = [row["conditions"][m] for row in answers["rows"]]
        answer_stats[m] = {
            "n": len(results),
            "errors": sum("error" in r for r in results),
            "char_f1": mean(r["char_f1"] for r in results),
            **{
                k: sum(r[k] for r in results)
                for k in ("exact_match", "verifiable_quote", "grounded_exact")
            },
            "status": dict(Counter(r["citation_status"] for r in results)),
        }
    changes = paired(answers["rows"])
    rows = [
        {
            "id": r["id"],
            "topic": r["topic"],
            "has_gold": r["gold"] in r["sources"],
            "conditions": {
                m: {
                    k: s[k]
                    for k in (
                        "grounded_exact",
                        "char_f1",
                        "exact_match",
                        "citation_status",
                    )
                }
                for m, s in r["conditions"].items()
            },
        }
        for r in answers["rows"]
    ]
    return dict(
        hashes={
            x: sha(directory / f"{x}.json") for x in ("plan", "ranking", "answers")
        },
        embedding=ranking["header"]["model"],
        model=answers["header"]["model_digest"],
        ranking=metrics,
        answers=answer_stats,
        changes=changes,
        rows=rows,
    )


def main():
    p = argparse.ArgumentParser(description=__doc__)
    for name in ("dataset", "cmrc", "output"):
        p.add_argument("--" + name, type=Path, required=True)
    args = p.parse_args()
    result = summarize(args.output, args.dataset, args.cmrc)
    dst = args.output / "summary.json"
    content = canonical(result) + "\n"
    if dst.exists():
        require(
            dst.read_text("utf8") == content, "refusing to replace an earlier summary"
        )
    else:
        with dst.open("x", encoding="utf8") as f:
            f.write(content)
    for m, r in result["ranking"].items():
        print(
            m,
            r["hits"],
            round(r["mrr5"], 5),
            "paired gate",
            r["before_removal"],
            r["after_removal"],
        )
    for m, r in result["answers"].items():
        print(m, r["exact_match"], r["grounded_exact"], round(r["char_f1"], 4))
    print("in top3", sum(r["has_gold"] for r in result["rows"]))
    print("paired", {k: len(v) for k, v in result["changes"].items()})


if __name__ == "__main__":
    main()
