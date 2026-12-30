"""Rank externally labelled CMRC passages with the production retriever."""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
from statistics import mean
from time import perf_counter

from .semantic import LocalEncoder, Retriever
from .store import Store

SOURCE = (
    "https://huggingface.co/datasets/hfl/cmrc2018/blob/"
    "137f2c45a24275fb68f6961c4d357f46288886aa/data/"
    "validation-00000-of-00001.parquet"
)
MODES = ("bm25", "vector", "hybrid")


def digest(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def build_cases(rows: list[dict], maximum: int) -> tuple[list[dict], list[dict]]:
    """Keep every unique candidate passage and one labelled question per passage."""
    chunks: dict[str, dict] = {}
    targets: dict[str, dict] = {}
    for row in rows:
        context, question = row["context"], row["question"]
        if not context.strip():
            continue
        key = digest(context)
        chunks.setdefault(
            key,
            {
                "chunk_id": key,
                "document_id": key,
                "revision": 1,
                "title": "",
                "section": "",
                "text": context,
            },
        )
        answers = row["answers"]
        exact_span = any(
            text and 0 <= start and context[start : start + len(text)] == text
            for text, start in zip(
                answers["text"], answers["answer_start"], strict=True
            )
        )
        if not question.strip() or not exact_span:
            continue
        case = {"id": row["id"], "question": question, "gold": key}
        if key not in targets or digest(case["id"]) < digest(targets[key]["id"]):
            targets[key] = case
    cases = sorted(targets.values(), key=lambda case: digest(case["id"]))[:maximum]
    if not cases:
        raise ValueError("No questions have a validated annotated answer span")
    return [chunks[key] for key in sorted(chunks)], cases


def evaluate(dataset: Path, output: Path, encoder: LocalEncoder, maximum: int) -> dict:
    import pyarrow.parquet as parquet

    rows = parquet.read_table(
        dataset, columns=["id", "context", "question", "answers"]
    ).to_pylist()
    chunks, cases = build_cases(rows, maximum)
    output.mkdir(parents=True, exist_ok=True)
    corpus_hash = digest("\n".join(chunk["chunk_id"] for chunk in chunks))
    snapshot = {"id": "cmrc-" + corpus_hash[:16], "chunks": chunks}
    retriever = Retriever(Store(output / "vectors.sqlite3"), encoder)
    results = []
    start = perf_counter()
    for case in cases:
        modes = {}
        for mode in MODES:
            result = retriever.retrieve(snapshot, case["question"], mode)
            top5 = [entry["chunk_id"] for entry in result["results"]]
            rank = top5.index(case["gold"]) + 1 if case["gold"] in top5 else None
            modes[mode] = {"rank": rank, "top5": top5}
        results.append({"id": case["id"], "gold": case["gold"], "modes": modes})
    summary = {}
    for mode in MODES:
        ranks = [row["modes"][mode]["rank"] for row in results]
        summary[mode] = {
            "hits_at_5": sum(rank is not None for rank in ranks),
            "recall_at_5": mean(rank is not None for rank in ranks),
            "mrr_at_5": mean(1 / rank if rank else 0.0 for rank in ranks),
        }
    report = {
        "dataset": "CMRC 2018 validation",
        "source": SOURCE,
        "source_sha256": hashlib.sha256(dataset.read_bytes()).hexdigest(),
        "corpus_sha256": corpus_hash,
        "model_fingerprint": encoder.fingerprint,
        "candidate_passages": len(chunks),
        "cases": len(cases),
        "selection": "One validated question per passage, ordered by SHA-256 of question ID",
        "scope": "Annotated-passage retrieval on Wikipedia text, no answer generation",
        "summary": summary,
        "rows": results,
        "elapsed_seconds": round(perf_counter() - start, 2),
    }
    pending = output / "report.tmp"
    pending.write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    pending.replace(output / "report.json")
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dataset", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--model-directory", default="data/models/bge-small-zh-v1.5")
    parser.add_argument("--questions", type=int, default=200)
    args = parser.parse_args()
    if args.questions < 1:
        parser.error("--questions must be positive")
    report = evaluate(
        args.dataset, args.output, LocalEncoder(args.model_directory), args.questions
    )
    summary = {key: report[key] for key in ("cases", "candidate_passages", "summary")}
    print(json.dumps(summary, ensure_ascii=False))


if __name__ == "__main__":
    main()
