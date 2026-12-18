from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import urlsplit
import importlib.metadata
import json
import re
import difflib
from uuid import uuid4
from fastapi import FastAPI, Query, Request, Response
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field
from starlette.middleware.trustedhost import TrustedHostMiddleware
from .agent import Investigator, Settings
from .semantic import LocalEncoder, Retriever
from .store import Problem, Store


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class ImportDocument(Input):
    id: str
    title: str
    content: str
    source: str = "local-import"


class Publish(Input):
    revision: int = Field(ge=1)
    expected_active: int | None = None


class Retire(Input):
    expected_active: int | None = None


class Session(Input):
    title: str = Field(default="新的知识任务", max_length=100)


class Run(Input):
    session_id: str
    question: str = Field(min_length=1, max_length=1200)
    provider: str = "offline"
    request_key: str = Field(min_length=8, max_length=100)
    retrieval_mode: str = "bm25"
    document_ids: list[str] = Field(default_factory=list, max_length=30)


class Search(Input):
    query: str = Field(min_length=1, max_length=500)
    mode: str = "bm25"
    document_ids: list[str] = Field(default_factory=list, max_length=30)


class Retry(Input):
    restart: bool = False


class Feedback(Input):
    verdict: str
    comment: str = Field(default="", max_length=1500)


class Evaluation(Input):
    split: str = "test"


def create_app(
    database="data/insight-v3.sqlite3", *, live=False, model=None, model_directory=None
):
    store = Store(database)
    encoder = LocalEncoder(
        model_directory or Path(database).parent / "models/bge-small-zh-v1.5"
    )
    retriever = Retriever(store, encoder)
    investigator = Investigator(store, Settings(live, model), retriever)
    pool = ThreadPoolExecutor(max_workers=2)

    @asynccontextmanager
    async def lifecycle(app):
        store.recover()
        yield
        pool.shutdown(wait=True)

    app = FastAPI(title="InsightAgent 知识与笔记工作台", lifespan=lifecycle)
    app.state.store = store
    app.state.investigator = investigator
    app.state.retriever = retriever
    evaluation_root = Path(database).parent / "evaluations"
    evaluation_root.mkdir(parents=True, exist_ok=True)
    for status_file in evaluation_root.glob("EVAL-*/status.json"):
        prior = json.loads(status_file.read_text("utf-8"))
        if prior.get("status") in {"QUEUED", "RUNNING"}:
            status_file.write_text(
                json.dumps(
                    prior | {"status": "FAILED", "error": "process_interrupted"}
                ),
                encoding="utf-8",
            )

    def evaluation_path(eid):
        if not re.fullmatch(r"EVAL-[a-zA-Z0-9_-]{1,80}", eid):
            raise Problem("invalid_evaluation_id", 422)
        directory = evaluation_root / eid
        if not (directory / "status.json").exists():
            raise Problem("evaluation_not_found", 404)
        return directory

    app.add_middleware(
        TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost", "testserver"]
    )

    @app.exception_handler(Problem)
    async def error(request, exc):
        return JSONResponse({"error": exc.code}, status_code=exc.status)

    @app.middleware("http")
    async def boundary(request, call_next):
        if request.method in {"POST", "PUT", "DELETE", "PATCH"}:
            if request.headers.get("X-Insight-Local") != "1":
                return JSONResponse(
                    {"error": "local_write_header_required"}, status_code=403
                )
            origin = request.headers.get("origin")
            if origin and origin.rstrip("/") != str(request.base_url).rstrip("/"):
                return JSONResponse(
                    {"error": "cross_origin_write_blocked"}, status_code=403
                )
        response = await call_next(request)
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; script-src 'self'; style-src 'self'; frame-ancestors 'none'; base-uri 'none'"
        )
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Cache-Control"] = "no-store"
        return response

    @app.get("/api/config")
    def config():
        return {
            "name": "InsightAgent",
            "version": "0.3.0",
            "deepagents": importlib.metadata.version("deepagents"),
            "live_enabled": live,
            "budget": store.budget(),
            "scope": "local_single_user_knowledge_only",
            "semantic_ready": retriever.ready,
            "embedding": encoder.manifest
            and {k: v for k, v in encoder.manifest.items() if k != "files"},
        }

    @app.get("/api/documents")
    def documents():
        return store.documents()

    @app.get("/api/documents/{did}")
    def document(did: str):
        return store.document(did)

    @app.get("/api/documents/{did}/revisions/{revision}/sources/{chunk_id}")
    def document_source(
        did: str,
        revision: int,
        chunk_id: str,
        start_line: int | None = Query(None, ge=1),
    ):
        return store.source_excerpt(did, revision, chunk_id, start_line)

    @app.get("/api/documents/{did}/diff")
    def diff(did: str, from_revision: int, to_revision: int):
        doc = store.document(did)
        revisions = {r["revision"]: r for r in doc["revisions"]}
        if from_revision not in revisions or to_revision not in revisions:
            raise Problem("document_revision_not_found", 404)
        lines = list(
            difflib.unified_diff(
                revisions[from_revision]["content"].splitlines(),
                revisions[to_revision]["content"].splitlines(),
                fromfile="r" + str(from_revision),
                tofile="r" + str(to_revision),
                lineterm="",
            )
        )
        return {
            "document_id": did,
            "from_revision": from_revision,
            "to_revision": to_revision,
            "diff": "\n".join(lines),
            "added_lines": sum(
                l.startswith("+") and not l.startswith("+++") for l in lines
            ),
            "removed_lines": sum(
                l.startswith("-") and not l.startswith("---") for l in lines
            ),
        }

    @app.post("/api/documents")
    def stage(data: ImportDocument):
        return store.stage(data.id, data.title, data.content, data.source)

    @app.post("/api/documents/{did}/publish")
    def publish(did: str, data: Publish):
        return store.publish(did, data.revision, data.expected_active)

    @app.post("/api/documents/{did}/retire")
    def retire(did: str, data: Retire):
        return store.retire(did, data.expected_active)

    @app.post("/api/search")
    def retrieve(data: Search):
        snapshot = store.snapshot(include_location=True)
        return retriever.retrieve(
            snapshot, data.query, data.mode, document_ids=data.document_ids
        )

    @app.post("/api/search/compare")
    def compare(data: Search):
        snapshot = store.snapshot(include_location=True)
        return {
            "snapshot_id": snapshot["id"],
            "methods": {
                mode: retriever.retrieve(
                    snapshot, data.query, mode, document_ids=data.document_ids
                )
                for mode in ["bm25", "vector", "hybrid"]
            },
        }

    @app.get("/api/evaluations")
    def evaluations():
        return [
            json.loads(p.read_text("utf-8"))
            for p in sorted(evaluation_root.glob("EVAL-*/status.json"), reverse=True)
        ][:30]

    @app.get("/api/evaluations/{eid}")
    def evaluation(eid: str):
        directory = evaluation_path(eid)
        status = json.loads((directory / "status.json").read_text("utf-8"))
        if status["status"] == "SUCCEEDED":
            status["report"] = json.loads(
                (directory / "report.json").read_text("utf-8")
            )
        return status

    @app.post("/api/evaluations")
    def evaluate(data: Evaluation):
        if data.split not in {"dev", "test"}:
            raise Problem("invalid_split", 422)
        if not retriever.ready:
            raise Problem("semantic_model_not_ready", 422)
        if sum(r["status"] in {"QUEUED", "RUNNING"} for r in evaluations()) >= 2:
            raise Problem("evaluation_capacity", 429)
        eid = "EVAL-" + uuid4().hex[:16]
        directory = evaluation_root / eid
        directory.mkdir()
        status = {"id": eid, "split": data.split, "status": "QUEUED"}

        def save_status(value):
            (directory / "status.json").write_text(json.dumps(value), encoding="utf-8")

        save_status(status)

        def work():
            save_status(status | {"status": "RUNNING"})
            try:
                from .benchmark import benchmark

                report = benchmark(directory, encoder, data.split)
                save_status(
                    status | {"status": "SUCCEEDED", "summary": report["summary"]}
                )
            except Exception as exc:
                save_status(status | {"status": "FAILED", "error": type(exc).__name__})

        pool.submit(work)
        return status

    @app.get("/api/sessions")
    def sessions():
        return store.sessions()

    @app.post("/api/sessions")
    def session(data: Session):
        return store.new_session(data.title)

    @app.get("/api/runs")
    def runs(session_id: str | None = None):
        return [
            {k: v for k, v in r.items() if k not in {"snapshot", "context"}}
            for r in store.runs(session_id)
        ]

    @app.post("/api/runs")
    def submit(data: Run):
        if data.provider == "deepseek" and not live:
            raise Problem("live_not_enabled", 403)
        if data.retrieval_mode != "bm25" and not retriever.ready:
            raise Problem("semantic_model_not_ready", 422)
        result = store.create_run(
            data.session_id,
            data.question,
            data.provider,
            data.request_key,
            data.retrieval_mode,
            data.document_ids,
        )
        if result["status"] == "QUEUED":
            pool.submit(investigator.execute, result["id"])
        return {k: v for k, v in result.items() if k != "snapshot"}

    @app.get("/api/runs/{rid}")
    def run(rid: str):
        r = store.run(rid)
        r["snapshot"] = {k: v for k, v in r["snapshot"].items() if k != "chunks"}
        return r | {
            "attempts": store.attempts(rid),
            "feedback": store.feedback(rid),
            "source_locations": store.evidence_locations(
                (r["result"] or {}).get("evidence", [])
            ),
        }

    @app.get("/api/runs/{rid}/events")
    def events(rid: str, after: int = 0):
        if after < 0:
            raise Problem("invalid_event_cursor", 422)
        return store.events(rid, after)

    @app.post("/api/runs/{rid}/cancel")
    def cancel(rid: str):
        result = store.cancel(rid)
        return {"id": rid, "status": result["status"]}

    @app.post("/api/runs/{rid}/feedback")
    def feedback(rid: str, data: Feedback):
        return store.review(rid, data.verdict, data.comment)

    @app.post("/api/runs/{rid}/retry")
    def retry(rid: str, data: Retry = Retry()):
        run = store.run(rid)
        if run["provider"] == "deepseek" and not live:
            raise Problem("live_not_enabled", 403)
        result = store.retry(rid, restart=data.restart)
        pool.submit(investigator.execute, rid)
        return {"id": rid, "status": result["status"]}

    @app.post("/api/runs/{rid}/note")
    def save(rid: str):
        return store.save_note(rid)

    @app.get("/api/runs/{rid}/export")
    def export(rid: str):
        return Response(
            store.markdown(rid),
            media_type="text/markdown",
            headers={"Content-Disposition": f'attachment; filename="{rid}.md"'},
        )

    @app.get("/api/notes")
    def notes():
        return store.notes()

    web = Path(__file__).parent / "web"
    app.mount("/static", StaticFiles(directory=web), name="static")

    @app.get("/")
    def page():
        return FileResponse(web / "index.html")

    return app
