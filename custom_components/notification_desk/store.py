"""SQLite transactions for the desk. All access runs off the HA event loop."""

import hashlib
import json
import sqlite3
from contextlib import closing
from pathlib import Path

HOUSE = "household"
ACTIVE = ("pending", "snoozed")
PRIORITIES = ("minimum", "low", "medium", "high", "critical")
SCHEMA = """
CREATE TABLE IF NOT EXISTS messages (
    id TEXT PRIMARY KEY, fingerprint TEXT NOT NULL, created REAL NOT NULL,
    title TEXT NOT NULL, message TEXT NOT NULL, priority TEXT NOT NULL,
    expires REAL, clear_on_read INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS copies (
    id TEXT REFERENCES messages ON DELETE CASCADE, audience TEXT,
    status TEXT NOT NULL DEFAULT 'pending', read INTEGER NOT NULL DEFAULT 0,
    revision INTEGER NOT NULL DEFAULT 1, wake REAL, changed REAL NOT NULL,
    delivery TEXT, reminder TEXT, attempt TEXT,
    PRIMARY KEY (id, audience)
);
CREATE INDEX IF NOT EXISTS inbox ON copies(audience,status);
PRAGMA user_version=1;
"""
SELECT = """SELECT id AS notification_id, audience, created, title, message, priority,
expires, clear_on_read, status, read, revision, wake, changed, delivery, reminder, attempt
FROM messages JOIN copies USING(id)"""


class Invalid(ValueError):
    """A stale, ambiguous or invalid operation."""


class Store:
    def __init__(self, path):
        self.path = Path(path)

    def transact(self, method, *args):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(self.path)) as db, db:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA foreign_keys=ON")
            if method == "init":
                if db.execute("PRAGMA user_version").fetchone()[0] > 1:
                    raise Invalid("Unsupported database version")
                db.executescript(SCHEMA)
                return
            db.execute("BEGIN IMMEDIATE")
            return getattr(self, method)(db, *args)

    def create(self, db, data, now):
        key = data["notification_id"]
        fingerprint = hashlib.sha256(
            json.dumps(data, sort_keys=True).encode()
        ).hexdigest()
        previous = db.execute(
            "SELECT fingerprint FROM messages WHERE id=?", (key,)
        ).fetchone()
        if previous:
            if previous[0] != fingerprint:
                raise Invalid("This ID already exists. Use update or a new ID.")
            return []
        db.execute(
            "INSERT INTO messages VALUES (?,?,?,?,?,?,?,?)",
            (
                key,
                fingerprint,
                now,
                data["title"],
                data["message"],
                data["priority"],
                now + data["expires_in"] if data.get("expires_in") else None,
                data["clear_on_read"],
            ),
        )
        for audience in data["audience"]:
            db.execute(
                "INSERT INTO copies (id,audience,changed,delivery) VALUES (?,?,?,?)",
                (key, audience, now, data.get("delivery")),
            )
        return self.rows(db, "id=?", (key,))

    def rows(self, db, where, args):
        return [dict(r) for r in db.execute(SELECT + " WHERE " + where, args)]

    def visible(self, db, person, history):
        state = "NOT IN" if history else "IN"
        rows = self.rows(
            db,
            f"audience IN (?,?) AND status {state} ('pending','snoozed')",
            (HOUSE, person),
        )
        if history:
            return sorted(rows, key=lambda r: -r["changed"])
        return sorted(
            rows, key=lambda r: (-PRIORITIES.index(r["priority"]), r["created"])
        )

    def change(self, db, action, targets, now, data):
        """Check all revisions before committing a batch. Never mutate a closed row."""
        if (
            action == "update"
            and targets
            and db.execute(
                "SELECT 1 FROM copies WHERE id=? AND status NOT IN ('pending','snoozed')",
                (targets[0][0],),
            ).fetchone()
        ):
            raise Invalid("A recipient has already closed this notification.")
        changed = []
        for key, audience, revision in targets:
            args = (key, audience)
            row = self.rows(
                db, "id=? AND audience=? AND status IN ('pending','snoozed')", args
            )
            if not row or row[0]["revision"] != revision:
                raise Invalid("Message unavailable or changed. Refresh and try again.")
            r = row[0]
            status, read, wake = r["status"], r["read"], r["wake"]
            reminder = r["reminder"]
            if action == "read":
                if read:
                    continue
                read = 1
                if r["clear_on_read"]:
                    status = "acknowledged"
            elif action == "snooze":
                wake = now + data["duration"]
                if r["expires"] and wake >= r["expires"]:
                    raise Invalid("Snooze must end before expiry.")
                status, reminder = "snoozed", None
            elif action == "resume":
                if status != "snoozed":
                    raise Invalid("This item is not snoozed.")
                status, wake = "pending", None
                reminder = "queued" if r["delivery"] else None
            elif action == "update":
                # A message update affects every active copy, never its audience.
                db.execute(
                    "UPDATE messages SET message=?,title=? WHERE id=?",
                    (data["message"], data.get("title", r["title"]), key),
                )
                read = 0
            elif action in ("acknowledge", "dismiss", "expire"):
                status = {
                    "acknowledge": "acknowledged",
                    "dismiss": "dismissed",
                    "expire": "expired",
                }[action]
            else:
                raise Invalid("Unknown action")
            if status not in ACTIVE:
                wake, reminder = None, None
            db.execute(
                """UPDATE copies SET status=?,read=?,wake=?,changed=?,revision=revision+1,
                       reminder=? WHERE id=? AND audience=?""",
                (status, read, wake, now, reminder, *args),
            )
            changed.extend(self.rows(db, "id=? AND audience=?", args))
        return changed

    def tick(self, db, now, days):
        expired = self.rows(
            db, "status IN ('pending','snoozed') AND expires<=?", (now,)
        )
        changes = self.change(db, "expire", keys(expired), now, {})
        due = self.rows(db, "status='snoozed' AND wake<=?", (now,))
        changes += self.change(db, "resume", keys(due), now, {})
        db.execute(
            """DELETE FROM messages WHERE id IN
            (SELECT id FROM copies GROUP BY id HAVING max(changed)<?
            AND sum(status IN ('pending','snoozed'))=0)""",
            (now - days * 86400,),
        )
        return changes

    def schedule(self, db):
        deadlines = db.execute("""SELECT min(wake),min(expires) FROM messages JOIN copies USING(id)
            WHERE status IN ('pending','snoozed')""").fetchone()
        return [v for v in deadlines if v is not None], self.rows(
            db, "reminder='queued'", ()
        )

    def dispatch(self, db, row, state, attempt):
        return db.execute(
            "UPDATE copies SET reminder=?,attempt=? WHERE id=? AND audience=? AND revision=?",
            (state, attempt, row["notification_id"], row["audience"], row["revision"]),
        ).rowcount


def keys(rows):
    return [(r["notification_id"], r["audience"], r["revision"]) for r in rows]
