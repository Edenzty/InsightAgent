"""Explain review priorities without modifying stored results or scoring truth."""

import re
from unicodedata import normalize


# This is deliberately a surface check. Do not convert units or infer meaning.
QUANTITY = re.compile(
    r"[+-]?[0-9]+(?:\.[0-9]+)?"
    r"(?:\s*(?:毫秒|秒钟?|分钟|小时|工作日|天|周|个月|次|元|%|[kmgt]i?b\b|ms\b))?",
    re.IGNORECASE,
)


def quantities(text):
    return {
        re.sub(r"\s+", "", match.group()).casefold()
        for match in QUANTITY.finditer(normalize("NFKC", text))
    }


def _quote_lines(source, quote):
    """Inclusive line offsets in the saved chunk, one pair per exact match."""
    lines = []
    if not quote.strip():
        return lines
    start = source.find(quote)
    while start >= 0:
        end = start + len(quote) - 1
        lines.append([source.count("\n", 0, start), source.count("\n", 0, end)])
        start = source.find(quote, start + 1)  # Include overlapping occurrences.
    return lines


def citation_checks(result):
    """One entry per claim, even when multiple claims cite the same chunk."""
    result = result or {}
    sources = {
        chunk["chunk_id"]: chunk.get("text")
        for chunk in result.get("evidence", [])
        if "chunk_id" in chunk
    }
    checks = []
    for claim in result.get("claims", []):
        text, quote = claim["text"].strip(), claim["quote"].strip()
        missing = sorted(quantities(text) - quantities(quote))
        if not text or not quote:
            kind, message = "empty", "主张或引文为空，请重新核对来源。"
        elif missing:
            kind = "quantity"
            message = (
                "引文中未找到相同写法的数值或单位（"
                + "、".join(missing)
                + "），请核对原文和换算。"
            )
        elif text in quote:
            kind, message = "excerpt", "主张可在引文中逐字找到，仍需核对适用条件。"
        else:
            kind, message = "paraphrase", "主张包含转述，请核对条件、否定词和适用对象。"
        check = {"kind": kind, "message": message}
        source = sources.get(claim.get("chunk_id"))
        if source is not None and quote:
            lines = _quote_lines(source, claim["quote"])
            check["quote_lines"] = lines
            if not lines:
                check["message"] += "未能定位引文，请核对保存的原文。"
            elif len(lines) > 1:
                check["message"] += (
                    f"同一片段有 {len(lines)} 处相同引文，请逐处核对适用条件。"
                )
        checks.append(check)
    return checks
