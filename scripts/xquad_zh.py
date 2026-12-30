"""Independent, local XQuAD-zh evaluation. See docs/XQUAD_PROTOCOL.md."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
from time import perf_counter

from insight_agent.answer_benchmark import (
    DEFAULT_MODEL,
    assess_output,
    normalize,
    query_model,
)
from insight_agent.public_benchmark import MODES, digest
from insight_agent.semantic import LocalEncoder, Retriever
from insight_agent.store import Store

SOURCE_SHA = "691d0b3359bc6b8faa8de931dfdfe21d50a65861ae348e32a0d1a0190b0c8835"
CMRC_SHA = "c3d3116e5845b8d3c44a863c1e2f973817c9f10a52e503b079ac49d4366f78b2"
ROOT = Path(__file__).resolve().parents[1]
ENGINE = ROOT / "insight_agent"
VARIANTS = ("direct", "retrieved", "anchored")


def require(condition, message):
    if not condition:
        raise ValueError(message)


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def canonical(obj):
    return json.dumps(obj, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


def snapshot(chunks):
    ids = "\n".join(c["chunk_id"] for c in chunks)
    return {"id": "xquad-" + digest(ids)[:20], "chunks": chunks}


def load_source(path):
    require(sha(path) == SOURCE_SHA, "unexpected XQuAD bytes")
    groups = json.loads(path.read_text("utf-8"))["data"]
    chunks, cases, sampled, probes = {}, [], [], []
    for topic, group in enumerate(groups):
        group_keys = []
        for passage in group["paragraphs"]:
            text = passage["context"]
            key = digest(text)
            require(text.strip() and key not in chunks, "empty or duplicate passage")
            group_keys.append(key)
            chunks[key] = dict(
                chunk_id=key,
                document_id=key,
                revision=1,
                title="",
                section="",
                text=text,
            )
            items = []
            for q in passage["qas"]:
                labels = []
                for a in q["answers"]:
                    start, label = a["answer_start"], a["text"]
                    require(
                        start >= 0 and text[start : start + len(label)] == label,
                        "wrong answer offset",
                    )
                    labels.append(label)
                require(labels and q["question"].strip(), "missing QA")
                items.append(
                    dict(
                        id=q["id"],
                        gold=key,
                        question=q["question"],
                        labels=labels,
                        topic=topic,
                    )
                )
            items.sort(key=lambda item: digest(item["id"]))
            cases.extend(items)
            probes.append(items[0])
        first = set(sorted(group_keys)[:2])
        sampled.extend(
            sorted((q for q in probes if q["gold"] in first), key=lambda q: q["gold"])
        )
    require(
        len(groups) == 48 and len(chunks) == 240 and len(cases) == 1190, "wrong size"
    )
    require(
        len({q["id"] for q in cases}) == 1190 and len(sampled) == 96,
        "unexpected sampling",
    )
    return [chunks[k] for k in sorted(chunks)], cases, sampled, probes


def negatives(chunks, probes):
    topics = {q["gold"]: q["topic"] for q in probes}
    normalized = {c["chunk_id"]: normalize(c["text"]) for c in chunks}
    for q in probes:
        pool = [c for c in chunks if topics[c["chunk_id"]] != q["topic"]]
        if all(
            normalize(a)
            and all(normalize(a) not in normalized[c["chunk_id"]] for c in pool)
            for a in q["labels"]
        ):
            yield q, snapshot(pool)


def freeze(dataset, cmrc):
    import pyarrow.parquet as parquet
    from scripts.context_audit import CASES

    require(sha(cmrc) == CMRC_SHA, "wrong CMRC version")
    chunks, cases, selected, probes = load_source(dataset)
    old = parquet.read_table(cmrc, columns=["question", "context"]).to_pylist()
    questions = {normalize(row["question"]) for row in old}
    paragraphs = {normalize(row["context"]) for row in old}
    for path in ("decision_cases.json", "decision_holdout.json"):
        questions.update(
            normalize(row[1]) for row in json.loads((ENGINE / path).read_text("utf8"))
        )
    questions.update(normalize(row[2]) for row in CASES)
    for row in json.loads((ENGINE / "benchmark_cases.json").read_text("utf8"))["cases"]:
        questions.add(normalize(row.get("query") or row["question"]))
    require(
        not questions.intersection(normalize(q["question"]) for q in cases),
        "question overlap",
    )
    require(
        not paragraphs.intersection(normalize(c["text"]) for c in chunks),
        "context overlap",
    )
    return dict(
        source_sha256=SOURCE_SHA,
        compared_with_sha256=CMRC_SHA,
        old_unique_questions=len(questions),
        old_unique_contexts=len(paragraphs),
        duplicate_questions=0,
        duplicate_contexts=0,
        code={
            p.name: sha(p)
            for p in sorted(ENGINE.iterdir())
            if p.suffix in {".py", ".json"}
        },
        protocol=sha(ROOT / "docs/XQUAD_PROTOCOL.md"),
        corpus=snapshot(chunks)["id"],
        all_ids=[q["id"] for q in cases],
        answer_ids=[q["id"] for q in selected],
        removed_ids=[q["id"] for q, _ in negatives(chunks, probes)],
    )


def save(path, value):
    temp = path.with_suffix(".tmp")
    temp.write_text(canonical(value) + "\n", encoding="utf8")
    os.replace(temp, path)


def run_answers(out, chunks, selected, port, fingerprint):
    import httpx

    retriever = Retriever(Store(out / "questions.sqlite3"))
    snap = snapshot(chunks)
    path = out / "answers.json"
    with httpx.Client(
        base_url=f"http://127.0.0.1:{port}",
        trust_env=False,
        follow_redirects=False,
        timeout=180,
    ) as client:
        tags = client.get("/api/tags").raise_for_status().json()["models"]
        model = next((t for t in tags if t["model"] == DEFAULT_MODEL), None)
        require(
            model
            and model.get("digest")
            and model["size"] > 0
            and not model.get("remote_host")
            and not model.get("remote_model"),
            "installed local model required",
        )
        header = dict(
            model=DEFAULT_MODEL, model_digest=model["digest"], plan=fingerprint
        )
        rows = []
        if path.exists():
            stored = json.loads(path.read_text("utf8"))
            require(stored["header"] == header, "cannot resume different model or plan")
            rows = stored["rows"]
        require(len(rows) <= len(selected), "extra answer rows")
        for i, q in enumerate(selected):
            sources = retriever.retrieve(snap, q["question"], "bm25")["results"][:3]
            identity = dict(
                id=q["id"],
                topic=q["topic"],
                gold=q["gold"],
                sources=[s["chunk_id"] for s in sources],
            )
            require(sources, "empty top 3")
            if len(rows) == i:
                rows.append(dict(**identity, conditions={}))
            record = rows[i]
            require(
                all(record[k] == v for k, v in identity.items()), "resume row mismatch"
            )
            conditions = record["conditions"]
            for variant in VARIANTS[i % 3 :] + VARIANTS[: i % 3]:
                if variant in conditions:
                    continue
                started = perf_counter()
                inputs = [] if variant == "direct" else sources
                anchored = variant == "anchored"
                try:
                    body = query_model(
                        client, DEFAULT_MODEL, q["question"], inputs, anchored
                    )
                    result = assess_output(
                        body, inputs, anchored, q["labels"], q["gold"]
                    )
                except (httpx.HTTPError, ValueError, KeyError, TypeError) as error:
                    result = dict(
                        error=type(error).__name__,
                        exact_match=False,
                        grounded_exact=False,
                        char_f1=0.0,
                        verifiable_quote=False,
                        citation_status="failed",
                    )
                result["elapsed_ms"] = round(1000 * (perf_counter() - started))
                conditions[variant] = result
                save(path, dict(header=header, rows=rows))
                if "error" in result and result["error"] in {
                    "ConnectError",
                    "HTTPStatusError",
                }:
                    raise RuntimeError("local endpoint unavailable, failure recorded")
            print(f"answers {i + 1}/{len(selected)}", flush=True)


def rank_all(out, chunks, cases, probes, model_dir, fingerprint):
    encoder = LocalEncoder(model_dir)
    search = Retriever(Store(out / "vectors.sqlite3"), encoder)
    snap = snapshot(chunks)
    path = out / "ranking.json"
    header = {"plan": fingerprint, "model": encoder.fingerprint}
    rows = []
    if path.exists():
        previous = json.loads(path.read_text("utf8"))
        require(previous["header"] == header, "different embedding model or plan")
        rows = previous["rows"]
    plan = [("positive", q, snap) for q in cases] + [
        ("removed", q, s) for q, s in negatives(chunks, probes)
    ]
    require(len(rows) <= len(plan), "extra ranking rows")
    for i, (kind, q, s) in enumerate(plan):
        fixed = dict(
            kind=kind, id=q["id"], topic=q["topic"], gold=q["gold"], snapshot=s["id"]
        )
        if i < len(rows):
            require(
                all(rows[i][k] == v for k, v in fixed.items()),
                "wrong rankings for plan",
            )
            continue
        observed = {}
        for mode in MODES:
            res = search.retrieve(s, q["question"], mode)
            ids = [c["chunk_id"] for c in res["results"]]
            observed[mode] = {"top5": ids, "gate": res["evidence_gate"]}
        rows.append(dict(**fixed, modes=observed))
        if (i + 1) % 50 == 0 or i + 1 == len(plan):
            save(path, dict(header=header, rows=rows))
            print(f"rank {i + 1}/{len(plan)}", flush=True)


def main():
    from filelock import FileLock

    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("mode", choices=("freeze", "rank", "answers"))
    p.add_argument("--dataset", type=Path, required=True)
    p.add_argument("--cmrc", type=Path, required=True)
    p.add_argument("--output", type=Path, required=True)
    p.add_argument("--model-dir", type=Path)
    p.add_argument("--port", type=int, default=11434)
    args = p.parse_args()
    out = args.output
    out.mkdir(parents=True, exist_ok=True)
    with FileLock(str(out / f"{args.mode}.lock"), timeout=0):
        plan = freeze(args.dataset, args.cmrc)
        manifest = out / "plan.json"
        if args.mode == "freeze":
            with manifest.open("x", encoding="utf8") as f:
                f.write(canonical(plan) + "\n")
            print(
                "Frozen",
                sha(manifest),
                len(plan["all_ids"]),
                len(plan["answer_ids"]),
                len(plan["removed_ids"]),
            )
            return
        require(
            plan == json.loads(manifest.read_text("utf8")),
            "changed data, protocol or engine",
        )
        chunks, cases, chosen, probes = load_source(args.dataset)
        if args.mode == "rank":
            require(args.model_dir, "--model-dir required")
            rank_all(out, chunks, cases, probes, args.model_dir, sha(manifest))
        else:
            run_answers(out, chunks, chosen, args.port, sha(manifest))


if __name__ == "__main__":
    main()
