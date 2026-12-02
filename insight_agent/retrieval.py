"""Transparent BM25 over heading-aware, versioned chunks. No network or vectors."""

from collections import Counter
import hashlib
import math
import re


def tokens(text):
    text = text.lower()
    english = re.findall(r"[a-z0-9_]+", text)
    chinese = re.findall(r"[\u4e00-\u9fff]+", text)
    return english + [
        part[i : i + 2] for part in chinese for i in range(max(1, len(part) - 1))
    ]


def split_document(document_id, revision, title, text):
    section, lines, chunks = title, [], []
    fenced = False

    def flush():
        content = "\n".join(lines).strip()
        for start in range(0, len(content), 340):
            piece = content[start : start + 400]
            identity = f"{document_id}:{revision}:{section}:{start}:{piece}"
            cid = "C-" + hashlib.sha256(identity.encode()).hexdigest()[:20]
            chunks.append(
                {
                    "chunk_id": cid,
                    "document_id": document_id,
                    "revision": revision,
                    "title": title,
                    "section": section,
                    "text": piece,
                }
            )

    for line in text.splitlines():
        if line.lstrip().startswith(("```", "~~~")):
            fenced = not fenced
        match = re.match(r"^#{1,6}\s+(.+)$", line) if not fenced else None
        if match:
            flush()
            lines.clear()
            section = match.group(1).strip()
        else:
            lines.append(line)
    flush()
    return chunks


def search(chunks, query, limit=5):
    query_tokens = set(tokens(query))
    if not chunks or not query_tokens:
        return []
    bags = [
        Counter(tokens(c["title"] + " " + c["section"] + " " + c["text"]))
        for c in chunks
    ]
    average = sum(sum(b.values()) for b in bags) / len(bags) or 1
    frequencies = {q: sum(q in bag for bag in bags) for q in query_tokens}
    scored = []
    for c, bag in zip(chunks, bags):
        score = 0.0
        for q in query_tokens:
            tf = bag[q]
            if tf:
                idf = math.log(
                    1 + (len(chunks) - frequencies[q] + 0.5) / (frequencies[q] + 0.5)
                )
                score += (
                    idf
                    * tf
                    * 2.5
                    / (tf + 1.5 * (0.25 + 0.75 * sum(bag.values()) / average))
                )
        if score > 0:
            scored.append(c | {"score": round(score, 6)})
    return sorted(scored, key=lambda x: (-x["score"], x["chunk_id"]))[:limit]
