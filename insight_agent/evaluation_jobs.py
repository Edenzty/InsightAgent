"""Single-process evaluation history, independent of the question database."""

import json
from pathlib import Path
import re
from time import sleep
from threading import BoundedSemaphore, Lock
from uuid import uuid4

from .store import Problem


class EvaluationJobs:
    def __init__(self, root: Path, pool, encoder):
        self.root, self.pool, self.encoder = root, pool, encoder
        self.root.mkdir(parents=True, exist_ok=True)
        self.slots = BoundedSemaphore(2)
        self.io = Lock()
        for path in self.root.glob("EVAL-*/status.json"):
            status = self._read(path)
            if status["status"] in {"QUEUED", "RUNNING"}:
                self._save(
                    path, status | {"status": "FAILED", "error": "process_interrupted"}
                )

    def _save(self, path, status):
        # Readers must never see partial JSON, including on Windows.
        temp = path.with_suffix(".tmp")
        with self.io:
            temp.write_text(json.dumps(status), encoding="utf-8")
            # Windows can briefly keep a handle open during replacement.
            # Retry only this file operation, never the evaluation itself.
            for delay in (0.02, 0.05, 0.1):
                try:
                    temp.replace(path)
                    return
                except PermissionError:
                    sleep(delay)
            temp.replace(path)

    def _read(self, path):
        try:
            with self.io:
                status = json.loads(path.read_text("utf-8"))
            if (
                isinstance(status, dict)
                and status.get("id") == path.parent.name
                and status.get("status") in ("QUEUED", "RUNNING", "SUCCEEDED", "FAILED")
                and status.get("split") in ("dev", "test")
            ):
                return status
        except (OSError, ValueError):
            pass
        # Preserve the original file for diagnosis, even after restarting.
        return {
            "id": path.parent.name,
            "status": "FAILED",
            "error": "status_unreadable",
        }

    def recent(self):
        files = sorted(
            self.root.glob("EVAL-*/status.json"),
            key=lambda p: p.stat().st_mtime_ns,
            reverse=True,
        )
        return [self._read(path) for path in files[:30]]

    def get(self, eid):
        if not re.fullmatch(r"EVAL-[a-zA-Z0-9_-]{1,80}", eid):
            raise Problem("invalid_evaluation_id", 422)
        path = self.root / eid / "status.json"
        if not path.is_file():
            raise Problem("evaluation_not_found", 404)
        status = self._read(path)
        if status["status"] == "SUCCEEDED":
            try:
                report = json.loads(path.with_name("report.json").read_text("utf-8"))
                if (
                    not isinstance(report, dict)
                    or report.get("split") != status["split"]
                    or not isinstance(report.get("rows"), list)
                    or not isinstance(report.get("summary"), dict)
                    or not isinstance(report.get("limitations"), list)
                ):
                    raise ValueError("invalid_report")
            except (OSError, ValueError):
                return status | {"status": "FAILED", "error": "report_unreadable"}
            status["report"] = report
        return status

    def submit(self, split):
        if split not in {"dev", "test"}:
            raise Problem("invalid_split", 422)
        if not self.encoder.ready:
            raise Problem("semantic_model_not_ready", 422)
        # The history view is limited to 30 items. Capacity must not depend on it.
        if not self.slots.acquire(blocking=False):
            raise Problem("evaluation_capacity", 429)
        try:
            eid = "EVAL-" + uuid4().hex[:16]
            path = self.root / eid / "status.json"
            path.parent.mkdir()
            status = {"id": eid, "split": split, "status": "QUEUED"}
            self._save(path, status)
            try:
                future = self.pool.submit(self._work, path, status)
            except RuntimeError as exc:
                self._save(
                    path, status | {"status": "FAILED", "error": "worker_unavailable"}
                )
                raise Problem("worker_unavailable", 503) from exc
        except Exception:
            self.slots.release()
            raise
        future.add_done_callback(lambda _: self.slots.release())
        return status

    def _work(self, path, status):
        try:
            from .benchmark import benchmark

            self._save(path, status | {"status": "RUNNING"})
            report = benchmark(path.parent, self.encoder, status["split"])
            self._save(
                path, status | {"status": "SUCCEEDED", "summary": report["summary"]}
            )
        except Exception as exc:
            failure = {"status": "FAILED", "error": type(exc).__name__}
            if isinstance(exc, OSError):
                # Expose the failing operation's file name, never a local absolute path.
                failure["errno"] = exc.errno
                if exc.filename:
                    failure["file"] = Path(exc.filename).name
            self._save(path, status | failure)
