"""Local team directory. Keys are random, issued once and never stored verbatim."""

from contextlib import closing, contextmanager
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
import re
import secrets
import sqlite3
import time
from uuid import uuid4

from .store import Problem

TTL_SECONDS = 3600


def _fingerprint(value):
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9_-]{43}", value):
        raise Problem("sign_in_required", 401)
    return sha256(value.encode("ascii")).hexdigest()


def _name(value):
    if not re.fullmatch(r"[a-z][a-z0-9_-]{0,31}", value):
        raise Problem("invalid_team_name", 422)


@dataclass(frozen=True)
class Member:
    username: str
    department: str
    role: str
    workspace: str
    generation: str

    @property
    def editor(self):
        return self.role == "editor"

    def public(self):
        return dict(username=self.username, department=self.department, role=self.role)


class Directory:
    """Only the local operator can grant or revoke. No public registration route."""

    def __init__(self, root):
        self.root = Path(root).resolve()
        self.path = self.root / "directory.sqlite3"

    @contextmanager
    def _db(self, *, create=False, write=False):
        mode = "rwc" if create else "rw"
        try:
            with closing(
                sqlite3.connect(
                    self.path.as_uri() + "?mode=" + mode, uri=True, timeout=5
                )
            ) as db:
                db.row_factory = sqlite3.Row
                with db:
                    db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
                    yield db
        except sqlite3.Error as exc:
            raise Problem("directory_unavailable", 503) from exc

    def grant(self, username, department, role, *, replace=False):
        _name(username)
        _name(department)
        if role not in ("reader", "editor"):
            raise Problem("invalid_team_role", 422)
        self.root.mkdir(parents=True, exist_ok=True)
        secret = secrets.token_urlsafe(32)
        with self._db(create=True, write=True) as db:
            db.execute("""CREATE TABLE IF NOT EXISTS members(
                username TEXT PRIMARY KEY,department TEXT NOT NULL,role TEXT NOT NULL,
                workspace TEXT UNIQUE NOT NULL,generation TEXT UNIQUE NOT NULL,
                fingerprint TEXT UNIQUE)""")
            db.execute("""CREATE TABLE IF NOT EXISTS tickets(
                fingerprint TEXT PRIMARY KEY,generation TEXT NOT NULL,expires INTEGER NOT NULL)""")
            db.execute("""CREATE TABLE IF NOT EXISTS changes(
                username TEXT, department TEXT,role TEXT,action TEXT,at INTEGER)""")
            old = db.execute(
                "SELECT * FROM members WHERE username=?", (username,)
            ).fetchone()
            if old and not replace:
                raise Problem("account_exists")
            if not old and replace:
                raise Problem("account_not_found", 404)
            # Re-keying in place keeps the member's work. Transfer or reinstatement never
            # inherits a previous appointment, even when the username is reused.
            keep = old and old["fingerprint"] and old["department"] == department
            workspace = old["workspace"] if keep else uuid4().hex
            if old:
                db.execute(
                    "DELETE FROM tickets WHERE generation=?", (old["generation"],)
                )
            db.execute(
                """INSERT OR REPLACE INTO members VALUES(?,?,?,?,?,?)""",
                (
                    username,
                    department,
                    role,
                    workspace,
                    uuid4().hex,
                    _fingerprint(secret),
                ),
            )
            db.execute(
                "INSERT INTO changes VALUES(?,?,?,?,?)",
                (
                    username,
                    department,
                    role,
                    "replace" if old else "grant",
                    int(time.time()),
                ),
            )
        return secret

    def revoke(self, username):
        _name(username)
        with self._db(write=True) as db:
            old = db.execute(
                "SELECT * FROM members WHERE username=?", (username,)
            ).fetchone()
            if not old:
                raise Problem("account_not_found", 404)
            if old["fingerprint"] is None:
                return
            db.execute(
                "UPDATE members SET fingerprint=NULL WHERE username=?", (username,)
            )
            db.execute("DELETE FROM tickets WHERE generation=?", (old["generation"],))
            db.execute(
                "INSERT INTO changes VALUES(?,?,?,?,?)",
                (username, old["department"], old["role"], "revoke", int(time.time())),
            )

    def accounts(self):
        with self._db() as db:
            return [
                dict(r)
                for r in db.execute(
                    "SELECT username,department,role,fingerprint IS NOT NULL AS enabled FROM members ORDER BY username"
                )
            ]

    def login(self, key):
        fingerprint = _fingerprint(key)
        token = secrets.token_urlsafe(32)
        now = int(time.time())
        with self._db(write=True) as db:
            row = db.execute(
                "SELECT generation FROM members WHERE fingerprint=?", (fingerprint,)
            ).fetchone()
            if not row:
                raise Problem("sign_in_required", 401)
            db.execute("DELETE FROM tickets WHERE expires<=?", (now,))
            db.execute(
                "INSERT INTO tickets VALUES(?,?,?)",
                (_fingerprint(token), row["generation"], now + TTL_SECONDS),
            )
        return token

    def logout(self, token):
        with self._db(write=True) as db:
            db.execute(
                "DELETE FROM tickets WHERE fingerprint=?", (_fingerprint(token),)
            )

    def resolve(self, token):
        with self._db() as db:
            row = db.execute(
                """SELECT m.username,m.department,m.role,m.workspace,m.generation
                FROM members m JOIN tickets t ON t.generation=m.generation
                WHERE t.fingerprint=? AND t.expires>? AND m.fingerprint IS NOT NULL""",
                (_fingerprint(token), int(time.time())),
            ).fetchone()
            if not row:
                raise Problem("sign_in_required", 401)
            return Member(**dict(row))

    @contextmanager
    def current(self, member):
        """Hold the directory read transaction across a short privileged write."""
        with self._db() as db:
            row = db.execute(
                """SELECT 1 FROM members WHERE username=? AND department=? AND role=?
                AND workspace=? AND generation=? AND fingerprint IS NOT NULL""",
                (
                    member.username,
                    member.department,
                    member.role,
                    member.workspace,
                    member.generation,
                ),
            ).fetchone()
            if not row:
                raise Problem("membership_changed", 403)
            yield
