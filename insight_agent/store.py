from contextlib import contextmanager
from datetime import datetime, timezone
from hashlib import sha256
import json
from pathlib import Path
import re
import sqlite3
from uuid import uuid4

from .citations import citation_checks
from .retrieval import split_document
from .usage import summarize


class Problem(ValueError):
    def __init__(self, code, status=409):
        super().__init__(code)
        self.code, self.status = code, status


def stamp():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def digest(value):
    return sha256(
        json.dumps(value, sort_keys=True, ensure_ascii=False).encode()
    ).hexdigest()


class Store:
    kind = "personal"

    def __init__(self, path, seed=True):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.connection() as db:
            tables = {
                r[0]
                for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")
            }
            if "insight_workspace" in tables:
                kind = db.execute("SELECT kind FROM insight_workspace").fetchone()
                if not kind or kind[0] != self.kind:
                    raise Problem("workspace_kind_mismatch", 403)
            elif self.kind != "personal":
                if tables:
                    raise Problem("workspace_kind_mismatch", 403)
                db.execute("CREATE TABLE insight_workspace(kind TEXT NOT NULL)")
                db.execute("INSERT INTO insight_workspace VALUES(?)", (self.kind,))
                db.commit()
            db.executescript("""
              PRAGMA journal_mode=WAL;
              CREATE TABLE IF NOT EXISTS documents(id TEXT PRIMARY KEY,title TEXT NOT NULL,active_revision INTEGER,retired INTEGER NOT NULL DEFAULT 0);
              CREATE TABLE IF NOT EXISTS publication_events(
                document_id TEXT NOT NULL REFERENCES documents(id),
                version INTEGER NOT NULL,
                action TEXT NOT NULL,
                before_revision INTEGER,
                after_revision INTEGER,
                changed_at TEXT NOT NULL,
                PRIMARY KEY(document_id,version)
              );
              CREATE TRIGGER IF NOT EXISTS remember_publication
              AFTER UPDATE OF active_revision,retired ON documents
              WHEN OLD.active_revision IS NOT NEW.active_revision OR OLD.retired IS NOT NEW.retired
              BEGIN
                INSERT INTO publication_events(
                  document_id,version,action,before_revision,after_revision,changed_at
                )
                SELECT NEW.id,COALESCE(MAX(version),0)+1,
                  CASE WHEN NEW.retired THEN 'retire'
                       WHEN OLD.retired THEN 'restore'
                       WHEN NEW.active_revision < OLD.active_revision THEN 'rollback'
                       ELSE 'publish' END,
                  CASE WHEN NOT OLD.retired THEN OLD.active_revision END,
                  CASE WHEN NOT NEW.retired THEN NEW.active_revision END,
                  strftime('%Y-%m-%dT%H:%M:%S+00:00','now')
                FROM publication_events WHERE document_id=NEW.id;
              END;
              CREATE TABLE IF NOT EXISTS revisions(document_id TEXT,revision INTEGER,title TEXT,source TEXT,content TEXT,content_hash TEXT,created_at TEXT,PRIMARY KEY(document_id,revision));
              CREATE TABLE IF NOT EXISTS sessions(id TEXT PRIMARY KEY,title TEXT,created_at TEXT);
              CREATE TABLE IF NOT EXISTS runs(id TEXT PRIMARY KEY,session_id TEXT,question TEXT,provider TEXT,status TEXT,request_key TEXT UNIQUE,body_hash TEXT,snapshot TEXT,context TEXT,result TEXT,trace TEXT,error TEXT,created_at TEXT,updated_at TEXT);
              CREATE TABLE IF NOT EXISTS notes(id TEXT PRIMARY KEY,run_id TEXT UNIQUE,title TEXT,markdown TEXT,created_at TEXT);
              CREATE TABLE IF NOT EXISTS model_attempts(id TEXT PRIMARY KEY,run_id TEXT,created_at TEXT);
              CREATE TABLE IF NOT EXISTS run_attempts(run_id TEXT,attempt INTEGER,started_at TEXT,ended_at TEXT,status TEXT,error TEXT,PRIMARY KEY(run_id,attempt));
              CREATE TABLE IF NOT EXISTS run_events(sequence INTEGER PRIMARY KEY AUTOINCREMENT,run_id TEXT,attempt INTEGER,kind TEXT,payload TEXT,created_at TEXT);
              CREATE TABLE IF NOT EXISTS past_feedback(sequence INTEGER PRIMARY KEY AUTOINCREMENT,run_id TEXT,result_hash TEXT,verdict TEXT,comment TEXT,created_at TEXT);
              CREATE INDEX IF NOT EXISTS past_feedback_by_run ON past_feedback(run_id,sequence);
              CREATE TABLE IF NOT EXISTS adoption(
                run_id TEXT PRIMARY KEY REFERENCES runs(id),
                choice TEXT NOT NULL CHECK(choice IN ('used','edited','unused')),
                updated_at TEXT NOT NULL
              );
              CREATE TABLE IF NOT EXISTS feedback(run_id TEXT PRIMARY KEY,result_hash TEXT,verdict TEXT,comment TEXT,created_at TEXT);
            """)
            existing = {r[1] for r in db.execute("PRAGMA table_info(runs)")}
            for name, definition in [
                ("retrieval_mode", "TEXT NOT NULL DEFAULT 'bm25'"),
                ("attempt", "INTEGER NOT NULL DEFAULT 0"),
                ("graph_generation", "INTEGER NOT NULL DEFAULT 0"),
                ("visible_members", "TEXT"),
            ]:
                if name not in existing:
                    db.execute(f"ALTER TABLE runs ADD COLUMN {name} {definition}")
        if seed:
            for file in sorted((Path(__file__).parent / "seed").glob("*.md")):
                with self.connection() as db:
                    present = db.execute(
                        "SELECT 1 FROM documents WHERE id=?", (file.stem,)
                    ).fetchone()
                if not present:
                    content = file.read_text(encoding="utf-8")
                    self.stage(
                        file.stem,
                        content.splitlines()[0].lstrip("# "),
                        content,
                        "authored-demo:" + file.name,
                    )
                    self.publish(file.stem, 1, None)

    @contextmanager
    def connection(self, write=False):
        db = sqlite3.connect(self.path, timeout=20)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        try:
            if write:
                db.execute("BEGIN IMMEDIATE")
            yield db
            db.commit()
        except BaseException:
            db.rollback()
            raise
        finally:
            db.close()

    def stage(
        self, did, title, content, source="local-import", *, expected_latest=None
    ):
        if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}", did):
            raise Problem("invalid_document_id", 422)
        if (
            not title.strip()
            or len(title) > 120
            or not content.strip()
            or len(content) > 100000
            or len(source) > 300
        ):
            raise Problem("invalid_document_content", 422)
        with self.connection(True) as db:
            if (
                db.execute("SELECT COUNT(*) FROM documents").fetchone()[0] >= 100
                and not db.execute(
                    "SELECT 1 FROM documents WHERE id=?", (did,)
                ).fetchone()
            ):
                raise Problem("document_limit", 422)
            db.execute(
                "INSERT OR IGNORE INTO documents(id,title) VALUES(?,?)", (did, title)
            )
            latest = db.execute(
                "SELECT * FROM revisions WHERE document_id=? ORDER BY revision DESC LIMIT 1",
                (did,),
            ).fetchone()
            hashed = digest({"title": title, "content": content, "source": source})
            current = latest["revision"] if latest else 0
            # A retry of the latest save is harmless even with its old base number.
            if expected_latest is not None and expected_latest != current:
                if (
                    expected_latest > current
                    or not latest
                    or latest["content_hash"] != hashed
                ):
                    raise Problem("latest_revision_changed")
            if latest and latest["content_hash"] == hashed:
                return {
                    "document_id": did,
                    "revision": latest["revision"],
                    "unchanged": True,
                }
            rev = current + 1
            db.execute(
                "INSERT INTO revisions VALUES(?,?,?,?,?,?,?)",
                (did, rev, title, source, content, hashed, stamp()),
            )
            return {
                "document_id": did,
                "revision": rev,
                "unchanged": False,
                "preview": [
                    chunk | {"source": source}
                    for chunk in split_document(
                        did, rev, title, content, include_location=True
                    )
                ],
            }

    @staticmethod
    def _check_publication(db, doc, expected_active, expected_publication):
        if expected_publication is not None:
            head = db.execute(
                "SELECT COALESCE(MAX(version),0) FROM publication_events WHERE document_id=?",
                (doc["id"],),
            ).fetchone()[0]
            if head != expected_publication:
                raise Problem("publication_changed")
        if doc["active_revision"] != expected_active:
            raise Problem("active_revision_changed")

    def publications(self, did, before=None):
        """A per-manual history from the first observed state change, newest first."""
        with self.connection() as db:
            if not db.execute("SELECT 1 FROM documents WHERE id=?", (did,)).fetchone():
                raise Problem("document_not_found", 404)
            rows = db.execute(
                """
                SELECT version, action, before_revision, after_revision, changed_at
                FROM publication_events WHERE document_id=? AND version<?
                ORDER BY version DESC LIMIT 21
                """,
                (did, before if before is not None else 2**63 - 1),
            ).fetchall()
            return {
                "items": [dict(row) for row in rows[:20]],
                "next_before": rows[19]["version"] if len(rows) > 20 else None,
            }

    def publish(self, did, revision, expected_active, *, expected_publication=None):
        with self.connection(True) as db:
            doc = db.execute("SELECT * FROM documents WHERE id=?", (did,)).fetchone()
            row = db.execute(
                "SELECT * FROM revisions WHERE document_id=? AND revision=?",
                (did, revision),
            ).fetchone()
            if not doc or not row:
                raise Problem("document_revision_not_found", 404)
            self._check_publication(db, doc, expected_active, expected_publication)
            db.execute(
                "UPDATE documents SET active_revision=?,title=?,retired=0 WHERE id=?",
                (revision, row["title"], did),
            )
        return self.document(did)

    def retire(self, did, expected_active, *, expected_publication=None):
        with self.connection(True) as db:
            row = db.execute("SELECT * FROM documents WHERE id=?", (did,)).fetchone()
            if not row:
                raise Problem("document_not_found", 404)
            self._check_publication(db, row, expected_active, expected_publication)
            db.execute("UPDATE documents SET retired=1 WHERE id=?", (did,))
        return self.document(did)

    def document(self, did):
        with self.connection() as db:
            row = db.execute("SELECT * FROM documents WHERE id=?", (did,)).fetchone()
            if not row:
                raise Problem("document_not_found", 404)
            return dict(row) | {
                "revisions": [
                    dict(r)
                    for r in db.execute(
                        "SELECT * FROM revisions WHERE document_id=? ORDER BY revision DESC",
                        (did,),
                    )
                ]
            }

    def read_revision(self, did, revision, *, published_only):
        """Fetch the requested body and its visible head from one database snapshot."""
        if not 1 <= revision <= 2**63 - 1:
            raise Problem("document_revision_not_found", 404)
        with self.connection() as db:
            row = db.execute(
                """
                SELECT r.document_id, r.revision, r.title, r.source, r.content, r.created_at,
                    CASE WHEN :published THEN d.active_revision ELSE
                        (SELECT MAX(revision) FROM revisions WHERE document_id=r.document_id)
                    END AS latest_revision,
                    CASE WHEN NOT :published THEN COALESCE(
                        (SELECT MAX(version) FROM publication_events WHERE document_id=d.id), 0)
                    END AS publication_version
                FROM revisions r JOIN documents d ON d.id=r.document_id
                WHERE r.document_id=:did AND r.revision=:rev
                AND (NOT :published OR (d.retired=0 AND d.active_revision=r.revision))
                """,
                {"published": published_only, "did": did, "rev": revision},
            ).fetchone()
            if row is None:
                raise Problem("document_revision_not_found", 404)
            entry = dict(row)
            if published_only:
                del entry["publication_version"]
            return entry

    def documents(self, *, published_only=False):
        with self.connection() as db:
            if published_only:
                query = """
                    SELECT id, title, active_revision, retired, active_revision AS latest_revision
                    FROM documents WHERE retired=0 AND active_revision IS NOT NULL ORDER BY id
                """
            else:
                query = """
                    SELECT d.*, r.revision AS latest_revision, r.title AS latest_title,
                        COALESCE((SELECT MAX(version) FROM publication_events
                                  WHERE document_id=d.id),0) AS publication_version
                    FROM documents d JOIN revisions r ON r.document_id=d.id AND
                       r.revision=(SELECT MAX(revision) FROM revisions WHERE document_id=d.id)
                    ORDER BY d.id
                """
            return [dict(row) for row in db.execute(query)]

    @staticmethod
    def _revision(db, did, revision):
        return db.execute(
            "SELECT * FROM revisions WHERE document_id=? AND revision=?",
            (did, revision),
        ).fetchone()

    @staticmethod
    def _revision_locations(revision):
        if revision is None:
            return {}
        chunks = split_document(
            revision["document_id"],
            revision["revision"],
            revision["title"],
            revision["content"],
            include_location=True,
        )
        locations = {}
        for chunk in chunks:
            locations.setdefault(chunk["chunk_id"], []).append(chunk["location"])
        return locations

    def source_excerpt(self, did, revision, chunk_id, start_line=None):
        with self.connection() as db:
            row = self._revision(db, did, revision)
        matches = self._revision_locations(row).get(chunk_id, [])
        if start_line is not None:
            matches = [item for item in matches if item["start_line"] == start_line]
        if not matches:
            raise Problem("source_excerpt_not_found", 404)
        if len(matches) > 1:
            raise Problem("source_location_ambiguous", 409)
        location = matches[0]
        lines = row["content"].splitlines()
        first_line = max(1, location["start_line"] - 2)
        last_line = location["end_line"] + 2
        return {
            "location": location,
            "first_line": first_line,
            "lines": lines[first_line - 1 : last_line],
        }

    def evidence_locations(self, evidence):
        """Resolve display locations without rewriting saved results or their review hashes."""
        if not evidence:
            return {}
        by_revision, locations = {}, {}
        with self.connection() as db:
            for chunk in evidence:
                key = chunk["document_id"], chunk["revision"]
                if key not in by_revision:
                    by_revision[key] = self._revision_locations(
                        self._revision(db, *key)
                    )
                chunk_id = chunk["chunk_id"]
                matches = by_revision[key].get(chunk_id, [])
                if len(matches) == 1:
                    locations[chunk_id] = matches[0]
        return locations

    def snapshot(self, *, include_location=False, document_ids=None):
        with self.connection() as db:
            rows = db.execute(
                "SELECT r.* FROM revisions r JOIN documents d ON d.id=r.document_id AND d.active_revision=r.revision WHERE d.retired=0 ORDER BY r.document_id"
            ).fetchall()
            selected = set(document_ids or ())
            members = [
                dict(r) for r in rows if not selected or r["document_id"] in selected
            ]
            if selected and len(members) != len(selected):
                raise Problem("document_scope_not_published", 422)
            chunks = [
                c | {"source": r["source"]}
                for r in members
                for c in split_document(
                    r["document_id"],
                    r["revision"],
                    r["title"],
                    r["content"],
                    include_location=include_location,
                )
            ]
            if len(chunks) > 3000:
                raise Problem("knowledge_chunk_limit", 422)
            identities = [
                {
                    "id": r["document_id"],
                    "revision": r["revision"],
                    "content_hash": r["content_hash"],
                }
                for r in members
            ]
            return {
                "id": "S-" + digest(identities)[:20],
                "members": [
                    {"id": r["document_id"], "revision": r["revision"]} for r in members
                ],
                "chunks": chunks,
            }

    def new_session(self, title="新的知识任务"):
        sid = "SES-" + uuid4().hex[:12]
        with self.connection(True) as db:
            db.execute(
                "INSERT INTO sessions VALUES(?,?,?)", (sid, title[:100], stamp())
            )
        return {"id": sid, "title": title[:100]}

    def sessions(self):
        with self.connection() as db:
            return [
                dict(x)
                for x in db.execute("SELECT * FROM sessions ORDER BY created_at DESC")
            ]

    def create_run(
        self,
        sid,
        question,
        provider,
        request_key,
        retrieval_mode="bm25",
        document_ids=None,
    ):
        if (
            provider not in {"offline", "deepseek"}
            or not question.strip()
            or len(question) > 1200
            or not 8 <= len(request_key) <= 100
        ):
            raise Problem("invalid_run_request", 422)
        if retrieval_mode not in {"bm25", "vector", "hybrid"}:
            raise Problem("invalid_retrieval_mode", 422)
        document_ids = sorted(set(document_ids or []))
        body = digest(
            {
                "sid": sid,
                "question": question,
                "provider": provider,
                "retrieval_mode": retrieval_mode,
                "documents": document_ids,
            }
        )
        legacy = (
            digest({"sid": sid, "question": question, "provider": provider})
            if retrieval_mode == "bm25" and not document_ids
            else body
        )
        with self.connection() as db:
            previous = db.execute(
                "SELECT id,body_hash FROM runs WHERE request_key=?", (request_key,)
            ).fetchone()
        if previous:
            if previous["body_hash"] not in {body, legacy}:
                raise Problem("request_key_body_conflict")
            return self.run(previous["id"])
        snapshot = self.snapshot(document_ids=document_ids)
        with self.connection(True) as db:
            if not db.execute("SELECT 1 FROM sessions WHERE id=?", (sid,)).fetchone():
                raise Problem("session_not_found", 404)
            prior = db.execute(
                "SELECT id,body_hash FROM runs WHERE request_key=?", (request_key,)
            ).fetchone()
            if prior:
                if prior["body_hash"] != body:
                    raise Problem("request_key_body_conflict")
                rid = prior["id"]
            else:
                if (
                    db.execute(
                        "SELECT COUNT(*) FROM runs WHERE status IN ('QUEUED','RUNNING')"
                    ).fetchone()[0]
                    >= 20
                ):
                    raise Problem("queue_capacity", 429)
                # Never forward an offline turn to a paid provider or carry old
                # evidence into a changed document set. Stop at the first boundary.
                context = []
                prior_scopes = []
                for turn in db.execute(
                    "SELECT question,result,provider,visible_members FROM runs WHERE session_id=? "
                    "AND status='SUCCEEDED' ORDER BY rowid DESC LIMIT 2",
                    (sid,),
                ):
                    if turn["provider"] != provider:
                        break
                    result = json.loads(turn["result"])
                    if result.get("snapshot_id") != snapshot["id"]:
                        break
                    context.append({"question": turn["question"], "result": result})
                    prior_scopes.append(turn["visible_members"])
                context.reverse()
                rid = "RUN-" + uuid4().hex[:12]
                now = stamp()
                db.execute(
                    "INSERT INTO runs(id,session_id,question,provider,status,request_key,body_hash,snapshot,context,result,trace,error,created_at,updated_at,retrieval_mode,visible_members) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (
                        rid,
                        sid,
                        question,
                        provider,
                        "QUEUED",
                        request_key,
                        body,
                        json.dumps(snapshot, ensure_ascii=False),
                        json.dumps(context, ensure_ascii=False),
                        None,
                        "[]",
                        None,
                        now,
                        now,
                        retrieval_mode,
                        # An explicit document selection is itself part of the
                        # request, even when the evidence gate returns no chunks.
                        None if document_ids else self._inherited_scope(prior_scopes),
                    ),
                )
        return self.run(rid)

    def _inherited_scope(self, prior_scopes):
        return None

    def _completed_scope(self, db, rid, result, trace):
        return None

    def _readable(self, db):
        """SQL predicate for runs. Personal mode retains historical revisions."""
        return "1"

    def run(self, rid):
        with self.connection() as db:
            row = db.execute(
                f"SELECT * FROM runs WHERE id=? AND {self._readable(db)}", (rid,)
            ).fetchone()
            if not row:
                raise Problem("run_not_found", 404)
            r = dict(row)
            for key in ["snapshot", "context", "result", "trace"]:
                r[key] = json.loads(r[key]) if r[key] else None
            scope = r.pop("visible_members")
            if scope is not None and r["status"] == "SUCCEEDED":
                # Only project the read copy. Preserve the immutable execution snapshot.
                members = json.loads(scope)
                allowed = {m["id"] for m in members}
                r["snapshot"]["members"] = members
                r["snapshot"]["chunks"] = [
                    c for c in r["snapshot"]["chunks"] if c["document_id"] in allowed
                ]
            return r

    def runs(self, sid=None):
        with self.connection() as db:
            rows = db.execute(
                f"SELECT id FROM runs WHERE (? IS NULL OR session_id=?) AND {self._readable(db)} ORDER BY rowid DESC LIMIT 100",
                (sid, sid),
            ).fetchall()
        return [self.run(r["id"]) for r in rows]

    def claim_run(self, rid):
        with self.connection(True) as db:
            changed = (
                db.execute(
                    "UPDATE runs SET status='RUNNING',attempt=attempt+1,updated_at=? WHERE id=? AND status='QUEUED'",
                    (stamp(), rid),
                ).rowcount
                == 1
            )
            if changed:
                attempt = db.execute(
                    "SELECT attempt FROM runs WHERE id=?", (rid,)
                ).fetchone()[0]
                db.execute(
                    "INSERT INTO run_attempts VALUES(?,?,?,NULL,'RUNNING',NULL)",
                    (rid, attempt, stamp()),
                )
            return changed

    def complete(self, rid, result, trace, attempt=None):
        with self.connection(True) as db:
            changed = db.execute(
                "UPDATE runs SET status='SUCCEEDED',result=?,trace=?,error=NULL,visible_members=?,updated_at=? WHERE id=? AND status='RUNNING' AND (? IS NULL OR attempt=?)",
                (
                    json.dumps(result, ensure_ascii=False),
                    json.dumps(trace, ensure_ascii=False),
                    self._completed_scope(db, rid, result, trace),
                    stamp(),
                    rid,
                    attempt,
                    attempt,
                ),
            ).rowcount
            if changed != 1:
                raise Problem("run_state_changed")
            db.execute(
                "UPDATE run_attempts SET status='SUCCEEDED',ended_at=? WHERE run_id=? AND attempt=(SELECT attempt FROM runs WHERE id=?)",
                (stamp(), rid, rid),
            )

    def fail(self, rid, error, trace, attempt=None):
        with self.connection(True) as db:
            changed = db.execute(
                "UPDATE runs SET status='FAILED',error=?,trace=?,updated_at=? WHERE id=? AND status='RUNNING' AND (? IS NULL OR attempt=?)",
                (
                    error[:150],
                    json.dumps(trace, ensure_ascii=False),
                    stamp(),
                    rid,
                    attempt,
                    attempt,
                ),
            ).rowcount
            if changed:
                db.execute(
                    "UPDATE run_attempts SET status='FAILED',error=?,ended_at=? WHERE run_id=? AND attempt=(SELECT attempt FROM runs WHERE id=?)",
                    (error[:150], stamp(), rid, rid),
                )

    def retry(self, rid, restart=False):
        with self.connection(True) as db:
            changed = db.execute(
                "UPDATE runs SET status='QUEUED',error=NULL,updated_at=?,graph_generation=graph_generation+? WHERE id=? AND status='FAILED'",
                (stamp(), int(restart), rid),
            ).rowcount
            if changed != 1:
                raise Problem("only_failed_runs_retry")
            if restart:
                db.execute("UPDATE runs SET trace='[]',result=NULL WHERE id=?", (rid,))
        return self.run(rid)

    def recover(self):
        with self.connection(True) as db:
            db.execute(
                "UPDATE run_attempts SET status='INTERRUPTED',error='process_interrupted',ended_at=? WHERE status='RUNNING'",
                (stamp(),),
            )
            return db.execute(
                "UPDATE runs SET status='FAILED',error='interrupted_explicit_retry_required',updated_at=? WHERE status IN ('QUEUED','RUNNING')",
                (stamp(),),
            ).rowcount

    def assert_active(self, rid, attempt):
        run = self.run(rid)
        if run["status"] != "RUNNING" or run["attempt"] != attempt:
            raise Problem("run_cancelled_or_superseded")

    def progress(self, rid, attempt, kind, payload, trace=None):
        with self.connection(True) as db:
            if not db.execute(
                "SELECT 1 FROM runs WHERE id=? AND status='RUNNING' AND attempt=?",
                (rid, attempt),
            ).fetchone():
                raise Problem("run_cancelled_or_superseded")
            db.execute(
                "INSERT INTO run_events(run_id,attempt,kind,payload,created_at) VALUES(?,?,?,?,?)",
                (rid, attempt, kind, json.dumps(payload, ensure_ascii=False), stamp()),
            )
            if trace is not None:
                db.execute(
                    "UPDATE runs SET trace=?,updated_at=? WHERE id=?",
                    (json.dumps(trace, ensure_ascii=False), stamp(), rid),
                )

    def events(self, rid, after=0):
        self.run(rid)
        with self.connection() as db:
            return [
                dict(r) | {"payload": json.loads(r["payload"])}
                for r in db.execute(
                    "SELECT * FROM run_events WHERE run_id=? AND sequence>? ORDER BY sequence LIMIT 200",
                    (rid, after),
                )
            ]

    def usage(self, rid):
        """Read the ledger and telemetry at one point in time; do not truncate at 200 events."""
        with self.connection() as db:
            db.execute("BEGIN")
            count = db.execute(
                "SELECT COUNT(*) FROM model_attempts WHERE run_id=?", (rid,)
            ).fetchone()[0]
            rows = db.execute(
                """
                SELECT attempt,kind,
                    CASE WHEN kind='model_output' THEN json_object('usage',json_extract(payload,'$.usage'))
                    ELSE payload END AS data
                FROM run_events WHERE run_id=? AND kind IN (
                    'model_started','model_output','model_finished','model_failed','tool_started','tool_finished'
                ) ORDER BY sequence""",
                (rid,),
            )
            return summarize(
                (
                    {
                        "attempt": r["attempt"],
                        "kind": r["kind"],
                        "payload": json.loads(r["data"]),
                    }
                    for r in rows
                ),
                count,
            )

    def attempts(self, rid):
        self.run(rid)
        with self.connection() as db:
            return [
                dict(r)
                for r in db.execute(
                    "SELECT * FROM run_attempts WHERE run_id=? ORDER BY attempt", (rid,)
                )
            ]

    def cancel(self, rid):
        with self.connection(True) as db:
            changed = db.execute(
                "UPDATE runs SET status='CANCELLED',error='cancelled_by_user',updated_at=? WHERE id=? AND status IN ('QUEUED','RUNNING')",
                (stamp(), rid),
            ).rowcount
            if not changed:
                raise Problem("run_not_cancellable")
            db.execute(
                "UPDATE run_attempts SET status='CANCELLED',ended_at=? WHERE run_id=? AND status='RUNNING'",
                (stamp(), rid),
            )
        return self.run(rid)

    def adoption(self, rid):
        with self.connection() as db:
            row = db.execute(
                "SELECT choice FROM adoption WHERE run_id=?", (rid,)
            ).fetchone()
            return row[0] if row else None

    def set_adoption(self, rid, choice):
        if choice not in {"used", "edited", "unused", "clear"}:
            raise Problem("invalid_adoption", 422)
        # Re-check visibility and eligibility in the write transaction.
        with self.connection(True) as db:
            row = db.execute(
                f"SELECT status,json_extract(result,'$.decision') FROM runs WHERE id=? AND {self._readable(db)}",
                (rid,),
            ).fetchone()
            if not row:
                raise Problem("run_not_found", 404)
            if tuple(row) != ("SUCCEEDED", "answer"):
                raise Problem("answer_required")
            if choice == "clear":
                db.execute("DELETE FROM adoption WHERE run_id=?", (rid,))
                return None
            db.execute(
                """
                INSERT INTO adoption VALUES(?,?,?)
                ON CONFLICT(run_id) DO UPDATE SET choice=excluded.choice,updated_at=excluded.updated_at
                WHERE adoption.choice<>excluded.choice
            """,
                (rid, choice, stamp()),
            )
            return choice

    def metric_rows(self, first, last, provider):
        """One visible row per task, including tasks beyond the recent list."""
        with self.connection() as db:
            yield from db.execute(
                f"""
                SELECT r.id,r.session_id,date(r.created_at,'+8 hours') AS day,r.provider,r.status,r.question,
                       json_extract(r.result,'$.decision') AS decision,
                       json_extract(r.result,'$.engine') AS engine,
                       json_extract(r.result,'$.summary') AS summary,
                       f.verdict,a.choice,n.id IS NOT NULL AS saved
                FROM runs r
                LEFT JOIN feedback f ON f.run_id=r.id
                LEFT JOIN adoption a ON a.run_id=r.id
                LEFT JOIN notes n ON n.run_id=r.id
                WHERE date(r.created_at,'+8 hours') BETWEEN ? AND ?
                      AND (?='all' OR r.provider=?) AND {self._readable(db)}
                ORDER BY r.rowid DESC
            """,
                (first, last, provider, provider),
            )

    def review(self, rid, verdict, comment=""):
        run = self.run(rid)
        if run["status"] != "SUCCEEDED":
            raise Problem("run_not_complete")
        if (
            verdict not in {"supported", "partially_supported", "unsupported"}
            or len(comment) > 1500
        ):
            raise Problem("invalid_feedback", 422)
        row = {
            "run_id": rid,
            "result_hash": digest(run["result"]),
            "verdict": verdict,
            "comment": comment,
            "created_at": stamp(),
        }
        with self.connection(True) as db:
            previous = db.execute(
                "SELECT * FROM feedback WHERE run_id=?", (rid,)
            ).fetchone()
            if previous:
                if all(
                    previous[key] == row[key]
                    for key in ("result_hash", "verdict", "comment")
                ):
                    return dict(previous)
                db.execute(
                    "INSERT INTO past_feedback(run_id,result_hash,verdict,comment,created_at) "
                    "SELECT run_id,result_hash,verdict,comment,created_at FROM feedback WHERE run_id=?",
                    (rid,),
                )
            db.execute(
                "INSERT OR REPLACE INTO feedback VALUES(?,?,?,?,?)", tuple(row.values())
            )
        return row

    def past_feedback(self, rid):
        with self.connection() as db:
            return [
                dict(r)
                for r in db.execute(
                    "SELECT result_hash,verdict,comment,created_at FROM past_feedback WHERE run_id=? ORDER BY sequence DESC",
                    (rid,),
                )
            ]

    def issues(self):
        """Current actionable cases. Never send whole snapshots to the list page."""
        with self.connection() as db:
            return [
                dict(r)
                for r in db.execute(f"""
                SELECT r.id,r.session_id,r.question,r.error,f.comment,
                       CASE WHEN r.status='FAILED' THEN 'failed' ELSE f.verdict END AS reason,
                       COALESCE(f.created_at,r.updated_at) AS observed_at
                FROM runs r LEFT JOIN feedback f ON f.run_id=r.id
                WHERE {self._readable(db)} AND (r.status='FAILED' OR
                      (r.status='SUCCEEDED' AND f.verdict IN ('unsupported','partially_supported')))
                ORDER BY observed_at DESC, r.rowid DESC LIMIT 100
            """)
            ]

    def feedback(self, rid):
        with self.connection() as db:
            row = db.execute("SELECT * FROM feedback WHERE run_id=?", (rid,)).fetchone()
            return dict(row) if row else None

    def consume_model_attempt(self, rid, maximum=40):
        with self.connection(True) as db:
            count = db.execute("SELECT COUNT(*) FROM model_attempts").fetchone()[0]
            if count >= maximum:
                raise Problem("shared_model_budget_exhausted", 429)
            db.execute(
                "INSERT INTO model_attempts VALUES(?,?,?)", (uuid4().hex, rid, stamp())
            )

    def budget(self):
        with self.connection() as db:
            return {
                "used": db.execute("SELECT COUNT(*) FROM model_attempts").fetchone()[0],
                "limit": 40,
            }

    @staticmethod
    def _published_versions(db):
        return {
            row["id"]: (row["active_revision"], bool(row["retired"]))
            for row in db.execute("SELECT id,active_revision,retired FROM documents")
        }

    @staticmethod
    def _source_alerts(result, versions):
        """Compare only the sources backing a claim. Never update the stored answer."""
        if not result:
            return []
        used = {claim["chunk_id"] for claim in result.get("claims", [])}
        cited = {
            (item["document_id"], item["revision"])
            for item in result.get("evidence", [])
            if item["chunk_id"] in used
        }
        alerts = []
        for did, original in sorted(cited):
            active, retired = versions.get(did, (None, False))
            if retired:
                reason, label = "retired", "已退役"
            elif active is None:
                reason, label = "unavailable", "无法确认当前版本"
            elif original != active:
                reason, label = "changed", f"当前发布版本为 r{active}"
            else:
                continue
            alerts.append(
                {
                    "document_id": did,
                    "cited_revision": original,
                    "active_revision": active,
                    "reason": reason,
                    "message": f"{did} 引用 r{original}，{label}。",
                }
            )
        return alerts

    def source_alerts(self, result):
        if not result or not result.get("claims"):
            return []
        with self.connection() as db:
            return self._source_alerts(result, self._published_versions(db))

    def markdown(self, rid, *, include_alerts=True):
        run = self.run(rid)
        if run["status"] != "SUCCEEDED":
            raise Problem("run_not_complete")
        result = run["result"]
        lines = [
            "# " + run["question"],
            "",
            result["decision"],
            "",
            result["summary"],
            "",
            f"知识快照：{run['snapshot']['id']}；模式：{result['engine']}",
            "",
        ]
        if include_alerts:
            alerts = self.source_alerts(result)
            if alerts:
                lines.extend(
                    ["> 导出时发现引用版本变动。复用前请按当前资料新建任务核对。", ""]
                )
                lines.extend("> " + item["message"] for item in alerts)
                lines.append("")
        for claim, check in zip(result["claims"], citation_checks(result), strict=True):
            lines.extend(
                [
                    "- " + claim["text"],
                    f"  > {claim['quote']} [{claim['chunk_id']}]",
                    "",
                ]
            )
            if include_alerts:
                lines.extend(["  核对提示：" + check["message"], ""])
        cited = {claim["chunk_id"] for claim in result["claims"]}
        if not cited:
            lines.extend(["本次没有可引用的结论。", ""])
        if result.get("questions"):
            lines.extend(["## 需要补充的信息", ""])
            lines.extend("- " + question for question in result["questions"])
            lines.append("")
        for used, title in ((True, "引用来源"), (False, "已读但未引用的资料")):
            rows = [e for e in result["evidence"] if (e["chunk_id"] in cited) == used]
            if rows:
                lines.extend(["## " + title, ""])
                lines.extend(
                    f"- {e['chunk_id']}：{e['title']} / {e['section']} / r{e['revision']} / {e['source']}"
                    for e in rows
                )
                lines.append("")
        if cited:
            lines.append("引文存在性已经程序核对，语义支持需人工复核。")
        return "\n".join(lines)

    def save_note(self, rid):
        markdown = self.markdown(rid, include_alerts=False)
        run = self.run(rid)
        with self.connection(True) as db:
            prior = db.execute("SELECT * FROM notes WHERE run_id=?", (rid,)).fetchone()
            if prior:
                return dict(prior) | {"replayed": True}
            nid = "NOTE-" + uuid4().hex[:12]
            db.execute(
                "INSERT INTO notes VALUES(?,?,?,?,?)",
                (nid, rid, run["question"][:120], markdown, stamp()),
            )
            return dict(
                db.execute("SELECT * FROM notes WHERE id=?", (nid,)).fetchone()
            ) | {"replayed": False}

    def notes(self):
        with self.connection() as db:
            versions = self._published_versions(db)
            rows = db.execute(
                "SELECT n.*, r.result FROM notes n JOIN runs r ON r.id=n.run_id "
                f"WHERE {self._readable(db)} ORDER BY n.rowid DESC"
            )
            notes = []
            for row in rows:
                note = dict(row)
                result = json.loads(note.pop("result"))
                note["source_alerts"] = self._source_alerts(result, versions)
                note["citation_checks"] = citation_checks(result)
                notes.append(note)
            return notes
