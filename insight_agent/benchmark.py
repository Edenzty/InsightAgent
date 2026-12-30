"""Section-level, frozen retrieval comparisons; no answer-model requests."""

from __future__ import annotations
import hashlib
import json
import math
from pathlib import Path
from statistics import mean
from time import perf_counter
from . import __version__
from .semantic import Retriever
from .store import Store


def rerank(retriever, snapshot, question):
    """Rerank only BM25's ten candidates. Retain the first-stage evidence gate."""
    started = perf_counter()
    first = retriever.retrieve(snapshot, question, "bm25", limit=10)
    candidates = first["results"]
    ranked, new = (
        retriever.dense(candidates, first["effective_query"]) if candidates else ([], 0)
    )
    return first | {
        "mode": "rerank",
        "embedding_model": retriever.encoder.manifest["model"],
        "new_vectors": new,
        "candidate_ids": [c["chunk_id"] for c in candidates],
        "results": [
            c | {"rank": i, "vector_score": c["score"], "candidate_vector_rank": i}
            for i, c in enumerate(ranked[:5], 1)
        ],
        "elapsed_ms": round((perf_counter() - started) * 1000, 2),
    }


def benchmark(output, encoder, split="test", *, compare_rerank=False):
    modes = ["bm25", "vector", "hybrid"]
    if compare_rerank:
        modes.append("rerank")
    output = Path(output)
    output.mkdir(parents=True, exist_ok=True)
    dataset_file = Path(__file__).with_name("benchmark_cases.json")
    dataset_bytes = dataset_file.read_bytes()
    dataset = json.loads(dataset_bytes)
    rows = [r for r in dataset["cases"] if r["split"] == split]
    if split not in {"dev", "test"} or not rows:
        raise ValueError("invalid_split")
    store = Store(output / "benchmark.sqlite3")
    retriever = Retriever(store, encoder)
    snapshot = store.snapshot()
    sections = {(c["document_id"], c["section"]) for c in snapshot["chunks"]}
    if any(
        (g["document_id"], g["section"]) not in sections
        for row in rows
        for g in row["gold"]
    ):
        raise ValueError("gold_evidence_missing_from_corpus")
    started = perf_counter()
    evaluated = []
    for row in rows:
        methods = {}
        gold = {(g["document_id"], g["section"]) for g in row["gold"]}
        for mode in modes:
            result = (
                rerank(retriever, snapshot, row["question"])
                if mode == "rerank"
                else retriever.retrieve(snapshot, row["question"], mode)
            )
            # Collapse multiple overlapping chunks from the same gold section for recall/DCG.
            found, relevance, seen = set(), [], set()
            first = None
            for rank, c in enumerate(result["results"], 1):
                identity = (c["document_id"], c["section"])
                relevant = identity in gold and identity not in seen
                relevance.append(int(relevant))
                if relevant:
                    found.add(identity)
                    first = first or rank
                seen.add(identity)
            ideal = sum(1 / math.log2(i + 2) for i in range(min(5, len(gold))))
            dcg = sum(v / math.log2(i + 2) for i, v in enumerate(relevance))
            methods[mode] = {
                "recall_at_5": len(gold & found) / len(gold) if gold else None,
                "reciprocal_rank": 1 / first if first else (0.0 if gold else None),
                "ndcg_at_5": dcg / ideal if ideal else None,
                "all_gold_sections_found": bool(gold) and gold <= found,
                "gate_matches_relevance": result["evidence_gate"] == row["relevant"],
                **result,
            }
        evaluated.append(row | {"methods": methods})
    positives = [r for r in evaluated if r["relevant"]]
    negatives = [r for r in evaluated if not r["relevant"]]
    summary = {}
    for mode in modes:
        summary[mode] = {
            "section_recall_at_5": mean(
                r["methods"][mode]["recall_at_5"] for r in positives
            ),
            "mrr": mean(r["methods"][mode]["reciprocal_rank"] for r in positives),
            "ndcg_at_5": mean(r["methods"][mode]["ndcg_at_5"] for r in positives),
            "all_evidence_hit_rate": mean(
                r["methods"][mode]["all_gold_sections_found"] for r in positives
            ),
            "negative_false_accepts": sum(
                r["methods"][mode]["evidence_gate"] for r in negatives
            ),
            "positive_false_rejects": sum(
                not r["methods"][mode]["evidence_gate"] for r in positives
            ),
            "mean_warm_search_ms": mean(
                r["methods"][mode]["elapsed_ms"] for r in evaluated[1:]
            ),
        }
    report = {
        "version": __version__,
        "dataset": dataset["name"],
        "split": split,
        "cases": len(rows),
        "positive_cases": len(positives),
        "negative_cases": len(negatives),
        "dataset_sha256": hashlib.sha256(dataset_bytes).hexdigest(),
        "corpus_sha256": hashlib.sha256(
            json.dumps(snapshot, sort_keys=True, ensure_ascii=False).encode()
        ).hexdigest(),
        "snapshot": {k: v for k, v in snapshot.items() if k != "chunks"},
        "chunk_count": len(snapshot["chunks"]),
        "embedding": encoder.manifest,
        "configuration": {
            "k": 5,
            "rrf_constant": 60,
            "sparse_fusion_min_score": 4,
            "gate": evaluated[0]["methods"]["hybrid"]["gate_policy"],
        },
        "summary": summary,
        "limitations": [
            "自编题集，并非独立盲测或真实用户分布",
            "只评测检索与相关性门控，不代表大模型回答准确率",
            "相关性门控只按20条开发题校准，假阳性与漏召回全部保留；不代表语义支持判断",
            "各模式串行执行，首题含冷启动；温搜索耗时不是生产性能基准",
        ],
        "paid_model_requests": 0,
        "elapsed_ms": round((perf_counter() - started) * 1000, 2),
        "rows": evaluated,
    }
    if compare_rerank:
        report["configuration"]["rerank"] = {
            "candidate_limit": 10,
            "ranker": "BGE cosine",
            "gate": "bm25",
        }
        report["limitations"].append(
            "重排只看 BM25 前十候选，不能找回候选外的章节。与向量方法共享缓存，耗时不作加速结论。"
        )
        comparison = {}
        for key in ("recall_at_5", "reciprocal_rank", "ndcg_at_5"):
            changes = {"improved": [], "regressed": [], "unchanged": 0}
            for row in positives:
                before = row["methods"]["bm25"][key]
                after = row["methods"]["rerank"][key]
                if before == after:
                    changes["unchanged"] += 1
                else:
                    changes["improved" if after > before else "regressed"].append(
                        row["id"]
                    )
            comparison[key] = changes
        report["rerank_vs_bm25"] = comparison
    # Write once to an atomic destination so the UI never reads a partially written report.
    temp = output / "report.tmp"
    temp.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    temp.replace(output / "report.json")
    return report
