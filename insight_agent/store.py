from contextlib import contextmanager
from datetime import datetime, timezone
from hashlib import sha256
import json
from pathlib import Path
import re
import sqlite3
from uuid import uuid4

from .retrieval import split_document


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
    def __init__(self, path, seed=True):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.connection() as db:
            db.executescript("""
              PRAGMA journal_mode=WAL;
              CREATE TABLE IF NOT EXISTS documents(id TEXT PRIMARY KEY,title TEXT NOT NULL,active_revision INTEGER,retired INTEGER NOT NULL DEFAULT 0);
              CREATE TABLE IF NOT EXISTS revisions(document_id TEXT,revision INTEGER,title TEXT,source TEXT,content TEXT,content_hash TEXT,created_at TEXT,PRIMARY KEY(document_id,revision));
              CREATE TABLE IF NOT EXISTS sessions(id TEXT PRIMARY KEY,title TEXT,created_at TEXT);
              CREATE TABLE IF NOT EXISTS runs(id TEXT PRIMARY KEY,session_id TEXT,question TEXT,provider TEXT,status TEXT,request_key TEXT UNIQUE,body_hash TEXT,snapshot TEXT,context TEXT,result TEXT,trace TEXT,error TEXT,created_at TEXT,updated_at TEXT);
              CREATE TABLE IF NOT EXISTS notes(id TEXT PRIMARY KEY,run_id TEXT UNIQUE,title TEXT,markdown TEXT,created_at TEXT);
              CREATE TABLE IF NOT EXISTS model_attempts(id TEXT PRIMARY KEY,run_id TEXT,created_at TEXT);
              CREATE TABLE IF NOT EXISTS run_attempts(run_id TEXT,attempt INTEGER,started_at TEXT,ended_at TEXT,status TEXT,error TEXT,PRIMARY KEY(run_id,attempt));
              CREATE TABLE IF NOT EXISTS run_events(sequence INTEGER PRIMARY KEY AUTOINCREMENT,run_id TEXT,attempt INTEGER,kind TEXT,payload TEXT,created_at TEXT);
              CREATE TABLE IF NOT EXISTS feedback(run_id TEXT PRIMARY KEY,result_hash TEXT,verdict TEXT,comment TEXT,created_at TEXT);
            """)
            existing = {r[1] for r in db.execute("PRAGMA table_info(runs)")}
            for name, definition in [
                ("retrieval_mode", "TEXT NOT NULL DEFAULT 'bm25'"),
                ("attempt", "INTEGER NOT NULL DEFAULT 0"),
                ("graph_generation", "INTEGER NOT NULL DEFAULT 0"),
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

    def stage(self, did, title, content, source="local-import"):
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
            if latest and latest["content_hash"] == hashed:
                return {
                    "document_id": did,
                    "revision": latest["revision"],
                    "unchanged": True,
                }
            rev = 1 if not latest else latest["revision"] + 1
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

    def publish(self, did, revision, expected_active):
        with self.connection(True) as db:
            doc = db.execute("SELECT * FROM documents WHERE id=?", (did,)).fetchone()
            row = db.execute(
                "SELECT * FROM revisions WHERE document_id=? AND revision=?",
                (did, revision),
            ).fetchone()
            if not doc or not row:
                raise Problem("document_revision_not_found", 404)
            if doc["active_revision"] != expected_active:
                raise Problem("active_revision_changed")
            db.execute(
                "UPDATE documents SET active_revision=?,title=?,retired=0 WHERE id=?",
                (revision, row["title"], did),
            )
        return self.document(did)

    def retire(self, did, expected_active):
        with self.connection(True) as db:
            row = db.execute("SELECT * FROM documents WHERE id=?", (did,)).fetchone()
            if not row:
                raise Problem("document_not_found", 404)
            if row["active_revision"] != expected_active:
                raise Problem("active_revision_changed")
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

    def documents(self):
        with self.connection() as db:
            return [
                dict(r)
                | {
                    "latest_revision": db.execute(
                        "SELECT MAX(revision) FROM revisions WHERE document_id=?",
                        (r["id"],),
                    ).fetchone()[0]
                }
                for r in db.execute("SELECT * FROM documents ORDER BY id").fetchall()
            ]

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

    def snapshot(self, *, include_location=False):
        with self.connection() as db:
            rows = db.execute(
                "SELECT r.* FROM revisions r JOIN documents d ON d.id=r.document_id AND d.active_revision=r.revision WHERE d.retired=0 ORDER BY r.document_id"
            ).fetchall()
            members = [dict(r) for r in rows]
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
        snapshot = self.snapshot()
        if document_ids:
            if set(document_ids) - {m["id"] for m in snapshot["members"]}:
                raise Problem("document_scope_not_published", 422)
            snapshot = {
                "members": [m for m in snapshot["members"] if m["id"] in document_ids],
                "chunks": [
                    c for c in snapshot["chunks"] if c["document_id"] in document_ids
                ],
            }
            snapshot["id"] = "S-" + digest(snapshot)[:20]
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
                context = [
                    {"question": r["question"], "result": json.loads(r["result"])}
                    for r in db.execute(
                        "SELECT question,result FROM runs WHERE session_id=? AND status='SUCCEEDED' ORDER BY rowid DESC LIMIT 2",
                        (sid,),
                    ).fetchall()
                ][::-1]
                rid = "RUN-" + uuid4().hex[:12]
                now = stamp()
                db.execute(
                    "INSERT INTO runs(id,session_id,question,provider,status,request_key,body_hash,snapshot,context,result,trace,error,created_at,updated_at,retrieval_mode) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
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
                    ),
                )
        return self.run(rid)

    def run(self, rid):
        with self.connection() as db:
            row = db.execute("SELECT * FROM runs WHERE id=?", (rid,)).fetchone()
            if not row:
                raise Problem("run_not_found", 404)
            r = dict(row)
            for key in ["snapshot", "context", "result", "trace"]:
                r[key] = json.loads(r[key]) if r[key] else None
            return r

    def runs(self, sid=None):
        with self.connection() as db:
            rows = db.execute(
                "SELECT id FROM runs WHERE (? IS NULL OR session_id=?) ORDER BY rowid DESC LIMIT 100",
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
                "UPDATE runs SET status='SUCCEEDED',result=?,trace=?,error=NULL,updated_at=? WHERE id=? AND status='RUNNING' AND (? IS NULL OR attempt=?)",
                (
                    json.dumps(result, ensure_ascii=False),
                    json.dumps(trace, ensure_ascii=False),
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
            db.execute(
                "INSERT OR REPLACE INTO feedback VALUES(?,?,?,?,?)", tuple(row.values())
            )
        return row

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

    def markdown(self, rid):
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
        for claim in result["claims"]:
            lines.extend(
                [
                    "- " + claim["text"],
                    f"  > {claim['quote']} [{claim['chunk_id']}]",
                    "",
                ]
            )
        lines += ["## 引用来源", ""]
        for e in result["evidence"]:
            lines.append(
                f"- {e['chunk_id']}：{e['title']} / {e['section']} / r{e['revision']} / {e['source']}"
            )
        lines += ["", "引文存在性已经程序核对，语义支持需人工复核。"]
        return "\n".join(lines)

    def save_note(self, rid):
        markdown = self.markdown(rid)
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
            return [
                dict(r) for r in db.execute("SELECT * FROM notes ORDER BY rowid DESC")
            ]
