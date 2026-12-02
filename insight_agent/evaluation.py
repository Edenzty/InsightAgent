"""Authored regression cases; no claim of blind or real-model evaluation."""

import json
from pathlib import Path
from uuid import uuid4
from .store import Store
from .agent import Investigator
from .retrieval import search

CASES = [
    ("401身份认证失败怎么排查", ["http"], "answer"),
    ("403权限不足要检查什么", ["http"], "answer"),
    ("客户端超时后应该换请求编号吗", ["http"], "answer"),
    ("HTTP 200是否表示业务成功", ["http"], "answer"),
    ("attempted relative import with no known parent package", ["python"], "answer"),
    ("VS Code调试module和cwd怎么设置", ["python"], "answer"),
    ("虚拟环境site-packages混用怎么办", ["python"], "answer"),
    ("导入文档草稿何时能被检索", ["knowledge"], "answer"),
    ("知识库快照回滚会影响旧引用吗", ["knowledge"], "answer"),
    ("文档退役后历史引用还保留吗", ["knowledge"], "answer"),
    ("BM25的分数是不是正确概率", ["retrieval"], "answer"),
    ("Recall@5与引用存在性的区别", ["retrieval"], "answer"),
    ("工具调用预算如何限制", ["agent"], "answer"),
    ("运行中任务中断后恢复怎么做", ["agent"], "answer"),
    ("SQL事务失败为什么要回滚", ["sql"], "answer"),
    ("唯一约束如何保证幂等", ["sql"], "answer"),
    ("BM25如何检索；真实模型请求预算怎么登记", ["retrieval", "agent"], "answer"),
    ("知识库修订发布怎么做；SQL事务失败怎么回滚", ["knowledge", "sql"], "answer"),
    ("报错了", [], "needs_info"),
    ("火星天气预报", [], "out_of_scope"),
]


def evaluate(output):
    output = Path(output)
    output.mkdir(parents=True, exist_ok=False)
    store = Store(output / "evaluation.sqlite3")
    agent = Investigator(store)
    rows = []
    for question, gold, decision in CASES:
        baseline = search(store.snapshot()["chunks"], question, 5)
        sid = store.new_session()["id"]
        run = store.create_run(sid, question, "offline", uuid4().hex)
        result = agent.execute(run["id"])
        found = {c["document_id"] for c in baseline}
        agent_docs = {
            e["document_id"] for e in (result["result"] or {}).get("evidence", [])
        }
        rows.append(
            {
                "question": question,
                "expected_documents": gold,
                "expected_decision": decision,
                "baseline_recall_at_5": len(set(gold) & found) / len(gold)
                if gold
                else None,
                "agent_evidence_recall": len(set(gold) & agent_docs) / len(gold)
                if gold
                else None,
                "decision_match": result["status"] == "SUCCEEDED"
                and result["result"]["decision"] == decision,
                "status": result["status"],
                "decision": result["result"]["decision"] if result["result"] else None,
                "tools": len(result["trace"]),
                "run_id": run["id"],
            }
        )
    relevant = [r for r in rows if r["expected_documents"]]
    report = {
        "dataset": "20 authored regression cases; not blind; scripted generation only",
        "cases": len(rows),
        "baseline_macro_recall_at_5": sum(r["baseline_recall_at_5"] for r in relevant)
        / len(relevant),
        "agent_macro_evidence_recall": sum(r["agent_evidence_recall"] for r in relevant)
        / len(relevant),
        "scripted_decision_matches": sum(r["decision_match"] for r in rows),
        "paid_model_requests": store.budget()["used"],
        "rows": rows,
    }
    (output / "report.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(
        json.dumps(
            {k: v for k, v in report.items() if k != "rows"},
            ensure_ascii=False,
            indent=2,
        )
    )
