"""Prepare clearly labelled local demo tasks, without overwriting user records."""

from pathlib import Path
import json
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from insight_agent.store import Store
from insight_agent.agent import Investigator, offline_model
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import ToolMessage

ROOT = Path(__file__).resolve().parents[1]


def main():
    runtime = ROOT / ".runtime"
    runtime.mkdir(exist_ok=True)
    marker = runtime / "review-fixtures.json"
    if marker.exists():
        print("Review fixtures already exist; user records preserved.")
        return
    store = Store(ROOT / "data/insight-v3.sqlite3")
    normal_session = store.new_session("示例：HTTP认证与证据")
    normal = store.create_run(
        normal_session["id"],
        "HTTP 401和403有什么区别？分别如何排查？",
        "offline",
        "review-v3-http-example",
    )
    Investigator(store).execute(normal["id"])
    session = store.new_session("恢复演练：检索后模拟模型超时")
    run = store.create_run(
        session["id"],
        "HTTP 401身份认证失败怎么排查？",
        "offline",
        "review-v3-recovery-demo",
    )
    delegate = offline_model(run)

    class TimeoutAfterEvidence(BaseChatModel):
        @property
        def _llm_type(self):
            return "offline-timeout-injection-demonstration"

        def bind_tools(self, tools, **kwargs):
            return self

        def _generate(self, messages, **kwargs):
            if any(
                isinstance(m, ToolMessage) and m.name == "read_evidence"
                for m in messages
            ):
                raise TimeoutError("intentional offline demonstration")
            return delegate._generate(messages, **kwargs)

    result = Investigator(store).execute(run["id"], TimeoutAfterEvidence())
    assert result["status"] == "FAILED" and len(result["trace"]) == 3
    for folder in (ROOT / "data/evaluations").glob("EVAL-*"):
        report_file = folder / "report.json"
        if report_file.exists() and not (folder / "status.json").exists():
            report = json.loads(report_file.read_text("utf-8"))
            (folder / "status.json").write_text(
                json.dumps(
                    {
                        "id": folder.name,
                        "split": report["split"],
                        "status": "SUCCEEDED",
                        "summary": report["summary"],
                    }
                ),
                encoding="utf-8",
            )
    value = {
        "normal_run": normal["id"],
        "recovery_run": run["id"],
        "recovery_session": session["id"],
        "failure_mode": "explicit_offline_timeout_injection",
        "paid_model_requests": store.budget()["used"],
    }
    marker.write_text(json.dumps(value, indent=2), encoding="utf-8")
    print(json.dumps(value))


if __name__ == "__main__":
    main()
