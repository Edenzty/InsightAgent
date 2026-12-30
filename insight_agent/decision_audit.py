"""Offline end-to-end routing audit. Human-readable expected labels never enter the agent."""

import argparse
from collections import Counter
from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from . import __version__
from .agent import Investigator
from .store import Store

CASES = Path(__file__).with_name("decision_cases.json")
DECISIONS = ("answer", "needs_info", "out_of_scope")


def score(expected, gold, run):
    result = run.get("result") or {}
    decision = result.get("decision") if run["status"] == "SUCCEEDED" else "failed"
    read = {chunk["chunk_id"]: chunk for chunk in result.get("evidence", [])}
    cited = set()
    errors = []
    if decision != expected:
        errors.append("decision")
    if decision == "answer":
        for claim in result.get("claims", []):
            chunk = read.get(claim["chunk_id"])
            if (
                not chunk
                or not claim["quote"].strip()
                or claim["quote"] not in chunk["text"]
            ):
                errors.append("invalid_citation")
                continue
            cited.add(chunk["document_id"] + "/" + chunk["section"])
        if not cited or not set(gold) <= cited:
            errors.append("missing_cited_section")
    elif decision == "needs_info" and not any(
        q.strip() for q in result.get("questions", [])
    ):
        errors.append("missing_question")
    return {
        "actual": decision,
        "cited": sorted(cited),
        "errors": errors,
        "passed": not errors,
    }


def summarize(rows):
    by_decision = {}
    for expected in DECISIONS:
        group = [row for row in rows if row["expected"] == expected]
        by_decision[expected] = {
            "cases": len(group),
            "passed": sum(r["passed"] for r in group),
            "actual": dict(Counter(r["actual"] for r in group)),
        }
    return {
        "cases": len(rows),
        "passed": sum(r["passed"] for r in rows),
        "failed_ids": [r["id"] for r in rows if not r["passed"]],
        "by_decision": by_decision,
    }


def evaluate(split="dev"):
    dataset = {"dev": CASES, "holdout": CASES.with_name("decision_holdout.json")}[split]
    cases = dataset.read_bytes()
    rows = []
    with TemporaryDirectory() as tmp:
        store = Store(Path(tmp) / "audit.db")
        agent = Investigator(store)
        for case_id, question, expected, gold in json.loads(cases):
            task = store.create_run(
                store.new_session()["id"], question, "offline", "decision-" + case_id
            )
            run = agent.execute(task["id"])
            rows.append(
                {
                    "id": case_id,
                    "question": question,
                    "expected": expected,
                    "gold": gold,
                    "error": run["error"],
                    **score(expected, gold, run),
                }
            )
        return {
            "version": __version__,
            "split": split,
            "scope": "authored; offline scripted BM25; routing and citation coverage only",
            "dataset_sha256": sha256(cases).hexdigest(),
            "snapshot_id": store.snapshot()["id"],
            "paid_requests": store.budget()["used"],
            "summary": summarize(rows),
            "rows": rows,
        }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--split", choices=["dev", "holdout"], default="dev")
    args = parser.parse_args()
    target = args.output
    if target.exists():
        parser.error("Use a new report filename")
    report = evaluate(args.split)
    target.parent.mkdir(parents=True, exist_ok=True)
    with target.open("x", encoding="utf-8") as handle:
        json.dump(report, handle, ensure_ascii=False, indent=2)
    print(json.dumps(report["summary"], ensure_ascii=False))
    if any(r["actual"] == "failed" for r in report["rows"]) or report["paid_requests"]:
        raise SystemExit("Incomplete offline audit")


if __name__ == "__main__":
    main()
