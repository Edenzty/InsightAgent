"""Measure extractive answer quality with fixed InsightAgent retrieval results."""

from __future__ import annotations

import argparse
import hashlib
import json
import unicodedata
from collections import Counter
from pathlib import Path
from statistics import mean
from time import perf_counter

import httpx

from .agent import check_answer
from .public_benchmark import build_cases

OLLAMA = "http://127.0.0.1:11434"
DEFAULT_MODEL = "qwen3.5:4b"


def normalize(text: str) -> str:
    return "".join(
        char
        for char in unicodedata.normalize("NFKC", text).casefold()
        if not char.isspace() and not unicodedata.category(char).startswith("P")
    )


def score(answer: str, labels: list[str]) -> dict:
    answer = normalize(answer)
    references = [normalize(label) for label in labels]
    answer_chars = Counter(answer)
    overlap = [
        2 * sum((answer_chars & Counter(reference)).values()) / (len(answer) + len(reference))
        for reference in references
        if answer and reference
    ]
    return {
        "exact_match": bool(answer) and answer in references,
        "char_f1": max(overlap, default=0.0),
    }


def answer_schema(size: int, anchored: bool) -> dict:
    fields = {"answer": {"type": "string"}}
    if size:
        fields["source"] = {"type": "integer", "enum": list(range(size + 1))}
        if not anchored:
            fields["quote"] = {"type": "string"}
    return {
        "type": "object",
        "properties": fields,
        "required": list(fields),
        "additionalProperties": False,
    }


def query_model(client, model, question, chunks, anchored=False):
    # Source numbering refers only to the compact retrieved evidence supplied in this call.
    content = {"question": question}
    if chunks:
        instruction = "这是一道中文阅读题。只根据提供的段落，用最短的原文词句回答。"
        if anchored:
            instruction += (
                "answer 必须是来源段落中唯一出现的连续原文。source 填段落编号。"
                "证据不足时 answer 留空，source 填 0。"
            )
        else:
            instruction += (
                "source 填段落编号，quote 复制包含答案的 5 至 150 个字符的连续原文。"
                "证据不足时 answer 与 quote 留空，source 填 0。"
            )
        content["passages"] = {
            str(index): record["text"] for index, record in enumerate(chunks, start=1)
        }
    else:
        instruction = "这是一道中文问答题。用最短的词句回答，只填答案。信息不足时留空。"
    response = client.post(
        "/api/chat",
        json={
            "model": model,
            "stream": False,
            "think": False,
            "keep_alive": "3m",
            "options": {"temperature": 0, "num_ctx": 4096, "num_predict": 320},
            "format": answer_schema(len(chunks), anchored),
            "messages": [
                {"role": "system", "content": instruction},
                {"role": "user", "content": json.dumps(content, ensure_ascii=False)},
            ],
        },
    )
    response.raise_for_status()
    body = json.loads(response.json()["message"]["content"])
    if not isinstance(body, dict) or not isinstance(body.get("answer"), str):
        raise ValueError("invalid_answer_shape")
    return body


def verify_citation(
    body: dict, chunks: list[dict], anchored: bool
) -> tuple[str | None, str, str | None]:
    index, answer, quote = body.get("source"), body.get("answer"), body.get("quote")
    normalized_answer = normalize(answer)
    if not normalized_answer:
        return None, "empty_answer", None
    if type(index) is not int or not 1 <= index <= len(chunks):
        return None, "invalid_source_index", None
    record = chunks[index - 1]
    identity = record["chunk_id"]
    if anchored:
        quote = ""
    else:
        if not isinstance(quote, str) or not 5 <= len(quote) <= 150:
            return None, "invalid_quote_length", None
        if quote not in record["text"]:
            return None, "quote_not_in_selected_passage", None
        if normalized_answer not in normalize(quote):
            return None, "answer_not_in_quote", None
    try:
        checked = check_answer(
            {
                "decision": "answer",
                "summary": "依据标注问答证据作答。",
                "claims": [{"text": answer, "chunk_id": identity, "quote": quote}],
                "questions": [],
            },
            {identity: record},
        )
    except ValueError:
        reason = "anchor_rejected" if anchored else "production_validation_failed"
        return None, reason, None
    return identity, "verified", checked["claims"][0]["quote"]


def evaluate(dataset: Path, retrieval: Path, output: Path, model: str, count: int, anchored: bool):
    import pyarrow.parquet as parquet

    rankings = json.loads(retrieval.read_text(encoding="utf-8"))
    source_hash = hashlib.sha256(dataset.read_bytes()).hexdigest()
    if rankings["source_sha256"] != source_hash:
        raise ValueError("retrieval report did not use this dataset")
    raw = parquet.read_table(dataset, columns=["id", "context", "question", "answers"]).to_pylist()
    passages, cases = build_cases(raw, rankings["cases"])
    if count < 1 or count > len(cases):
        raise ValueError("question count outside retrieval cases")
    if [case["id"] for case in cases] != [row["id"] for row in rankings["rows"]]:
        raise ValueError("retrieval questions differ from the frozen sampling order")
    passage_by_id = {entry["chunk_id"]: entry for entry in passages}
    raw_by_id = {entry["id"]: entry for entry in raw}
    modes = ("anchored",) if anchored else ("direct", "retrieved")
    rows = []
    output.parent.mkdir(parents=True, exist_ok=True)
    with httpx.Client(base_url=OLLAMA, timeout=60, trust_env=False, follow_redirects=False) as client:
        response = client.get("/api/tags")
        response.raise_for_status()
        installed = next(
            (tag for tag in response.json()["models"] if tag["model"] == model), None
        )
        if not installed or installed["size"] <= 0 or "cloud" in model.casefold():
            raise ValueError("model must be installed on the local Ollama instance")
        report = {
            "dataset_sha256": source_hash,
            "retrieval_sha256": hashlib.sha256(retrieval.read_bytes()).hexdigest(),
            "model": model,
            "model_digest": installed["digest"],
            "scope": "CMRC validation extractive QA with local Ollama and production BM25 top 3",
            "modes": modes,
            "planned_cases": count,
            "rows": rows,
        }
        for index, ranked in enumerate(rankings["rows"][:count]):
            item = raw_by_id[ranked["id"]]
            selected_ids = ranked["modes"]["bm25"]["top5"][:3]
            row = {
                "id": item["id"],
                "gold_passage": ranked["gold"],
                "retrieved_passages": selected_ids,
                "conditions": {},
            }
            selected = [passage_by_id[key] for key in selected_ids]
            for condition in (modes if index % 2 == 0 else modes[::-1]):
                sources = [] if condition == "direct" else selected
                start = perf_counter()
                try:
                    answer = query_model(client, model, item["question"], sources, anchored)
                    validated_id, citation_status, quote = (
                        verify_citation(answer, sources, anchored)
                        if sources else (None, "no_evidence", None)
                    )
                    result = score(answer["answer"], item["answers"]["text"])
                    result |= {
                        "answer": answer["answer"],
                        "cited_passage": validated_id,
                        "citation_status": citation_status,
                        "quote": quote,
                        "verifiable_quote": bool(validated_id),
                        "grounded_exact": result["exact_match"] and validated_id == ranked["gold"],
                    }
                except (httpx.HTTPError, ValueError, KeyError) as exc:
                    result = {
                        "error": type(exc).__name__,
                        "citation_status": "request_or_parse_error",
                        "exact_match": False,
                        "char_f1": 0.0,
                        "verifiable_quote": False,
                        "grounded_exact": False,
                    }
                row["conditions"][condition] = result | {
                    "elapsed_ms": round((perf_counter() - start) * 1000)
                }
            rows.append(row)
            report["summary"] = {
                "gold_in_bm25_top3": sum(
                    entry["gold_passage"] in entry["retrieved_passages"] for entry in rows
                )
            }
            for condition in modes:
                values = [entry["conditions"][condition] for entry in rows]
                report["summary"][condition] = {
                    "completed": len(values),
                    "exact_matches": sum(entry["exact_match"] for entry in values),
                    "mean_char_f1": mean(entry["char_f1"] for entry in values),
                    "verifiable_quotes": sum(entry["verifiable_quote"] for entry in values),
                    "grounded_exact_answers": sum(entry["grounded_exact"] for entry in values),
                    "request_or_parse_errors": sum("error" in entry for entry in values),
                    "citation_statuses": dict(Counter(entry["citation_status"] for entry in values)),
                }
            pending = output.with_suffix(".tmp")
            pending.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
            pending.replace(output)
            print(f"{index + 1}/{count} {item['id']}", flush=True)
    return report


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--dataset", type=Path, required=True)
    p.add_argument("--retrieval", type=Path, required=True)
    p.add_argument("--output", type=Path, required=True)
    p.add_argument("--model", default=DEFAULT_MODEL)
    p.add_argument("--questions", type=int, default=30)
    p.add_argument("--anchor-citations", action="store_true")
    args = p.parse_args()
    report = evaluate(
        args.dataset, args.retrieval, args.output, args.model, args.questions, args.anchor_citations
    )
    print(json.dumps(report["summary"], ensure_ascii=False))


if __name__ == "__main__":
    main()
