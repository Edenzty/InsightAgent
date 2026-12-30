import asyncio
from typing import Annotated, Literal
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
from pathlib import Path
from threading import Lock
import importlib.metadata
import difflib
from fastapi import Depends, FastAPI, Query, Request, Response
from starlette.concurrency import run_in_threadpool
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field
from starlette.middleware.trustedhost import TrustedHostMiddleware
from .citations import citation_checks
from .agent import Settings
from .insights import CATEGORIES, matching_tasks, reason, summarize_tasks
from . import __version__
from .semantic import LocalEncoder
from .store import Problem
from .team import Team, Workspace, personal_workspace
from .directory import Directory, TTL_SECONDS


def _bearer(request):
    values = request.headers.getlist("authorization")
    if len(values) != 1 or not values[0].startswith("Bearer "):
        raise Problem("sign_in_required", 401)
    return values[0][7:]


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class ImportDocument(Input):
    id: str
    title: str
    content: str
    source: str = "local-import"
    expected_latest: int | None = Field(default=None, ge=0)


class PublicationState(Input):
    expected_active: int | None = None
    expected_publication: int | None = Field(default=None, ge=0, le=2**63 - 1)


class Publish(PublicationState):
    revision: int = Field(ge=1, le=2**63 - 1)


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


class Adoption(Input):
    choice: Literal["used", "edited", "unused", "clear"]


class AnalyticsQuery(BaseModel):
    model_config = ConfigDict(extra="forbid")
    days: int = 7
    provider: Literal["all", "offline", "deepseek"] = "all"


class TaskQuery(AnalyticsQuery):
    group: str
    key: str
    offset: int = Field(default=0, ge=0)


class Feedback(Input):
    verdict: str
    comment: str = Field(default="", max_length=1500)


class Evaluation(Input):
    split: str = "test"


def create_app(
    database="data/insight-v3.sqlite3",
    *,
    live=False,
    local_review=False,
    model=None,
    model_directory=None,
    rates=None,
    team_root=None,
):
    if team_root is not None and local_review:
        raise ValueError("Local excerpt review is available in personal mode only")
    if team_root is not None and live:
        raise ValueError("Team mode only supports offline processing")
    if local_review:
        from . import local_review as reviewer

        review_lock = Lock()
    directory = Directory(team_root) if team_root is not None else None
    if directory:
        directory.accounts()  # Missing or unreadable registries must not start an open service.
    encoder = LocalEncoder(
        model_directory or Path(database).parent / "models/bge-small-zh-v1.5"
    )
    pool = ThreadPoolExecutor(max_workers=2)
    team = Team(directory, pool, encoder) if directory else None
    local = (
        None
        if team
        else personal_workspace(database, Settings(live, model, rates), pool, encoder)
    )
    gates = {}

    @asynccontextmanager
    async def lifecycle(app):
        if local:
            local.store.recover()
        try:
            yield
        finally:
            pool.shutdown(wait=True)

    app = FastAPI(title="InsightAgent 知识与笔记工作台", lifespan=lifecycle)
    app.state.team = team
    if local:
        app.state.store = local.store
        app.state.investigator = local.investigator
        app.state.retriever = local.retriever

    async def access(request: Request):
        if local:
            yield local
            return
        token = _bearer(request)
        member = await run_in_threadpool(directory.resolve, token)
        # Serialize API operations in a department while selecting and using the
        # current revisions. A queued model job rechecks separately at each step.
        async with gates.setdefault(member.department, asyncio.Lock()):
            if await run_in_threadpool(directory.resolve, token) != member:
                raise Problem("sign_in_required", 401)
            space = await run_in_threadpool(team.workspace, member)
            if "rid" in request.path_params:
                await run_in_threadpool(space.store.run, request.path_params["rid"])
            yield space
            if await run_in_threadpool(directory.resolve, token) != member:
                raise Problem("sign_in_required", 401)

    Current = Annotated[Workspace, Depends(access, scope="function")]
    if directory:

        @app.post("/api/auth/login")
        def login(request: Request):
            return {
                "token": directory.login(_bearer(request)),
                "expires_in": TTL_SECONDS,
            }

        @app.post("/api/auth/logout")
        def logout(request: Request):
            directory.logout(_bearer(request))
            return {"signed_out": True}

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
    def config(space: Current):
        return {
            "name": "InsightAgent",
            "version": __version__,
            "deepagents": importlib.metadata.version("deepagents"),
            "live_enabled": live,
            "budget": space.store.budget(),
            "scope": "team" if space.member else "local_single_user_knowledge_only",
            "account": space.member.public() if space.member else None,
            "catalog": space.catalog_version() if space.member else None,
            "semantic_ready": space.retriever.ready,
            "embedding": encoder.manifest
            and {k: v for k, v in encoder.manifest.items() if k != "files"},
        }

    @app.get("/api/documents")
    def documents(space: Current):
        return space.documents()

    @app.get("/api/documents/{did}")
    def document(space: Current, did: str):
        return space.document(did)

    @app.get("/api/documents/{did}/revisions/{revision}")
    def document_revision(space: Current, did: str, revision: int):
        return space.library.read_revision(
            did, revision, published_only=not space.editor
        )

    @app.get("/api/documents/{did}/revisions/{revision}/sources/{chunk_id}")
    def document_source(
        space: Current,
        did: str,
        revision: int,
        chunk_id: str,
        start_line: int | None = Query(None, ge=1),
    ):
        return space.source(did, revision, chunk_id, start_line)

    @app.get("/api/documents/{did}/diff")
    def diff(space: Current, did: str, from_revision: int, to_revision: int):
        revisions = {
            rev: space.library.read_revision(did, rev, published_only=not space.editor)
            for rev in {from_revision, to_revision}
        }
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
            "added_lines": sum(line.startswith("+") for line in lines[2:]),
            "removed_lines": sum(line.startswith("-") for line in lines[2:]),
        }

    @app.post("/api/documents")
    def stage(space: Current, data: ImportDocument):
        with space.edit_documents() as library:
            return library.stage(
                data.id,
                data.title,
                data.content,
                data.source,
                expected_latest=data.expected_latest,
            )

    @app.get("/api/documents/{did}/publications")
    def publications(
        space: Current, did: str, before: int | None = Query(None, ge=1, le=2**63 - 1)
    ):
        if not space.editor:
            raise Problem("editor_required", 403)
        return space.library.publications(did, before=before)

    @app.post("/api/documents/{did}/publish")
    def publish(space: Current, did: str, data: Publish):
        with space.edit_documents() as library:
            return library.publish(
                did,
                data.revision,
                data.expected_active,
                expected_publication=data.expected_publication,
            )

    @app.post("/api/documents/{did}/retire")
    def retire(space: Current, did: str, data: PublicationState):
        with space.edit_documents() as library:
            return library.retire(
                did,
                data.expected_active,
                expected_publication=data.expected_publication,
            )

    @app.post("/api/search")
    def retrieve(space: Current, data: Search):
        snapshot = space.store.snapshot(
            include_location=True, document_ids=data.document_ids
        )
        return space.retriever.retrieve(snapshot, data.query, data.mode)

    @app.post("/api/search/compare")
    def compare(space: Current, data: Search):
        snapshot = space.store.snapshot(
            include_location=True, document_ids=data.document_ids
        )
        return {
            "snapshot_id": snapshot["id"],
            "methods": {
                mode: space.retriever.retrieve(snapshot, data.query, mode)
                for mode in ["bm25", "vector", "hybrid"]
            },
        }

    @app.get("/api/evaluations")
    def evaluations(space: Current):
        return space.jobs.recent()

    @app.get("/api/evaluations/{eid}")
    def evaluation(space: Current, eid: str):
        return space.jobs.get(eid)

    @app.post("/api/evaluations")
    def evaluate(space: Current, data: Evaluation):
        return space.jobs.submit(data.split)

    @app.get("/api/sessions")
    def sessions(space: Current):
        return space.store.sessions()

    @app.post("/api/sessions")
    def session(space: Current, data: Session):
        return space.store.new_session(data.title)

    @app.get("/api/analytics")
    def analytics(space: Current, filters: Annotated[AnalyticsQuery, Query()]):
        if filters.days not in {7, 30}:
            raise Problem("invalid_window", 422)
        return summarize_tasks(space.store, filters.days, filters.provider)

    @app.get("/api/analytics/tasks")
    def analytics_tasks(space: Current, filters: Annotated[TaskQuery, Query()]):
        if filters.days not in {7, 30}:
            raise Problem("invalid_window", 422)
        if (filters.group, filters.key) != (
            "attention",
            "problems",
        ) and filters.key not in CATEGORIES.get(filters.group, ()):
            raise Problem("invalid_category", 422)
        return matching_tasks(space.store, **filters.model_dump())

    @app.get("/api/issues")
    def issues(space: Current):
        return space.store.issues()

    @app.get("/api/runs")
    def runs(space: Current, session_id: str | None = None):
        return [
            {k: v for k, v in r.items() if k not in {"snapshot", "context"}}
            for r in space.store.runs(session_id)
        ]

    @app.post("/api/runs")
    def submit(space: Current, data: Run):
        if data.provider == "deepseek" and not live:
            raise Problem("live_not_enabled", 403)
        if data.retrieval_mode != "bm25" and not space.retriever.ready:
            raise Problem("semantic_model_not_ready", 422)
        result = space.store.create_run(
            data.session_id,
            data.question,
            data.provider,
            data.request_key,
            data.retrieval_mode,
            data.document_ids,
        )
        if result["status"] == "QUEUED":
            pool.submit(space.execute, result["id"])
        return {k: v for k, v in result.items() if k != "snapshot"}

    @app.get("/api/runs/{rid}")
    def run(space: Current, rid: str):
        r = space.store.run(rid)
        result = r["result"] or {}
        r["snapshot"] = {k: v for k, v in r["snapshot"].items() if k != "chunks"}
        alerts = space.store.source_alerts(r["result"])
        return r | {
            "attempts": space.store.attempts(rid),
            "usage": space.store.usage(rid),
            "feedback": space.store.feedback(rid),
            "adoption": space.store.adoption(rid),
            "past_feedback": space.store.past_feedback(rid),
            "source_alerts": alerts,
            "local_review_available": local_review
            and not alerts
            and reviewer.eligible(r),
            "citation_checks": citation_checks(r["result"]),
            "offline_reason": reason(result.get("engine"), result.get("summary"))
            if result.get("decision") in {"needs_info", "out_of_scope"}
            else None,
            "source_locations": space.store.evidence_locations(
                (r["result"] or {}).get("evidence", [])
            ),
        }

    if local_review:

        @app.post("/api/runs/{rid}/local-review")
        def local_excerpt_review(space: Current, rid: str):
            if not review_lock.acquire(blocking=False):
                raise Problem("review_busy", 409)
            try:
                saved = space.store.run(rid)
                if space.store.source_alerts(saved["result"]):
                    raise Problem("review_not_available", 409)
                reading = reviewer.review(saved)
                if space.store.source_alerts(saved["result"]):
                    raise Problem("review_not_available", 409)
                return reading
            finally:
                review_lock.release()

    @app.get("/api/runs/{rid}/events")
    def events(space: Current, rid: str, after: int = 0):
        if after < 0:
            raise Problem("invalid_event_cursor", 422)
        return space.store.events(rid, after)

    @app.post("/api/runs/{rid}/cancel")
    def cancel(space: Current, rid: str):
        result = space.store.cancel(rid)
        return {"id": rid, "status": result["status"]}

    @app.post("/api/runs/{rid}/adoption")
    def adoption(space: Current, rid: str, data: Adoption):
        return {"choice": space.store.set_adoption(rid, data.choice)}

    @app.post("/api/runs/{rid}/feedback")
    def feedback(space: Current, rid: str, data: Feedback):
        return space.store.review(rid, data.verdict, data.comment)

    @app.post("/api/runs/{rid}/retry")
    def retry(space: Current, rid: str, data: Retry = Retry()):
        run = space.store.run(rid)
        if run["provider"] == "deepseek" and not live:
            raise Problem("live_not_enabled", 403)
        result = space.store.retry(rid, restart=data.restart)
        pool.submit(space.execute, rid)
        return {"id": rid, "status": result["status"]}

    @app.post("/api/runs/{rid}/note")
    def save(space: Current, rid: str):
        return space.store.save_note(rid)

    @app.get("/api/runs/{rid}/export")
    def export(space: Current, rid: str):
        return Response(
            space.store.markdown(rid),
            media_type="text/markdown",
            headers={"Content-Disposition": f'attachment; filename="{rid}.md"'},
        )

    @app.get("/api/notes")
    def notes(space: Current):
        return space.store.notes()

    web = Path(__file__).parent / "web"
    app.mount("/static", StaticFiles(directory=web), name="static")

    @app.get("/")
    def page():
        return FileResponse(web / "index.html")

    return app
