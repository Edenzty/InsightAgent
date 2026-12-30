"""Measure extractive answer quality with fixed InsightAgent retrieval results."""

from __future__ import annotations

import argparse
import hashlib
import json
import unicodedata
from collections import Counter
from pathlib import Path
from statistics import mean
from tempfile import TemporaryDirectory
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
        2
        * sum((answer_chars & Counter(reference)).values())
        / (len(answer) + len(reference))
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
    envelope = response.json()
    message = envelope.get("message") if isinstance(envelope, dict) else None
    if not isinstance(message, dict) or not isinstance(message.get("content"), str):
        raise ValueError("invalid_model_response")
    body = json.loads(message["content"])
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


def verbatim_match(source: str, answer: str) -> str:
    """Inspect the original characters, including overlapping repeats."""
    if not answer.strip():
        return "empty"
    start = source.find(answer)
    if start < 0:
        return "absent"
    return "multiple" if source.find(answer, start + 1) >= 0 else "unique"


def assess_output(body, sources, anchored, labels, gold):
    """Retain the submitted source separately from the accepted citation."""
    index = body.get("source") if sources else None
    if type(index) is not int:
        index = None
    selected = sources[index - 1] if index and 1 <= index <= len(sources) else None
    proposed = body.get("quote") if sources and not anchored else None
    identity, status, quote = (
        verify_citation(body, sources, anchored)
        if sources
        else (None, "no_evidence", None)
    )
    result = score(body["answer"], labels)
    return result | {
        "answer": body["answer"],
        "source_index": index,
        "selected_passage": selected["chunk_id"] if selected else None,
        "submitted_quote": proposed if isinstance(proposed, str) else None,
        "verbatim_match": verbatim_match(selected["text"], body["answer"])
        if selected
        else None,
        "cited_passage": identity,
        "citation_status": status,
        "quote": quote,
        "verifiable_quote": bool(identity),
        "grounded_exact": result["exact_match"] and identity == gold,
    }


def _summary(rows, modes):
    summary = {
        "gold_in_bm25_top3": sum(
            row["gold_passage"] in row["retrieved_passages"] for row in rows
        )
    }
    for mode in modes:
        values = [row["conditions"][mode] for row in rows if mode in row["conditions"]]
        summary[mode] = {
            "completed": len(values),
            "exact_matches": sum(r["exact_match"] for r in values),
            "mean_char_f1": mean(r["char_f1"] for r in values) if values else None,
            "verifiable_quotes": sum(r["verifiable_quote"] for r in values),
            "grounded_exact_answers": sum(r["grounded_exact"] for r in values),
            "request_or_parse_errors": sum("error" in r for r in values),
            "prior_errors": sum(len(r.get("prior_errors", [])) for r in values),
            "citation_statuses": dict(Counter(r["citation_status"] for r in values)),
        }
    return summary


def _digest(report):
    data = json.dumps(
        report,
        ensure_ascii=False,
        sort_keys=True,
        allow_nan=False,
        separators=(",", ":"),
    )
    return hashlib.sha256(data.encode()).hexdigest()


def _save(output, header, rows):
    report = header | {"rows": rows, "summary": _summary(rows, header["modes"])}
    report["checkpoint_sha256"] = _digest(report)
    # Replace only a complete checkpoint, within the same filesystem.
    with TemporaryDirectory(dir=output.parent, prefix=".answer-") as folder:
        pending = Path(folder) / "report.json"
        pending.write_text(
            json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        pending.replace(output)
    return report


def _resume(output, header, plan):
    report = json.loads(output.read_bytes())
    if (
        not isinstance(report, dict)
        or report.get("schema_version") != header["schema_version"]
    ):
        raise ValueError("legacy or unsupported checkpoint; use a fresh output")
    fingerprint = report.pop("checkpoint_sha256", None)
    if _digest(report) != fingerprint:
        raise ValueError("answer checkpoint contents changed")
    report["checkpoint_sha256"] = fingerprint
    for field, value in header.items():
        if report.get(field) != value:
            raise ValueError("different benchmark setting: " + field)
    rows = report["rows"]
    if not isinstance(rows, list) or len(rows) > len(plan):
        raise ValueError("unexpected checkpoint size")
    for index, row in enumerate(rows):
        if any(row.get(k) != v for k, v in plan[index].items()):
            raise ValueError("different question order or retrieval results")
        found = set(row["conditions"])
        allowed = set(header["modes"])
        if not found <= allowed or (index < len(rows) - 1 and found != allowed):
            raise ValueError("unexpected checkpoint conditions")
    return report


def evaluate(
    dataset: Path,
    retrieval: Path,
    output: Path,
    model: str,
    count: int,
    anchored: bool,
    *,
    resume=False,
    retry_errors=False,
    timeout_seconds: int = 60,
):
    from filelock import FileLock, Timeout

    if type(timeout_seconds) is not int or timeout_seconds < 1:
        raise ValueError("request timeout must be a positive number of seconds")
    if retry_errors and not resume:
        raise ValueError("--retry-errors requires --resume")
    output.parent.mkdir(parents=True, exist_ok=True)
    lock = FileLock(str(output) + ".lock", timeout=0)
    try:
        lock.acquire()
    except Timeout as exc:
        raise RuntimeError("answer report already in use") from exc
    try:
        if output.is_symlink() or output.resolve() in {
            dataset.resolve(),
            retrieval.resolve(),
        }:
            raise ValueError(
                "output must be distinct from inputs and cannot be a symlink"
            )
        if output.exists() and not resume:
            raise FileExistsError(
                "output already exists; use --resume or choose a new report"
            )
        if not output.is_file() and resume:
            raise FileNotFoundError(output)
        return _run(
            dataset,
            retrieval,
            output,
            model,
            count,
            anchored,
            resume,
            retry_errors,
            timeout_seconds,
        )
    finally:
        lock.release()


def _run(
    dataset,
    retrieval,
    output,
    model,
    count,
    anchored,
    resume,
    retry_errors,
    timeout_seconds,
):
    import pyarrow.parquet as parquet

    ranking_bytes = retrieval.read_bytes()
    rankings = json.loads(ranking_bytes)
    source_hash = hashlib.sha256(dataset.read_bytes()).hexdigest()
    if rankings["source_sha256"] != source_hash:
        raise ValueError("retrieval report did not use this dataset")
    raw = parquet.read_table(
        dataset, columns=["id", "context", "question", "answers"]
    ).to_pylist()
    passages, cases = build_cases(raw, rankings["cases"])
    if count < 1 or count > len(cases):
        raise ValueError("question count outside retrieval cases")
    if [case["id"] for case in cases] != [row["id"] for row in rankings["rows"]]:
        raise ValueError("retrieval questions differ from the frozen sampling order")
    passage_by_id = {entry["chunk_id"]: entry for entry in passages}
    raw_by_id = {entry["id"]: entry for entry in raw}
    if len(raw_by_id) != len(raw):
        raise ValueError("duplicate question identifiers")
    modes = ["anchored"] if anchored else ["direct", "retrieved"]
    plan = []
    for case, ranked in zip(cases[:count], rankings["rows"][:count], strict=True):
        if case["gold"] != ranked["gold"]:
            raise ValueError("retrieval gold passage differs from dataset")
        ids = ranked["modes"]["bm25"]["top5"][:3]
        if (
            not ids
            or len(set(ids)) != len(ids)
            or any(k not in passage_by_id for k in ids)
        ):
            raise ValueError("invalid retrieval candidates")
        plan.append(
            {"id": case["id"], "gold_passage": case["gold"], "retrieved_passages": ids}
        )
    with httpx.Client(
        base_url=OLLAMA,
        timeout=timeout_seconds,
        trust_env=False,
        follow_redirects=False,
    ) as client:
        response = client.get("/api/tags")
        response.raise_for_status()
        installed = next(
            (tag for tag in response.json()["models"] if tag["model"] == model), None
        )
        if (
            not installed
            or installed["size"] <= 0
            or "cloud" in model.casefold()
            or installed.get("remote_model")
            or installed.get("remote_host")
            or not installed.get("digest")
        ):
            raise ValueError("model must be installed on the local Ollama instance")
        header = {
            "schema_version": 2,
            "protocol": "cmrc-bm25-top3-verbatim-v1",
            "dataset_sha256": source_hash,
            "retrieval_sha256": hashlib.sha256(ranking_bytes).hexdigest(),
            "model": model,
            "model_digest": installed["digest"],
            "scope": "CMRC validation extractive QA with local Ollama and production BM25 top 3",
            "modes": modes,
            "planned_cases": count,
        }
        report = _resume(output, header, plan) if resume else _save(output, header, [])
        rows = report["rows"]
        for index, planned in enumerate(plan):
            if index == len(rows):
                rows.append(planned | {"conditions": {}})
            row = rows[index]
            item = raw_by_id[row["id"]]
            selected = [passage_by_id[key] for key in row["retrieved_passages"]]
            for condition in modes if index % 2 == 0 else modes[::-1]:
                previous = row["conditions"].get(condition)
                if previous is not None and not (retry_errors and "error" in previous):
                    continue
                sources = [] if condition == "direct" else selected
                start = perf_counter()
                try:
                    answer = query_model(
                        client, model, item["question"], sources, anchored
                    )
                    result = assess_output(
                        answer,
                        sources,
                        anchored,
                        item["answers"]["text"],
                        planned["gold_passage"],
                    )
                except (httpx.HTTPError, ValueError, KeyError) as exc:
                    result = {
                        "error": type(exc).__name__,
                        "citation_status": "request_or_parse_error",
                        "exact_match": False,
                        "char_f1": 0.0,
                        "verifiable_quote": False,
                        "grounded_exact": False,
                    }
                if previous is not None:
                    result["prior_errors"] = [
                        *previous.get("prior_errors", []),
                        {
                            "error": previous["error"],
                            "elapsed_ms": previous["elapsed_ms"],
                            "timeout_seconds": previous.get("timeout_seconds", 60),
                        },
                    ]
                result["timeout_seconds"] = timeout_seconds
                result["elapsed_ms"] = round((perf_counter() - start) * 1000)
                row["conditions"][condition] = result
                report = _save(output, header, rows)
                print(f"{index + 1}/{count} {item['id']} {condition}", flush=True)
    return report


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--dataset", type=Path, required=True)
    p.add_argument("--retrieval", type=Path, required=True)
    p.add_argument("--output", type=Path, required=True)
    p.add_argument("--model", default=DEFAULT_MODEL)
    p.add_argument("--questions", type=int, default=30)
    p.add_argument("--anchor-citations", action="store_true")
    p.add_argument(
        "--timeout-seconds",
        type=int,
        default=60,
        help="Local service operation timeout (default: 60 seconds)",
    )
    p.add_argument(
        "--resume", action="store_true", help="Continue a matching v2 checkpoint"
    )
    p.add_argument(
        "--retry-errors",
        action="store_true",
        help="With --resume, retry failed requests only in addition to unfinished work",
    )
    args = p.parse_args()
    report = evaluate(
        args.dataset,
        args.retrieval,
        args.output,
        args.model,
        args.questions,
        args.anchor_citations,
        resume=args.resume,
        retry_errors=args.retry_errors,
        timeout_seconds=args.timeout_seconds,
    )
    print(json.dumps(report["summary"], ensure_ascii=False))


if __name__ == "__main__":
    main()
