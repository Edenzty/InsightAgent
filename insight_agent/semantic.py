"""CPU semantic retrieval, persistent chunk vectors, and transparent rank fusion."""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from threading import RLock
from time import perf_counter

from .quantity import exact_count_sentence
from .retrieval import search as bm25
from .store import Problem

MODEL = "BAAI/bge-small-zh-v1.5"


def normalize_query(query):
    additions = []
    for pattern, term in [
        (r"\bvs\s*code\b|\bvscode\b|\bf5\b", "VS Code 调试"),
        (r"\bliveness\b", "存活检查"),
        (r"\breadiness\b", "就绪检查"),
    ]:
        if re.search(pattern, query, re.I):
            additions.append(term)
    return query + (" " + " ".join(additions) if additions else "")


class LocalEncoder:
    """Runtime is local-files-only; downloads happen only in prepare_model()."""

    def __init__(self, directory):
        self.directory = Path(directory)
        self._model = None
        self.lock = RLock()
        manifest = self.directory / "manifest.json"
        self.manifest = (
            json.loads(manifest.read_text("utf-8")) if manifest.exists() else None
        )

    @property
    def ready(self):
        return self.manifest is not None

    @property
    def fingerprint(self):
        if not self.ready:
            raise Problem("semantic_model_not_ready", 422)
        return self.manifest["fingerprint"]

    def encode(self, texts, query=False):
        if not self.ready:
            raise Problem("semantic_model_not_ready", 422)
        from fastembed import TextEmbedding
        import numpy as np

        with self.lock:
            if self._model is None:
                self._model = TextEmbedding(
                    MODEL,
                    cache_dir=str(self.directory),
                    threads=2,
                    local_files_only=True,
                    specific_model_path=str(
                        self.directory / self.manifest["model_subdirectory"]
                    )
                    if self.manifest.get("model_subdirectory")
                    else None,
                )
            fn = self._model.query_embed if query else self._model.passage_embed
            vectors = np.asarray(list(fn(texts)), dtype=np.float32)
            norms = np.linalg.norm(vectors, axis=1, keepdims=True)
            if not np.isfinite(vectors).all() or np.any(norms == 0):
                raise Problem("invalid_embedding", 500)
            return vectors / norms


def prepare_model(directory):
    """Explicit opt-in model download, followed by a reproducible file manifest."""
    from fastembed import TextEmbedding

    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    verified = directory / "verified"
    from .model_download import download

    download(directory)
    model = TextEmbedding(
        MODEL,
        cache_dir=str(directory),
        threads=2,
        specific_model_path=str(verified)
        if (verified / "model_optimized.onnx").exists()
        else None,
    )
    vector = next(model.embed(["技术手册检索验证"]))
    active_root = (
        verified
        if (verified / "model_optimized.onnx").exists()
        else Path(model.model._model_dir)
    )
    files = {
        p.relative_to(directory).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
        for p in sorted(active_root.rglob("*"))
        if p.is_file()
        and (p.suffix in {".onnx", ".json", ".txt"})
        and p.name != "manifest.json"
        and ".cache" not in p.parts
    }
    if not any(name.endswith(".onnx") for name in files):
        raise RuntimeError("model_weights_not_found")
    fingerprint = hashlib.sha256(json.dumps(files, sort_keys=True).encode()).hexdigest()
    manifest = {
        "model": MODEL,
        "dimensions": len(vector),
        "files": files,
        "fingerprint": fingerprint,
        "runtime": "FastEmbed/ONNX CPU",
        "source": "https://huggingface.co/BAAI/bge-small-zh-v1.5",
    }
    if (verified / "model_optimized.onnx").exists():
        manifest["model_subdirectory"] = "verified"
    (directory / "manifest.json").write_text(
        json.dumps(manifest, indent=2), encoding="utf-8"
    )
    return manifest


def _single_numeric_match(question: str, text: str) -> bool:
    """A narrow retrieval signal for one short chunk, never an answer verdict."""
    if exact_count_sentence(question, text):
        return True
    # A single, complete deadline sentence. Exclude lists, alternatives and
    # exceptions even when the first half looks like an exact numeric match.
    deadline = re.fullmatch(
        r"([\u4e00-\u9fff]{5,38}后)(?:应|需|须)?在(?:几|多少)(分钟|小时|秒|天)内([\u4e00-\u9fff]{2,8})[？?]?",
        question.strip(),
    )
    if deadline:
        subject, unit, action = deadline.groups()
        return bool(
            re.fullmatch(
                rf"{re.escape(subject)}(?:应|需|须)?在\s*\d+(?:\.\d+)?\s*{unit}内{re.escape(action)}[。.]?",
                text.strip(),
            )
        )
    match = re.fullmatch(
        r"([\u4e00-\u9fff]{6,40}?[为是])多少(分钟|小时|天|次|秒|个)[？?]?",
        question.strip(),
    )
    if not match or "多少" in match[1]:
        return False
    prefix, unit = match.groups()
    if text.count(prefix) != 1:
        return False
    # Require a single number and a closed phrase. Do not infer ranges or options.
    tail = text.split(prefix, 1)[1]
    return bool(
        re.match(
            rf"\s*\d+(?:\.\d+)?\s*{re.escape(unit)}(?=[ \t]*(?:[，。；,;！!\n]|$))",
            tail,
        )
    )


class Retriever:
    def __init__(self, store, encoder=None):
        self.store, self.encoder = store, encoder
        self.lock = RLock()
        with store.connection(True) as db:
            db.execute("""CREATE TABLE IF NOT EXISTS chunk_vectors(
              model TEXT,chunk_id TEXT,content_hash TEXT,dimensions INTEGER,vector BLOB,
              PRIMARY KEY(model,chunk_id,content_hash))""")

    @property
    def ready(self):
        return self.encoder is not None and self.encoder.ready

    def dense(self, chunks, query):
        if not self.ready:
            raise Problem("semantic_model_not_ready", 422)
        import numpy as np

        model = self.encoder.fingerprint
        rows, missing, identities = {}, [], {}
        with self.lock:
            with self.store.connection() as db:
                for chunk in chunks:
                    text = (
                        chunk["title"] + "\n" + chunk["section"] + "\n" + chunk["text"]
                    )
                    hashed = hashlib.sha256(text.encode()).hexdigest()
                    identities[chunk["chunk_id"]] = (hashed, text)
                    row = db.execute(
                        "SELECT vector,dimensions FROM chunk_vectors WHERE model=? AND chunk_id=? AND content_hash=?",
                        (model, chunk["chunk_id"], hashed),
                    ).fetchone()
                    if row:
                        vector = np.frombuffer(row["vector"], dtype=np.float32)
                        if (
                            len(vector) != row["dimensions"]
                            or not np.isfinite(vector).all()
                        ):
                            raise Problem("corrupt_vector_cache", 500)
                        rows[chunk["chunk_id"]] = vector
                    else:
                        missing.append(chunk)
            if missing:
                vectors = self.encoder.encode(
                    [identities[c["chunk_id"]][1] for c in missing]
                )
                with self.store.connection(True) as db:
                    for chunk, vector in zip(missing, vectors):
                        rows[chunk["chunk_id"]] = vector
                        db.execute(
                            "INSERT OR REPLACE INTO chunk_vectors VALUES(?,?,?,?,?)",
                            (
                                model,
                                chunk["chunk_id"],
                                identities[chunk["chunk_id"]][0],
                                len(vector),
                                vector.astype("float32").tobytes(),
                            ),
                        )
        if not chunks:
            return [], 0
        q = self.encoder.encode([query], query=True)[0]
        scores = np.stack([rows[c["chunk_id"]] for c in chunks]) @ q
        return sorted(
            (c | {"score": float(score)} for c, score in zip(chunks, scores)),
            key=lambda c: (-c["score"], c["chunk_id"]),
        ), len(missing)

    def retrieve(self, snapshot, query, mode="bm25", limit=5, document_ids=None):
        if mode not in {"bm25", "vector", "hybrid"} or not 1 <= limit <= 10:
            raise Problem("invalid_retrieval_mode", 422)
        started = perf_counter()
        original_query = query
        query = normalize_query(query)
        chunks = snapshot["chunks"]
        if document_ids:
            allowed = set(document_ids)
            chunks = [c for c in chunks if c["document_id"] in allowed]
        sparse = bm25(chunks, query, max(limit, 20))
        dense, indexed = self.dense(chunks, query) if mode != "bm25" else ([], 0)
        sparse_rank = {c["chunk_id"]: i + 1 for i, c in enumerate(sparse)}
        dense_rank = {c["chunk_id"]: i + 1 for i, c in enumerate(dense[:20])}
        sparse_score = {c["chunk_id"]: c["score"] for c in sparse}
        dense_score = {c["chunk_id"]: c["score"] for c in dense}
        if mode == "bm25":
            selected = sparse[:limit]
        elif mode == "vector":
            selected = dense[:limit]
        else:
            # RRF combines ranks, never incomparable BM25 and cosine magnitudes.
            fusion_sparse = sparse if sparse and sparse[0]["score"] >= 4 else []
            fusion_sparse_rank = {
                c["chunk_id"]: i + 1 for i, c in enumerate(fusion_sparse)
            }
            pool = {c["chunk_id"]: c for c in fusion_sparse + dense[:20]}
            selected = []
            for cid, chunk in pool.items():
                score = sum(
                    1 / (60 + rank)
                    for rank in (fusion_sparse_rank.get(cid), dense_rank.get(cid))
                    if rank
                )
                selected.append(chunk | {"score": score})
            selected = sorted(selected, key=lambda c: (-c["score"], c["chunk_id"]))[
                :limit
            ]
        results = [
            c
            | {
                "rank": i + 1,
                "bm25_rank": sparse_rank.get(c["chunk_id"]),
                "vector_rank": dense_rank.get(c["chunk_id"]),
                "bm25_score": sparse_score.get(c["chunk_id"]),
                "vector_score": dense_score.get(c["chunk_id"]),
            }
            for i, c in enumerate(selected)
        ]
        # This is an evidence gate, not a calibrated probability of correctness.
        policy_path = Path(__file__).with_name("retrieval_policy.json")
        policy = (
            json.loads(policy_path.read_text("utf-8"))
            if policy_path.exists()
            else {"bm25_min": 5.0, "cosine_min": 0.43}
        )
        related = bool(results) and (
            sparse[0]["score"] >= policy["bm25_min"]
            if mode == "bm25" and sparse
            else bool(dense) and dense[0]["score"] >= policy["cosine_min"]
        )
        reason = "score" if related else "below_threshold"
        if (
            not related
            and mode == "bm25"
            and len(chunks) == 1
            and results
            and _single_numeric_match(original_query, results[0]["text"])
        ):
            related = True
            reason = "single_numeric_match"
        return {
            "gate_reason": reason,
            "snapshot_id": snapshot["id"],
            "query": original_query,
            "effective_query": query,
            "mode": mode,
            "results": results,
            "evidence_gate": related,
            "gate_policy": policy,
            "new_vectors": indexed,
            "elapsed_ms": round((perf_counter() - started) * 1000, 2),
            "embedding_model": MODEL if mode != "bm25" else None,
        }
