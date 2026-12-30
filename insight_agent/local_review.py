"""Optional, transient second reading of an offline excerpt on this machine."""

import httpx

from .agent import plan_offline_queries
from .answer_benchmark import DEFAULT_MODEL, OLLAMA, query_model, verify_citation
from .details import requested_detail
from .store import Problem


def eligible(run):
    result = run.get("result") or {}
    if (
        run["status"] != "SUCCEEDED"
        or run["provider"] != "offline"
        or result.get("engine") != "deepagents_scripted"
        or result.get("decision") != "answer"
        or not 1 <= len(result["claims"]) <= 2
    ):
        return False
    parts, _ = plan_offline_queries(run["question"], run.get("context") or [])
    if len(parts) != 1 or parts[0] not in run["question"]:
        return False
    sources = {item["chunk_id"]: item["text"] for item in result["evidence"]}
    return all(
        c["text"] == c["quote"]
        and 5 <= len(c["quote"]) <= 400
        and c["quote"] in sources.get(c["chunk_id"], "")
        for c in result["claims"]
    )


def read_again(client, question, claims):
    """Use only the displayed excerpts. Never let the model write a new answer."""
    chunks = [{"chunk_id": c["chunk_id"], "text": c["quote"]} for c in claims]
    body = query_model(client, DEFAULT_MODEL, question, chunks, anchored=True)
    if type(body.get("source")) is int and body["source"] == 0 and body["answer"] == "":
        return {"status": "insufficient"}
    _, reason, _ = verify_citation(body, chunks, anchored=True)
    if reason != "verified":
        return {"status": "unverified"}
    detail = requested_detail(question)
    if detail and not detail.supports_phrase(
        chunks[body["source"] - 1]["text"], body["answer"]
    ):
        return {"status": "condition_mismatch"}
    return {
        "status": "located",
        "number": body["source"],
        "phrase": body["answer"],
    }


def review(run):
    if not eligible(run):
        raise Problem("review_not_available", 409)
    try:
        with httpx.Client(
            base_url=OLLAMA,
            timeout=httpx.Timeout(90, connect=2),
            trust_env=False,
            follow_redirects=False,
        ) as client:
            # Avoid Ollama's remote-backed entries. Never request a model pull.
            items = client.get("/api/tags").raise_for_status().json().get("models")
            local = [
                entry
                for entry in items
                if entry.get("name") == DEFAULT_MODEL
                and not entry.get("remote_model")
                and not entry.get("remote_host")
                and entry.get("details", {}).get("format") == "gguf"
                and entry.get("size", 0) > 0
            ]
            if len(local) != 1:
                raise Problem("review_model_missing", 503)
            return read_again(client, run["question"], run["result"]["claims"])
    except Problem:
        raise
    except (httpx.HTTPError, ValueError, TypeError, AttributeError, KeyError) as exc:
        raise Problem("review_unavailable", 503) from exc
