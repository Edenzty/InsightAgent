"""Keep shared department material and private appointment records in separate stores."""

from contextlib import contextmanager
from dataclasses import dataclass
import json
from pathlib import Path
from threading import RLock

from .agent import Investigator, Settings
from .directory import Member
from .evaluation_jobs import EvaluationJobs
from .semantic import Retriever
from .store import Problem, Store


class Department(Store):
    kind = "department"

    def __init__(self, path):
        self.lock = RLock()
        super().__init__(path)
        # A content hash misses publish -> retire between two browser polls.
        # Update a persistent marker in the same transaction as the catalog change.
        with self.connection() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS catalog_change (
                    id INTEGER PRIMARY KEY CHECK(id=1), marker TEXT NOT NULL
                );
                INSERT OR IGNORE INTO catalog_change VALUES(1,hex(randomblob(16)));
                CREATE TRIGGER IF NOT EXISTS published_catalog_changed
                AFTER UPDATE OF active_revision,retired ON documents
                WHEN OLD.active_revision IS NOT NEW.active_revision OR OLD.retired IS NOT NEW.retired
                BEGIN
                  UPDATE catalog_change SET marker=hex(randomblob(16)) WHERE id=1;
                END;
            """)


class PersonalStore(Store):
    """A team member's own runs, events, notes, checks and graph checkpoints."""

    kind = "member"

    def __init__(self, path, directory, member, library):
        self.directory = directory
        self.member = member
        self.library = library
        self.superseded = False
        super().__init__(path, seed=False)

    def snapshot(self, **kwargs):
        return self.library.snapshot(**kwargs)

    def _published_versions(self, db):
        with self.library.connection() as catalog:
            return self.library._published_versions(catalog)

    def evidence_locations(self, evidence):
        return self.library.evidence_locations(evidence)

    def _inherited_scope(self, prior_scopes):
        # Capture the exact parents chosen in the submit transaction. A later
        # sibling may finish before this job does. Never reconstruct by time.
        if None in prior_scopes:
            return None
        parents = {m["id"]: m for scope in prior_scopes for m in json.loads(scope)}
        return json.dumps(list(parents.values()))

    def _completed_scope(self, db, rid, result, trace):
        """Only narrow fully audited first-pass runs of the local scripted graph."""
        row = db.execute(
            "SELECT attempt,snapshot,visible_members,trace,context FROM runs WHERE id=?",
            (rid,),
        ).fetchone()
        if (
            not row
            or row["attempt"] != 1
            or row["visible_members"] is None
            or result.get("engine") != "deepagents_scripted"
            or result.get("resumed") is not False
            or not trace
            or result.get("model_steps") != len(trace) + 1
            or json.loads(row["trace"]) != trace
        ):
            return None
        snapshot = json.loads(row["snapshot"])
        if result.get("snapshot_id") != snapshot["id"]:
            return None
        # The context is returned even on turns that don't cite it. Include
        # transitive dependencies and *every* result delivered to a tool.
        try:
            deps = {
                (m["id"], m["revision"]) for m in json.loads(row["visible_members"])
            }
            if trace[0]["tool"] != "get_conversation_context" or trace[0]["result"][
                "history"
            ] != json.loads(row["context"]):
                return None
            searched = False
            chunks = list(result["evidence"])
            for step, entry in enumerate(trace, 1):
                if entry["status"] != "ok" or entry["step"] != step:
                    return None
                if step == 1:
                    continue
                if entry["tool"] == "search_knowledge":
                    searched = True
                    chunks.extend(entry["result"]["results"])
                    # A title or a manual review link also depends on its revision.
                    chunks.extend(entry.get("candidates", []))
                elif entry["tool"] == "read_evidence":
                    chunks.extend(entry["result"]["chunks"])
                else:
                    return None
            if not searched:
                return None
            deps.update((c["document_id"], c["revision"]) for c in chunks)
            scope = [m for m in snapshot["members"] if (m["id"], m["revision"]) in deps]
            if len(scope) != len(deps):
                return None
            return json.dumps(scope)
        except (KeyError, TypeError, ValueError):
            return None

    def _readable(self, db):
        # A pending row holds only inherited history. Until an audited completion
        # commits, and for legacy/failed/retried rows, require the entire snapshot.
        db.execute("ATTACH DATABASE ? AS catalog", (str(self.library.path),))
        scope = """CASE WHEN status='SUCCEEDED' AND visible_members IS NOT NULL
                   THEN visible_members ELSE json_extract(snapshot,'$.members') END"""
        return f"""
          json_type({scope})='array' AND NOT EXISTS (
            SELECT 1 FROM json_each({scope}) AS item
            LEFT JOIN catalog.documents AS d ON d.id=json_extract(item.value,'$.id')
            WHERE d.id IS NULL OR d.retired=1 OR d.active_revision IS NULL OR
                  d.active_revision IS NOT json_extract(item.value,'$.revision')
          )"""

    @contextmanager
    def authorized_run(self, rid):
        with self.library.lock, self.directory.current(self.member):
            self.run(rid)
            yield

    def claim_run(self, rid):
        with self.authorized_run(rid):
            return super().claim_run(rid)

    def assert_active(self, rid, attempt):
        with self.directory.current(self.member):
            super().assert_active(rid, attempt)

    def complete(self, rid, result, trace, attempt=None):
        with self.authorized_run(rid):
            super().complete(rid, result, trace, attempt)

    def retry(self, rid, restart=False):
        with self.authorized_run(rid):
            return super().retry(rid, restart)


@dataclass
class Workspace:
    store: Store
    library: Store
    investigator: Investigator
    retriever: Retriever
    jobs: EvaluationJobs
    member: Member | None = None

    @property
    def editor(self):
        return self.member is None or self.member.editor

    @contextmanager
    def edit_documents(self):
        if not self.editor:
            raise Problem("editor_required", 403)
        if not self.member:
            yield self.library
            return
        with self.library.lock, self.store.directory.current(self.member):
            yield self.library

    def catalog_version(self):
        with self.library.connection() as db:
            return db.execute(
                "SELECT marker FROM catalog_change WHERE id=1"
            ).fetchone()[0]

    def documents(self):
        return self.library.documents(published_only=not self.editor)

    def document(self, did):
        doc = self.library.document(did)
        if self.editor:
            return doc
        if doc["retired"] or doc["active_revision"] is None:
            raise Problem("document_not_found", 404)
        return doc | {
            "revisions": [
                r for r in doc["revisions"] if r["revision"] == doc["active_revision"]
            ]
        }

    def source(self, did, revision, chunk_id, start_line):
        if not self.editor and self.document(did)["active_revision"] != revision:
            raise Problem("source_excerpt_not_found", 404)
        return self.library.source_excerpt(did, revision, chunk_id, start_line)

    def execute(self, rid):
        # A queued job can lose permission before it is claimed or between steps.
        try:
            self.investigator.execute(rid)
        except Problem as exc:
            if not self.member or exc.code not in {
                "membership_changed",
                "directory_unavailable",
                "run_not_found",
            }:
                raise
            with self.library.lock:
                # A new login after key rotation may already have resumed this run.
                if self.store.superseded:
                    return
                try:
                    self.store.cancel(rid)
                except Problem as cancelled:
                    if cancelled.code not in {"run_not_found", "run_not_cancellable"}:
                        raise


class Team:
    """One process per team root. Workers only receive an already-bound workspace."""

    def __init__(self, directory, pool, encoder):
        self.directory = directory
        self.pool = pool
        self.encoder = encoder
        self.libraries = {}
        self.spaces = {}
        self.lock = RLock()

    def workspace(self, member):
        with self.lock, self.directory.current(member):
            previous = self.spaces.get(member.workspace)
            if previous and previous.member == member:
                return previous
            if member.department not in self.libraries:
                path = (
                    self.directory.root
                    / "departments"
                    / ("dept-" + member.department)
                    / "manuals.sqlite3"
                )
                self.libraries[member.department] = Department(path)
            library = self.libraries[member.department]
            root = self.directory.root / "private" / member.workspace
            store = PersonalStore(
                root / "work.sqlite3", self.directory, member, library
            )
            with library.lock:
                if previous:
                    previous.store.superseded = True
                store.recover()
            retriever = Retriever(store, self.encoder)
            workspace = Workspace(
                store,
                library,
                Investigator(store, Settings(), retriever),
                retriever,
                previous.jobs
                if previous
                else EvaluationJobs(root / "evaluations", self.pool, self.encoder),
                member,
            )
            self.spaces[member.workspace] = workspace
            return workspace


def personal_workspace(database, settings, pool, encoder):
    store = Store(database)
    retriever = Retriever(store, encoder)
    return Workspace(
        store,
        store,
        Investigator(store, settings, retriever),
        retriever,
        EvaluationJobs(Path(database).parent / "evaluations", pool, encoder),
    )
