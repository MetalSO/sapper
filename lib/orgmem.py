#!/usr/bin/env python3
"""
orgmem — organizational memory for sapper's self-assembling CTF crew.

While lib/sapper.py's Store keeps the *knowledge* graph (facts / intents as
JSON files), this module keeps the *organization* evolution in a separate,
independent persistence layer: roles the commander spawns at runtime
(scouts / soldiers / generals / communicators / custom), hiring lineage,
inter-worker messages, per-challenge attempts, distilled technique cards,
and an append-only event log that can replay the full org history.

Storage is a single SQLite file (default suggestion: .sapper/orgmem.db) in
WAL mode with busy_timeout, so multiple worker processes can write
concurrently without fcntl or any external service. Every business-table
write is committed in the SAME transaction as an event-row append, so
`replay(since_event_id)` never misses or duplicates a mutation.

Pure stdlib (sqlite3). No pip. Path handling via pathlib; Windows-safe.
"""
from __future__ import annotations

import json
import sqlite3
import time
from pathlib import Path

__all__ = ["OrgMemory", "OrgMemError"]

DEFAULT_DB = ".sapper/orgmem.db"

ROLE_KINDS = ("scout", "soldier", "general", "communicator")  # custom allowed
ROLE_STATUS = ("active", "retired")
MESSAGE_KINDS = ("task", "intel", "broadcast")  # custom allowed
ATTEMPT_RESULTS = ("success", "fail", "partial")

_SCHEMA = """
CREATE TABLE IF NOT EXISTS role (
    role_id    INTEGER PRIMARY KEY AUTOINCREMENT,
    name       TEXT NOT NULL,
    kind       TEXT NOT NULL,
    created_by TEXT,
    created_at TEXT NOT NULL,
    retired_at TEXT,
    status     TEXT NOT NULL DEFAULT 'active',
    meta       TEXT NOT NULL DEFAULT '{}'
);
CREATE TABLE IF NOT EXISTS lineage (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    parent_role_id INTEGER NOT NULL,
    child_role_id  INTEGER NOT NULL,
    reason         TEXT,
    created_at     TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_lineage_parent ON lineage(parent_role_id);
CREATE INDEX IF NOT EXISTS idx_lineage_child  ON lineage(child_role_id);
CREATE TABLE IF NOT EXISTS message (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    from_role  INTEGER NOT NULL,
    to_role    INTEGER,
    kind       TEXT NOT NULL,
    body       TEXT NOT NULL,
    created_at TEXT NOT NULL,
    refs       TEXT NOT NULL DEFAULT '[]'
);
CREATE INDEX IF NOT EXISTS idx_message_from ON message(from_role);
CREATE INDEX IF NOT EXISTS idx_message_to   ON message(to_role);
CREATE TABLE IF NOT EXISTS attempt (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    challenge_id TEXT NOT NULL,
    role_id      INTEGER NOT NULL,
    approach     TEXT NOT NULL,
    result       TEXT NOT NULL,
    evidence     TEXT,
    created_at   TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_attempt_challenge ON attempt(challenge_id);
CREATE INDEX IF NOT EXISTS idx_attempt_role      ON attempt(role_id);
CREATE TABLE IF NOT EXISTS technique_card (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    title      TEXT NOT NULL,
    applies_to TEXT NOT NULL DEFAULT '[]',
    steps      TEXT NOT NULL,
    source     TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS event (
    event_id   INTEGER PRIMARY KEY AUTOINCREMENT,
    type       TEXT NOT NULL,
    payload    TEXT NOT NULL,
    created_at TEXT NOT NULL
);
"""


class OrgMemError(Exception):
    """User-facing error from the org-memory layer."""


def _now_iso() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def _json(obj) -> str:
    return json.dumps(obj if obj is not None else {}, ensure_ascii=False)


class OrgMemory:
    """SQLite-backed organizational memory. Safe for multi-process writers."""

    def __init__(self, db_path: str | Path = DEFAULT_DB, busy_timeout_ms: int = 5000):
        self.db_path = Path(db_path)
        self.busy_timeout_ms = busy_timeout_ms
        if str(self.db_path) != ":memory:":
            self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.init_schema()

    # ------------------------------------------------------------------ #
    # connection / schema
    # ------------------------------------------------------------------ #
    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(
            str(self.db_path), timeout=self.busy_timeout_ms / 1000.0
        )
        conn.row_factory = sqlite3.Row
        conn.execute(f"PRAGMA busy_timeout = {int(self.busy_timeout_ms)}")
        if str(self.db_path) != ":memory:":
            conn.execute("PRAGMA journal_mode = WAL")
        conn.execute("PRAGMA foreign_keys = ON")
        return conn

    def init_schema(self) -> None:
        """Create tables/indexes if missing. Idempotent."""
        conn = self._connect()
        try:
            conn.executescript(_SCHEMA)
            conn.commit()
        finally:
            conn.close()

    def _query(self, sql: str, args: tuple | list = ()) -> list[sqlite3.Row]:
        """Run a read-only query on a short-lived connection (closed after)."""
        conn = self._connect()
        try:
            return conn.execute(sql, args).fetchall()
        finally:
            conn.close()

    # ------------------------------------------------------------------ #
    # internal: write helper — business writes + event row in ONE txn
    # ------------------------------------------------------------------ #
    def _write(self, event_type: str, fn):
        """Run fn(conn)->(payload,result) and append the event atomically."""
        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            payload, result = fn(conn)
            conn.execute(
                "INSERT INTO event(type, payload, created_at) VALUES (?,?,?)",
                (event_type, _json(payload), _now_iso()),
            )
            conn.commit()
            return result
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    @staticmethod
    def _row_to_role(row: sqlite3.Row) -> dict:
        d = dict(row)
        d["meta"] = json.loads(d.get("meta") or "{}")
        return d

    # ------------------------------------------------------------------ #
    # roles
    # ------------------------------------------------------------------ #
    def create_role(
        self,
        name: str,
        kind: str,
        created_by: str | None = None,
        meta: dict | None = None,
    ) -> int:
        """Register a new role; returns role_id. kind is free-form (scout/
        soldier/general/communicator are conventions, not a constraint)."""
        if not name or not name.strip():
            raise OrgMemError("role name cannot be empty")
        if not kind or not kind.strip():
            raise OrgMemError("role kind cannot be empty")

        def fn(conn):
            cur = conn.execute(
                "INSERT INTO role(name, kind, created_by, created_at, status, meta)"
                " VALUES (?,?,?,?,'active',?)",
                (name.strip(), kind.strip().lower(), created_by, _now_iso(), _json(meta)),
            )
            rid = cur.lastrowid
            return {"role_id": rid, "name": name, "kind": kind,
                    "created_by": created_by, "meta": meta or {}}, rid

        return self._write("role.create", fn)

    def retire_role(self, role_id: int) -> None:
        """Mark a role retired (撤换). Idempotent for already-retired roles."""
        def fn(conn):
            row = conn.execute(
                "SELECT status FROM role WHERE role_id = ?", (role_id,)
            ).fetchone()
            if row is None:
                raise OrgMemError(f"no such role: {role_id}")
            if row["status"] != "retired":
                conn.execute(
                    "UPDATE role SET status='retired', retired_at=? WHERE role_id=?",
                    (_now_iso(), role_id),
                )
            return {"role_id": role_id}, None

        self._write("role.retire", fn)

    def get_role(self, role_id: int) -> dict | None:
        rows = self._query("SELECT * FROM role WHERE role_id = ?", (role_id,))
        return self._row_to_role(rows[0]) if rows else None

    def list_roles(self, status: str | None = None) -> list[dict]:
        sql = "SELECT * FROM role"
        args: tuple = ()
        if status:
            sql += " WHERE status = ?"
            args = (status,)
        sql += " ORDER BY role_id"
        return [self._row_to_role(r) for r in self._query(sql, args)]

    # ------------------------------------------------------------------ #
    # lineage (hiring bloodline)
    # ------------------------------------------------------------------ #
    def add_lineage(
        self, parent_role_id: int, child_role_id: int, reason: str | None = None
    ) -> int:
        """Record that parent hired/spawned child; returns lineage id."""
        def fn(conn):
            cur = conn.execute(
                "INSERT INTO lineage(parent_role_id, child_role_id, reason, created_at)"
                " VALUES (?,?,?,?)",
                (parent_role_id, child_role_id, reason, _now_iso()),
            )
            lid = cur.lastrowid
            return {"id": lid, "parent_role_id": parent_role_id,
                    "child_role_id": child_role_id, "reason": reason}, lid

        return self._write("lineage.add", fn)

    def lineage_parents(self, role_id: int) -> list[dict]:
        """Direct upstream: who hired this role."""
        return [dict(r) for r in self._query(
            "SELECT * FROM lineage WHERE child_role_id = ? ORDER BY id",
            (role_id,),
        )]

    def lineage_children(self, role_id: int) -> list[dict]:
        """Direct downstream: who this role hired."""
        return [dict(r) for r in self._query(
            "SELECT * FROM lineage WHERE parent_role_id = ? ORDER BY id",
            (role_id,),
        )]

    def lineage_ancestors(self, role_id: int) -> list[int]:
        """Transitive upstream role_ids (closest first), cycle-safe."""
        rows = self._query(
            """
            WITH RECURSIVE up(rid, depth) AS (
                SELECT parent_role_id, 1 FROM lineage WHERE child_role_id = ?
                UNION
                SELECT l.parent_role_id, up.depth + 1
                FROM lineage l JOIN up ON l.child_role_id = up.rid
                WHERE up.depth < 64
            )
            SELECT DISTINCT rid FROM up ORDER BY depth
            """,
            (role_id,),
        )
        return [r["rid"] for r in rows]

    def lineage_descendants(self, role_id: int) -> list[int]:
        """Transitive downstream role_ids (closest first), cycle-safe."""
        rows = self._query(
            """
            WITH RECURSIVE down(rid, depth) AS (
                SELECT child_role_id, 1 FROM lineage WHERE parent_role_id = ?
                UNION
                SELECT l.child_role_id, down.depth + 1
                FROM lineage l JOIN down ON l.parent_role_id = down.rid
                WHERE down.depth < 64
            )
            SELECT DISTINCT rid FROM down ORDER BY depth
            """,
            (role_id,),
        )
        return [r["rid"] for r in rows]

    # ------------------------------------------------------------------ #
    # messages
    # ------------------------------------------------------------------ #
    def send_message(
        self,
        from_role: int,
        to_role: int | None,
        kind: str,
        body: str,
        refs: list | dict | None = None,
    ) -> int:
        """Append an org message; returns message id.
        to_role=None means broadcast. refs may link challenges/facts."""
        if not body:
            raise OrgMemError("message body cannot be empty")

        def fn(conn):
            cur = conn.execute(
                "INSERT INTO message(from_role, to_role, kind, body, created_at, refs)"
                " VALUES (?,?,?,?,?,?)",
                (from_role, to_role, kind, body, _now_iso(),
                 json.dumps(refs if refs is not None else [], ensure_ascii=False)),
            )
            mid = cur.lastrowid
            return {"id": mid, "from_role": from_role, "to_role": to_role,
                    "kind": kind, "refs": refs}, mid

        return self._write("message.send", fn)

    @staticmethod
    def _row_to_message(row: sqlite3.Row) -> dict:
        d = dict(row)
        d["refs"] = json.loads(d.get("refs") or "[]")
        return d

    def messages_for_role(
        self, role_id: int, kind: str | None = None, limit: int | None = None
    ) -> list[dict]:
        """Messages sent by, addressed to, or broadcast-visible to a role."""
        sql = ("SELECT * FROM message WHERE (from_role = ? OR to_role = ?"
               " OR to_role IS NULL)")
        args: list = [role_id, role_id]
        if kind:
            sql += " AND kind = ?"
            args.append(kind)
        sql += " ORDER BY id"
        if limit:
            sql += " LIMIT ?"
            args.append(limit)
        return [self._row_to_message(r) for r in self._query(sql, args)]

    def list_messages(
        self, kind: str | None = None, since: str | None = None
    ) -> list[dict]:
        sql = "SELECT * FROM message WHERE 1=1"
        args: list = []
        if kind:
            sql += " AND kind = ?"
            args.append(kind)
        if since:
            sql += " AND created_at > ?"
            args.append(since)
        sql += " ORDER BY id"
        return [self._row_to_message(r) for r in self._query(sql, args)]

    # ------------------------------------------------------------------ #
    # attempts
    # ------------------------------------------------------------------ #
    def record_attempt(
        self,
        challenge_id: str,
        role_id: int,
        approach: str,
        result: str,
        evidence: str | None = None,
    ) -> int:
        """Record one solving attempt; returns attempt id.
        result: success / fail / partial (free-form allowed)."""
        if not challenge_id:
            raise OrgMemError("challenge_id cannot be empty")

        def fn(conn):
            cur = conn.execute(
                "INSERT INTO attempt(challenge_id, role_id, approach, result,"
                " evidence, created_at) VALUES (?,?,?,?,?,?)",
                (challenge_id, role_id, approach, result, evidence, _now_iso()),
            )
            aid = cur.lastrowid
            return {"id": aid, "challenge_id": challenge_id, "role_id": role_id,
                    "approach": approach, "result": result}, aid

        return self._write("attempt.record", fn)

    def attempts_for_challenge(self, challenge_id: str) -> list[dict]:
        return [dict(r) for r in self._query(
            "SELECT * FROM attempt WHERE challenge_id = ? ORDER BY id",
            (challenge_id,),
        )]

    def attempts_for_role(self, role_id: int) -> list[dict]:
        return [dict(r) for r in self._query(
            "SELECT * FROM attempt WHERE role_id = ? ORDER BY id", (role_id,)
        )]

    def attempt_summary(self, challenge_id: str) -> dict:
        """Aggregate per-challenge: counts by result + per-role breakdown."""
        rows = self._query(
            "SELECT result, COUNT(*) AS n FROM attempt WHERE challenge_id = ?"
            " GROUP BY result",
            (challenge_id,),
        )
        by_role = self._query(
            "SELECT role_id, result, COUNT(*) AS n FROM attempt"
            " WHERE challenge_id = ? GROUP BY role_id, result",
            (challenge_id,),
        )
        role_breakdown: dict[int, dict] = {}
        for r in by_role:
            role_breakdown.setdefault(r["role_id"], {})[r["result"]] = r["n"]
        return {
            "challenge_id": challenge_id,
            "total": sum(r["n"] for r in rows),
            "by_result": {r["result"]: r["n"] for r in rows},
            "by_role": role_breakdown,
        }

    # ------------------------------------------------------------------ #
    # technique cards
    # ------------------------------------------------------------------ #
    def create_technique_card(
        self,
        title: str,
        applies_to: list[str] | None = None,
        steps: list[str] | str = "",
        source: dict | None = None,
    ) -> int:
        """Distill a reusable method card; returns card id.
        source: {"attempt_ids": [...], "role_ids": [...]} etc."""
        if not title or not title.strip():
            raise OrgMemError("technique card title cannot be empty")
        steps_text = steps if isinstance(steps, str) else "\n".join(steps)

        def fn(conn):
            cur = conn.execute(
                "INSERT INTO technique_card(title, applies_to, steps, source,"
                " created_at) VALUES (?,?,?,?,?)",
                (title.strip(), json.dumps(applies_to or [], ensure_ascii=False),
                 steps_text, _json(source), _now_iso()),
            )
            cid = cur.lastrowid
            return {"id": cid, "title": title, "applies_to": applies_to or []}, cid

        return self._write("technique.create", fn)

    @staticmethod
    def _row_to_card(row: sqlite3.Row) -> dict:
        d = dict(row)
        d["applies_to"] = json.loads(d.get("applies_to") or "[]")
        d["source"] = json.loads(d.get("source") or "{}")
        return d

    def get_technique_card(self, card_id: int) -> dict | None:
        rows = self._query("SELECT * FROM technique_card WHERE id = ?", (card_id,))
        return self._row_to_card(rows[0]) if rows else None

    def technique_cards(self, tag: str | None = None) -> list[dict]:
        """List cards; optional substring match against title/applies_to."""
        if tag:
            rows = self._query(
                "SELECT * FROM technique_card WHERE title LIKE ?"
                " OR applies_to LIKE ? ORDER BY id",
                (f"%{tag}%", f"%{tag}%"),
            )
        else:
            rows = self._query("SELECT * FROM technique_card ORDER BY id")
        return [self._row_to_card(r) for r in rows]

    # ------------------------------------------------------------------ #
    # event replay
    # ------------------------------------------------------------------ #
    def replay(self, since_event_id: int = 0, limit: int | None = None) -> list[dict]:
        """Return events with event_id > since_event_id, in order.
        Payloads are JSON-parsed. Replay is total-ordered by event_id."""
        sql = "SELECT * FROM event WHERE event_id > ? ORDER BY event_id"
        args: list = [since_event_id]
        if limit:
            sql += " LIMIT ?"
            args.append(limit)
        rows = self._query(sql, args)
        return [
            {
                "event_id": r["event_id"],
                "type": r["type"],
                "payload": json.loads(r["payload"]),
                "created_at": r["created_at"],
            }
            for r in rows
        ]

    def event_count(self) -> int:
        return self._query("SELECT COUNT(*) AS n FROM event")[0]["n"]
