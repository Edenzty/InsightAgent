"""Select contiguous, question-specific quotes from the offline tool reads."""

import re

from .details import Detail, requested_detail
from .insights import OFFLINE_MESSAGES
from .question_scope import Subject, requested_subject
from .quantity import Quantity, requested_quantity
from .retrieval import tokens


_CODE = r"[1-5][0-9]{2}(?![a-zA-Z0-9_]|\s*(?:毫秒|秒|分钟|小时|次|ms\b))"
_HTTP = re.compile(
    rf"(?<![a-z0-9_])http\s*(?:状态码|错误码|返回码)?\s*[:：]?\s*"
    rf"({_CODE}(?:\s*(?:和|与|或|、|/|对比|vs)\s*{_CODE})*)",
    re.I,
)


def http_codes(text):
    return {code for group in _HTTP.findall(text) for code in re.findall(_CODE, group)}


def _action(query):
    # Only test an explicit question about an action. Synonyms may still
    # require manual review. Do not treat a one-character particle as evidence.
    parts = re.split(r"能否|能不能|可否|可不可以", query)
    if len(parts) == 1:
        return ""
    return parts[-1].strip(" 。吗呢？?")


def _compact(text):
    return "".join(text.casefold().split())


def focused_quote(text, query, quantity=None):
    """Keep the matching line, or a group of complete sentences on a long line."""
    text = text.strip()
    passage = quantity.passage(text) if quantity else None
    if quantity and not passage:
        return ""
    if len(text) <= 160:
        return text
    terms = set(tokens(query))

    def overlap(value):
        return len(terms.intersection(tokens(value)))

    if passage:
        left = text.rfind("\n", 0, passage.start()) + 1
        line = text[left:].split("\n", 1)[0].strip()
    else:
        line = max(text.splitlines(), key=overlap).strip()
    if len(line) < 5 or not overlap(line):
        # A title or a vector may be the only match. A chunk has at most 400
        # characters, so keep it intact rather than pretend to locate a sentence.
        return text
    if len(line) <= 160:
        return line
    spans = list(re.finditer(r"[^。！？]+[。！？]*", line))
    if not spans:
        return line
    if passage:
        point = line.index(passage.group().strip())
        start = end = next((i for i, span in enumerate(spans) if span.end() > point), 0)
    else:
        start = end = max(range(len(spans)), key=lambda i: overlap(spans[i].group()))
    # Prefer following conditions and exceptions. Never cut through a sentence
    # just to meet the 160-character display target.
    while end + 1 < len(spans) and spans[end + 1].end() - spans[start].start() <= 160:
        end += 1
    while start and spans[end].end() - spans[start - 1].start() <= 160:
        start -= 1
    quote = line[spans[start].start() : spans[end].end()].strip()
    return quote if len(quote) >= 5 else line


def excerpt_hits(search):
    """Prefer compatible hits already admitted by this search."""
    hits = search["results"]
    quantity = requested_quantity(search["query"])
    detail = requested_detail(search["query"])
    if not quantity and not detail:
        return hits[:2]
    cutoff = search.get("gate_policy", {}).get("bm25_min")
    supported = [
        hit
        for rank, hit in enumerate(hits)
        if (
            not rank
            or search["mode"] != "bm25"
            or cutoff is None
            or hit["bm25_score"] >= cutoff
        )
        and (not quantity or quantity.passage(hit["text"]))
        and (not detail or detail.matches(hit["text"]))
    ]
    return (supported or hits)[:2]


def select_excerpts(searches, evidence):
    """A search passing its gate doesn't give every runner-up the same score."""
    read = {chunk["chunk_id"]: chunk["text"] for chunk in evidence}
    claims = {}
    for search in searches:
        covered = False
        query = search.get("effective_query") or search["query"]
        terms = set(tokens(query))
        codes = http_codes(search["query"])
        found_codes = set()
        action = _action(search["query"])
        action_terms = {t for t in tokens(action) if len(t) > 1}
        named = re.search(
            r"(?<!技术)支持([^，。、？?；;！!]{2,30})吗$",
            search["query"].rstrip(" ?？"),
        )
        feature = named[1].strip() if named else ""
        primary = set()
        cutoff = search.get("gate_policy", {}).get("bm25_min")
        quantity = requested_quantity(search["query"])
        detail = requested_detail(search["query"])
        subject = requested_subject(search["query"])
        for index, hit in enumerate(excerpt_hits(search)):
            cid = hit["chunk_id"]
            if cid not in read:
                continue
            quote = focused_quote(read[cid], query, quantity)
            if len(quote) < 5 or (detail and not detail.matches(quote)):
                continue
            if subject and not subject.supports(hit, quote):
                continue
            present = http_codes(quote) | http_codes(hit["section"])
            if heading := re.match(rf"^({_CODE})", hit["section"]):
                present.add(heading[1])
            if codes and not present & codes:
                continue
            if feature and _compact(feature) not in _compact(quote):
                continue
            if action_terms and not action_terms.intersection(tokens(quote)):
                continue
            if search["mode"] == "bm25":
                matched = terms.intersection(tokens(hit["section"] + " " + quote))
                if index and (
                    (cutoff is not None and hit["bm25_score"] < cutoff)
                    or matched < primary
                ):
                    continue
                primary = matched
            found_codes.update(present)
            covered = True
            claims[cid, quote] = {"text": quote, "chunk_id": cid, "quote": quote}
        if missing := codes - found_codes:
            return [], "HTTP " + "、".join(sorted(missing))
        if not covered:
            return [], detail or quantity or subject or feature or (
                action if action_terms else ""
            )
    return list(claims.values()), ""


def excerpt_answer(searches, evidence):
    claims, missing = select_excerpts(searches, evidence)
    if claims:
        return {
            "decision": "answer",
            "summary": "以下为离线脚本摘录，请核对原文；不代表真实模型的理解效果。",
            "questions": [],
            "claims": claims,
        }
    if isinstance(missing, Subject):
        reason = "missing_subject"
        detail = "日期或时间" if missing.scheduled else "具体清单"
        question = f"请补充写明「{missing.term}」{detail}的原文。"
    elif isinstance(missing, Detail):
        reason = "missing_condition"
        question = f"请核对「{missing.label}」，或补充明确说明该条件的原文。"
    elif isinstance(missing, Quantity):
        reason = "missing_quantity"
        question = (
            f"请补充「{missing.query[:100]}」中所问对象的具体数值、单位和适用条件。"
        )
    elif missing:
        reason = "missing_detail_evidence"
        question = f"请核对「{missing[:100]}」的表述，或补充对应的手册段落。"
    else:
        reason = "incomplete_quote"
        question = "请核对已读资料，补充包含适用条件的完整原句后再试。"
    return {
        "decision": "needs_info",
        "summary": OFFLINE_MESSAGES[reason],
        "claims": [],
        "questions": [question],
    }
