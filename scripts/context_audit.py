"""Paired, authored scope and follow-up scenarios using the real offline agent."""

import argparse
from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from insight_agent.agent import Investigator
from insight_agent.decision_audit import score
from insight_agent.semantic import LocalEncoder, Retriever
from insight_agent.store import Store

# Test-only expected decisions, sections and forbidden subjects never enter the prompt.
AUTH = "http/401 身份认证失败"
PERM = "http/403 权限不足"
PRIOR = "收到 HTTP 401 时 Authorization 需要检查什么？"
CASES = [
    (
        "scope-1",
        "",
        "数据库事务中的写入失败为什么需要回滚？",
        "answer",
        "sql/事务原子性",
        "",
    ),
    ("scope-2", "", "数据库课程的期末考试在哪一天？", "out_of_scope", "", ""),
    (
        "scope-3",
        "",
        "列出文档发布后能检索到的新修订",
        "answer",
        "knowledge/草稿与发布",
        "",
    ),
    ("scope-4", "", "请列举最近发布的唱片", "out_of_scope", "", ""),
    ("scope-5", "", "列出刚刚发布的游戏", "out_of_scope", "", ""),
    ("scope-6", "", "网络课程的考试什么时候举行？", "out_of_scope", "", ""),
    ("help-1", "", "还是不行，能帮忙看一下吗？", "needs_info", "", ""),
    ("help-2", "", "一直失败，帮我排查一下吧", "needs_info", "", ""),
    ("help-3", "", "HTTP 403", "answer", PERM, "401"),
    ("help-4", "", "HTTP 401 一直失败，能帮忙看看吗？", "answer", AUTH, "403"),
    ("follow-1", PRIOR, "那 403 呢？", "answer", PERM, "401"),
    ("follow-2", PRIOR, "如果换成 404 呢？", "needs_info", "", ""),
    ("follow-3", PRIOR, "这个状态码应该怎么排查？", "answer", AUTH, "403"),
    ("follow-4", PRIOR, "刚才说错了，其实是 HTTP 403 权限不足", "answer", PERM, "401"),
    ("follow-5", PRIOR, "那 HTTP 401 和 403 呢？", "answer", AUTH + "|" + PERM, ""),
    ("follow-6", PRIOR, "这个数据库课程的补考什么时候开始？", "out_of_scope", "", ""),
    (
        "pair-1",
        "",
        "HTTP 403 权限不足如何处理；帮我列出近期发布的歌曲",
        "needs_info",
        "",
        "",
    ),
    (
        "pair-2",
        "",
        "HTTP 401 身份认证怎么处理；HTTP 403 权限不足呢？",
        "answer",
        AUTH + "|" + PERM,
        "",
    ),
]


def audit(mode, model_dir=None):
    with TemporaryDirectory() as root:
        store = Store(Path(root) / "context.sqlite3")
        encoder = LocalEncoder(model_dir) if model_dir else None
        agent = Investigator(store, retriever=Retriever(store, encoder))
        rows = []
        for code, prior, query, decision, sections, exclude in CASES:
            sid = store.new_session()["id"]

            def ask(text, turn):
                task = store.create_run(
                    sid, text, "offline", f"context-{code}-{turn}", retrieval_mode=mode
                )
                return agent.execute(task["id"])

            history = ask(prior, 1) if prior else None
            run = ask(query, 2)
            result = score(decision, sections.split("|") if sections else [], run)
            if history and history["status"] != "SUCCEEDED":
                result["errors"].append("context_failed")
            if exclude and any(exclude in section for section in result["cited"]):
                result["errors"].append("previous_subject")
            result["passed"] = not result["errors"]
            rows.append(
                dict(id=code, question=query, prior=prior, expected=decision, **result)
            )
        return {
            "mode": mode,
            "snapshot_id": store.snapshot()["id"],
            "fixture_sha256": sha256(json.dumps(CASES).encode()).hexdigest(),
            "model": encoder.fingerprint if encoder and mode != "bm25" else None,
            "paid_requests": store.budget()["used"],
            "passed": sum(r["passed"] for r in rows),
            "failed_ids": [r["id"] for r in rows if not r["passed"]],
            "rows": rows,
        }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mode", choices=["bm25", "vector", "hybrid"], default="bm25")
    parser.add_argument("--model-dir", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if args.mode != "bm25" and not args.model_dir:
        parser.error(
            "Supply --model-dir for an existing verified local embedding model"
        )
    if args.output.exists():
        parser.error("Choose a new report path")
    report = audit(args.mode, args.model_dir)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with args.output.open("x", encoding="utf-8") as f:
        json.dump(report, f, ensure_ascii=False, indent=2)
    print(args.mode, report["passed"], "/", len(CASES), report["failed_ids"])
    if report["paid_requests"] or any(r["actual"] == "failed" for r in report["rows"]):
        raise SystemExit("Incomplete offline run")


if __name__ == "__main__":
    main()
