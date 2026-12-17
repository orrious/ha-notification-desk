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
CREATE TABLE IF NOT EXISTS attempts (
    id TEXT, audience TEXT, revision INTEGER, started REAL, outcome TEXT NOT NULL,
    send_id TEXT, PRIMARY KEY(id,audience,revision),
    FOREIGN KEY(id,audience) REFERENCES copies(id,audience) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS send_lookup ON attempts(send_id);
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
                version = db.execute("PRAGMA user_version").fetchone()[0]
                if version > 2:
                    raise Invalid("Unsupported database version")
                db.executescript("BEGIN IMMEDIATE;" + SCHEMA)
                if version < 2:
                    db.execute(
                        "ALTER TABLE copies ADD COLUMN content_rev INTEGER NOT NULL DEFAULT 1"
                    )
                    # Older copies lack edit history. Preserve the last known ID for
                    # display, but avoid authorizing acknowledgments of stale text.
                    db.execute("""INSERT INTO attempts
                        SELECT id,audience,0,NULL,coalesce(reminder,'unknown'),attempt
                        FROM copies WHERE attempt IS NOT NULL""")
                    db.execute(
                        "UPDATE copies SET content_rev=revision WHERE revision>1"
                    )
                db.execute("PRAGMA user_version=2")
                return
            db.execute("BEGIN IMMEDIATE")
            return getattr(self, method)(db, *args)

    def create(self, db, data, now):
        key = data["notification_id"]
        if db.execute("SELECT 1 FROM attempts WHERE send_id=?", (key,)).fetchone():
            raise Invalid("This send already belongs to a notification.")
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
                "INSERT INTO copies (id,audience,changed,delivery,wake) VALUES (?,?,?,?,?)",
                (
                    key,
                    audience,
                    now,
                    data.get("delivery"),
                    now + data["remind_in"] if data.get("remind_in") else None,
                ),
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
        by_copy = {(r["notification_id"], r["audience"]): r for r in rows}
        for row in rows:
            row["deliveries"] = []
        for attempt in db.execute(
            f"""SELECT id,audience,started,outcome FROM attempts
                JOIN copies USING(id,audience) WHERE audience IN (?,?)
                AND status {state} ('pending','snoozed') ORDER BY attempts.revision""",
            (HOUSE, person),
        ):
            by_copy[attempt["id"], attempt["audience"]]["deliveries"].append(
                {"time": attempt["started"], "outcome": attempt["outcome"]}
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
            elif action in ("resume", "due"):
                if action == "resume" and status != "snoozed":
                    raise Invalid("This item is not snoozed.")
                status, wake = "pending", None
                reminder = "queued" if action == "due" and r["delivery"] else None
            elif action == "update":
                db.execute(
                    "UPDATE copies SET content_rev=revision+1 WHERE id=? AND audience=?",
                    args,
                )
                reminder = None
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
        due = self.rows(db, "status IN ('pending','snoozed') AND wake<=?", (now,))
        changes += self.change(db, "due", keys(due), now, {})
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

    def claim(self, db, row, now):
        args = (row["notification_id"], row["audience"], row["revision"])
        if not db.execute(
            """UPDATE copies SET reminder='unconfirmed',attempt=NULL
                WHERE id=? AND audience=? AND revision=? AND reminder='queued'
                AND status='pending'""",
            args,
        ).rowcount:
            return False
        db.execute(
            "INSERT INTO attempts VALUES (?,?,?,?,'unconfirmed',NULL)", (*args, now)
        )
        return True

    def current(self, db, row, now):
        # Reading without clearing changes the UI revision but leaves the send due.
        return (
            db.execute(
                """SELECT 1 FROM copies JOIN messages USING(id)
               WHERE id=? AND audience=? AND status='pending'
               AND reminder='unconfirmed' AND (expires IS NULL OR expires>?)
               AND ?=(SELECT max(revision) FROM attempts WHERE id=copies.id
                      AND audience=copies.audience)""",
                (*keys([row])[0][:2], now, row["revision"]),
            ).fetchone()
            is not None
        )

    def dispatch(self, db, row, state, attempt):
        # Record late responses even when another snooze or an ACK won the race.
        args = (row["notification_id"], row["audience"], row["revision"])
        db.execute(
            """UPDATE attempts SET outcome=?,send_id=?
                    WHERE id=? AND audience=? AND revision=?""",
            (state, attempt, *args),
        )
        return db.execute(
            """UPDATE copies SET reminder=?,attempt=?
            WHERE id=? AND audience=? AND reminder='unconfirmed'
            AND ?=(SELECT max(revision) FROM attempts WHERE id=copies.id
                   AND audience=copies.audience)""",
            (state, attempt, *args),
        ).rowcount

    def linked(self, db, send_id, person):
        # Reject ambiguous IDs even if the other owner is outside the caller's scope.
        owners = db.execute(
            """SELECT id FROM messages WHERE id=?
                  UNION SELECT id FROM attempts WHERE send_id=?""",
            (send_id, send_id),
        ).fetchall()
        if len(owners) != 1:
            return []
        return self.rows(
            db,
            """id=? AND audience IN (?,?) AND status IN ('pending','snoozed')
            AND ((id=? AND content_rev=1) OR EXISTS (
                SELECT 1 FROM attempts a WHERE a.id=copies.id AND a.audience=copies.audience
                AND a.send_id=? AND a.revision>=copies.content_rev))""",
            (owners[0][0], HOUSE, person, send_id, send_id),
        )


def keys(rows):
    return [(r["notification_id"], r["audience"], r["revision"]) for r in rows]
