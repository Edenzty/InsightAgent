import argparse
import json
import os
from pathlib import Path
from uuid import uuid4


def demo(output):
    from .store import Store
    from .agent import Investigator

    path = Path(output)
    path.mkdir(parents=True, exist_ok=False)
    store = Store(path / "demo.sqlite3")
    agent = Investigator(store)
    sid = store.new_session()["id"]
    checks = []

    def check(name, condition):
        if not condition:
            raise AssertionError(name)
        checks.append({"check": name, "passed": True})

    def ask(question):
        run = store.create_run(sid, question, "offline", uuid4().hex)
        return agent.execute(run["id"])

    run = ask("HTTP 401和403有什么区别？")
    check(
        "真实DeepAgents三类取证工具",
        run["status"] == "SUCCEEDED"
        and {t["tool"] for t in run["trace"]}
        == {"get_conversation_context", "search_knowledge", "read_evidence"},
    )
    check(
        "逐条引文核对",
        run["result"]["decision"] == "answer" and bool(run["result"]["claims"]),
    )
    old = run["snapshot"]["id"]
    version = store.stage(
        "http",
        "新版HTTP手册",
        "# 新版\n认证失败先核对身份令牌，不关闭认证。",
        "demo-update",
    )
    check("未发布草稿不影响检索", store.snapshot()["id"] == old)
    store.publish("http", version["revision"], 1)
    check("发布后新快照变化", store.snapshot()["id"] != old)
    check("历史任务仍绑定旧资料", store.run(run["id"])["snapshot"]["id"] == old)
    store.publish("http", 1, version["revision"])
    check("回滚复现原快照", store.snapshot()["id"] == old)
    combined = ask("BM25怎么检索；真实模型超时后为什么不能自动重试？")
    check(
        "复合问题双查询",
        sum(t["tool"] == "search_knowledge" for t in combined["trace"]) == 2,
    )
    note = store.save_note(run["id"])
    again = store.save_note(run["id"])
    check("笔记保存幂等", again["replayed"] and note["id"] == again["id"])
    check(
        "导出来源版本",
        old in store.markdown(run["id"]) and "引用来源" in store.markdown(run["id"]),
    )
    refused = ask("火星天气预报")
    check("无资料不编造", refused["result"]["decision"] == "out_of_scope")
    report = {
        "project": "InsightAgent",
        "checks_passed": len(checks),
        "checks": checks,
        "mode": "scripted_deepagents_engineering_only",
        "paid_requests": store.budget()["used"],
    }
    (path / "acceptance.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(json.dumps(report, ensure_ascii=False, indent=2))


def main():
    parser = argparse.ArgumentParser(description="InsightAgent 独立知识与笔记助手")
    sub = parser.add_subparsers(dest="command", required=True)
    from . import team_cli

    team_cli.register(sub)
    serve = sub.add_parser("serve")
    serve.add_argument("--database", default="data/insight-v3.sqlite3")
    serve.add_argument("--port", type=int, default=8782)
    serve.add_argument("--live", action="store_true")
    serve.add_argument(
        "--local-review",
        action="store_true",
        help="单人模式可按次用本机 Ollama 的 qwen3.5:4b 复核已显示的离线摘录",
    )
    serve.add_argument("--model-directory")
    serve.add_argument(
        "--input-cny-per-million", help="可选，每百万输入 token 估价，单位元"
    )
    serve.add_argument(
        "--output-cny-per-million", help="可选，每百万输出 token 估价，单位元"
    )
    prepare = sub.add_parser("prepare-model")
    prepare.add_argument("--directory", default="data/models/bge-small-zh-v1.5")
    comparison = sub.add_parser("benchmark")
    comparison.add_argument("--output", required=True)
    comparison.add_argument(
        "--rerank",
        action="store_true",
        help="附加 BM25 前十候选按 BGE 余弦分数重排的对照",
    )
    comparison.add_argument("--split", choices=["dev", "test"], default="test")
    comparison.add_argument(
        "--model-directory", default="data/models/bge-small-zh-v1.5"
    )
    demo_parser = sub.add_parser("demo")
    demo_parser.add_argument("--output", required=True)
    evaluate = sub.add_parser("evaluate")
    evaluate.add_argument("--output", required=True)
    args = parser.parse_args()
    if args.command == "team":
        team_cli.run(args)
    elif args.command == "serve":
        from .app import create_app
        from .usage import prices
        import uvicorn

        try:
            tariff = prices(args.input_cny_per_million, args.output_cny_per_million)
        except ValueError as exc:
            parser.error(str(exc))

        uvicorn.run(
            create_app(
                args.database,
                live=args.live,
                local_review=args.local_review,
                rates=tariff,
                model=os.environ.get("INSIGHT_MODEL"),
                model_directory=args.model_directory,
            ),
            host="127.0.0.1",
            port=args.port,
            log_level="warning",
        )
    elif args.command == "demo":
        demo(args.output)
    elif args.command == "prepare-model":
        from .semantic import prepare_model

        print(json.dumps(prepare_model(args.directory), ensure_ascii=False, indent=2))
    elif args.command == "benchmark":
        from .benchmark import benchmark
        from .semantic import LocalEncoder

        output = Path(args.output)
        output.mkdir(parents=True, exist_ok=False)
        result = benchmark(
            output,
            LocalEncoder(args.model_directory),
            args.split,
            compare_rerank=args.rerank,
        )
        print(
            json.dumps(
                {k: v for k, v in result.items() if k not in {"rows", "embedding"}},
                ensure_ascii=False,
                indent=2,
            )
        )
    else:
        from .evaluation import evaluate

        evaluate(args.output)


if __name__ == "__main__":
    main()
