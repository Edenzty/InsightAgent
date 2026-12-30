from concurrent.futures import ThreadPoolExecutor
import json
import os
from threading import Event
from types import SimpleNamespace

from fastapi.testclient import TestClient
import pytest

from insight_agent.app import create_app
from insight_agent.evaluation_jobs import EvaluationJobs
from insight_agent.store import Problem


def record(root, name, status):
    path = root / name / "status.json"
    path.parent.mkdir(parents=True)
    path.write_text(
        json.dumps({"id": name, "split": "test", "status": status}), encoding="utf8"
    )
    return path


def test_interrupted_and_broken_reports_are_isolated_and_preserved(tmp_path):
    root = tmp_path / "evaluations"
    record(root, "EVAL-good", "RUNNING")
    broken = record(root, "EVAL-cut", "RUNNING")
    broken.write_bytes(b'{"id":')
    record(root, "EVAL-missing", "SUCCEEDED")
    record(root, "EVAL-empty", "SUCCEEDED").with_name("report.json").write_text("{}")
    with TestClient(create_app(tmp_path / "local.db")) as client:
        assert client.get("/api/config").status_code == 200
        base = "/api/evaluations"
        assert len(client.get(base).json()) == 4
        assert client.get(base + "/EVAL-good").json()["error"] == "process_interrupted"
        assert client.get(base + "/EVAL-cut").json()["error"] == "status_unreadable"
        for name in ["missing", "empty"]:
            status = client.get(base + "/EVAL-" + name).json()
            assert (
                status["status"] == "FAILED" and status["error"] == "report_unreadable"
            )
        assert client.get(base + "/EVAL-unknown").status_code == 404
        assert client.get(base + "/bad-id").status_code == 422
    assert broken.read_bytes() == b'{"id":'


def test_history_uses_update_time_instead_of_random_id(tmp_path):
    for i in range(31):
        path = record(tmp_path, f"EVAL-{30 - i:02}", "FAILED")
        os.utime(path, (1700000000 + i, 1700000000 + i))
    jobs = EvaluationJobs(tmp_path, None, None)
    history = jobs.recent()
    assert len(history) == 30 and history[0]["id"] == "EVAL-00"
    assert not any(row["id"] == "EVAL-30" for row in history)


def test_capacity_counts_queued_jobs_and_recovers_after_failure(tmp_path, monkeypatch):
    release = Event()

    def blocked(*_):
        release.wait(timeout=10)
        raise ValueError("synthetic")

    monkeypatch.setattr("insight_agent.benchmark.benchmark", blocked)
    with ThreadPoolExecutor(max_workers=1) as pool:
        jobs = EvaluationJobs(tmp_path, pool, SimpleNamespace(ready=True))
        try:
            a = jobs.submit("dev")
            b = jobs.submit("test")
            monkeypatch.setattr(jobs, "recent", lambda: [])
            with pytest.raises(Problem, match="evaluation_capacity") as blocked_job:
                jobs.submit("dev")
            assert blocked_job.value.status == 429
        finally:
            release.set()
        pool.submit(lambda: None).result(timeout=10)
        for job in [a, b]:
            assert jobs.get(job["id"])["error"] == "ValueError"
        assert jobs.submit("test")["status"] == "QUEUED"
    for _ in range(3):
        with pytest.raises(Problem, match="worker_unavailable"):
            jobs.submit("dev")


def test_transient_status_file_lock_retries_only_the_replace(tmp_path, monkeypatch):
    path = record(tmp_path, "EVAL-retry", "FAILED")
    original = type(path).replace
    calls = []

    def locked_once(temp, target):
        calls.append(target)
        if len(calls) == 1:
            assert json.loads(path.read_text("utf8"))["status"] == "FAILED"
            raise PermissionError("simulated brief lock")
        return original(temp, target)

    jobs = EvaluationJobs(tmp_path, None, None)
    monkeypatch.setattr(type(path), "replace", locked_once)
    jobs._save(path, {"id": path.parent.name, "split": "dev", "status": "RUNNING"})
    assert calls == [path, path]
    assert jobs.get(path.parent.name)["status"] == "RUNNING"
    assert not path.with_suffix(".tmp").exists()
