"""Personal, visible tasks only. Only an explicit detail query includes question previews."""

from datetime import datetime, timedelta, timezone
import re


# Reuse the exact offline responses, including for records before the dashboard.
# Free-form model replies are never assigned a reason based on a partial match.
OFFLINE_MESSAGES = {
    "missing_details": "需要具体环境与错误信息。",
    "missing_subject": "已检出的资料无法核对所问的事项或时间，暂不作答。",
    "split_question": "离线摘录一次最多查两段问题，每段最多 500 字符。",
    "rewrite_followup": "上文和追问合在一起超过检索长度，请单独写全问题。",
    "live_data": "离线手册无法读取实时数据或个人账户状态。请在对应业务系统核实，或询问查询步骤。",
    "partial": "只找到部分问题的依据，暂不合并为完整答复。",
    "incomplete_quote": "已读资料不足以为每段问题提供至少 5 个字符的连续引文。",
    "missing_detail_evidence": "找到相关资料，但摘录未覆盖所问的状态码或操作，暂不作答。",
    "missing_quantity": "已读资料里没有找到同时符合所问对象和单位的数值，暂不作答。",
    "missing_condition": "已读资料没有明确覆盖所问日期或收费条件，暂不作答。",
    "weak_evidence": "搜到了候选片段，相关性不足，暂不作答。可以查看原文或补充具体条件。",
    "no_evidence": "当前知识快照没有检索到相关资料，请补充文档。",
}

TOPICS = (
    ("troubleshooting", r"报错|排查|错误|失败|超时|故障|异常|拒绝|\b[45]\d{2}\b"),
    ("comparison", r"对比|比较|区别|差异|不同|如何选"),
    ("status", r"实时|当前|今天|现在|此刻|余额"),
    ("procedure", r"怎么|怎样|如何|步骤|操作|配置"),
    ("concept", r"是什么|含义|原理|为什么|介绍|意思"),
)
LOCAL = timezone(timedelta(hours=8))


def topic(question):
    return next(
        (key for key, pattern in TOPICS if re.search(pattern, question)), "other"
    )


def reason(engine, summary):
    if engine == "deepagents_scripted":
        for code, message in OFFLINE_MESSAGES.items():
            if summary == message:
                return code
    return "unknown"


CATEGORIES = {
    "sources": ("offline", "deepseek"),
    "status": ("SUCCEEDED", "FAILED", "CANCELLED", "QUEUED", "RUNNING"),
    "decisions": ("answer", "needs_info", "out_of_scope", "unknown"),
    "topics": (*(key for key, _ in TOPICS), "other"),
    "reasons": (*OFFLINE_MESSAGES, "unknown"),
    "reviews": ("supported", "partially_supported", "unsupported", "missing"),
    "adoption": ("used", "edited", "unused", "missing"),
}
PAGE_SIZE = 10


def _buckets(row):
    """A task only belongs to categories whose denominator includes it."""
    labels = {
        "sources": row["provider"],
        "status": row["status"],
        "topics": topic(row["question"]),
    }
    if row["status"] != "SUCCEEDED":
        return labels
    labels["reviews"] = row["verdict"] or "missing"
    decision = row["decision"]
    labels["decisions"] = decision if decision in CATEGORIES["decisions"] else "unknown"
    if decision == "answer":
        labels["adoption"] = row["choice"] or "missing"
    elif decision in {"needs_info", "out_of_scope"}:
        labels["reasons"] = reason(row["engine"], row["summary"])
    return labels


def _period(days, now):
    today = (now or datetime.now(LOCAL)).astimezone(LOCAL).date()
    first = today - timedelta(days=days - 1)
    return [(first + timedelta(days=i)).isoformat() for i in range(days)]


def summarize_tasks(store, days, provider, *, now=None):
    """Count one current state per submitted question, regardless of retries."""
    dates = _period(days, now)
    daily = {day: {"tasks": 0, "answers": 0} for day in dates}
    counts = {
        "tasks": 0,
        "notes": 0,
        "daily": daily,
        **{group: dict.fromkeys(keys, 0) for group, keys in CATEGORIES.items()},
    }
    for row in store.metric_rows(dates[0], dates[-1], provider):
        labels = _buckets(row)
        counts["tasks"] += 1
        for group, key in labels.items():
            counts[group][key] += 1
        day = daily[row["day"]]
        day["tasks"] += 1
        if labels.get("decisions") == "answer":
            day["answers"] += 1
        if row["status"] == "SUCCEEDED":
            counts["notes"] += row["saved"]
    return counts


def matching_tasks(store, days, provider, group, key, offset, *, now=None):
    """Recheck visibility on every page. Never serialize raw storage rows."""
    dates = _period(days, now)
    items = []
    total = 0
    for row in store.metric_rows(dates[0], dates[-1], provider):
        labels = _buckets(row)
        if labels["status"] == "FAILED" or labels.get("reviews") in {
            "partially_supported",
            "unsupported",
        }:
            labels["attention"] = "problems"
        if labels.get(group) != key:
            continue
        if offset <= total < offset + PAGE_SIZE:
            item = {
                field: row[field]
                for field in ("id", "session_id", "day", "provider", "status")
            }
            question = row["question"]
            item["question"] = question[:80] + ("…" if len(question) > 80 else "")
            items.append(item)
        total += 1
    return {"items": items, "total": total}
