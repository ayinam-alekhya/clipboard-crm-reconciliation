"""Add a decision and execution ledger alongside the Stage 2 proposal table."""
import json
import sqlite3
from contextlib import closing, contextmanager

from .sources import SourceError, utc_now
from .storage import encode

SCHEMA = """
CREATE TABLE IF NOT EXISTS decisions (
    parent_id TEXT NOT NULL,
    fingerprint TEXT NOT NULL,
    decision TEXT NOT NULL,
    reason TEXT NOT NULL,
    decided_at TEXT NOT NULL,
    state TEXT NOT NULL,
    stage TEXT NOT NULL DEFAULT 'ready',
    created_id TEXT,
    baseline_ids TEXT,
    message TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL,
    PRIMARY KEY(parent_id, fingerprint),
    FOREIGN KEY(parent_id, fingerprint) REFERENCES proposals(parent_id, fingerprint)
);
CREATE TABLE IF NOT EXISTS execution_events (
    event_id INTEGER PRIMARY KEY,
    parent_id TEXT NOT NULL,
    fingerprint TEXT NOT NULL,
    occurred_at TEXT NOT NULL,
    event TEXT NOT NULL,
    detail TEXT NOT NULL,
    FOREIGN KEY(parent_id, fingerprint) REFERENCES decisions(parent_id, fingerprint)
);
"""


@contextmanager
def transaction(path):
    with closing(sqlite3.connect(path, timeout=20)) as db, db:
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys = ON")
        db.executescript(SCHEMA)
        db.execute("BEGIN IMMEDIATE")
        yield db


def load_queue(path):
    if not path.exists():
        return []
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=20)) as db:
        db.row_factory = sqlite3.Row
        rows = {}
        if table_exists(db, "proposals"):
            for row in db.execute("SELECT * FROM proposals ORDER BY created_at DESC, fingerprint"):
                proposal = dict(row)
                proposal["payload"] = json.loads(proposal["payload"])
                proposal.update(decision=None, events=[])
                rows[(row["parent_id"], row["fingerprint"])] = proposal
        if table_exists(db, "decisions"):
            for row in db.execute("SELECT * FROM decisions"):
                rows[(row["parent_id"], row["fingerprint"])]["decision"] = dict(row)
            for row in db.execute("SELECT * FROM execution_events ORDER BY event_id"):
                event = dict(row)
                event["detail"] = json.loads(event["detail"])
                rows[(row["parent_id"], row["fingerprint"])]["events"].append(event)
    return list(rows.values())


def table_exists(db, name):
    return db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)).fetchone() is not None


def record_decision(path, key, decision, reason, *, executable):
    state = "executing" if decision == "approved" and executable else (
        "recorded" if decision == "approved" else "rejected"
    )
    now = utc_now()
    with transaction(path) as db:
        proposal = db.execute("SELECT * FROM proposals WHERE parent_id=? AND fingerprint=?", key).fetchone()
        if proposal is None or proposal["status"] != "pending":
            raise SourceError("Proposal is no longer pending. Refresh the review queue.")
        db.execute("UPDATE proposals SET status=?, status_changed_at=? WHERE parent_id=? AND fingerprint=?",
                   (decision, now, *key))
        db.execute("""INSERT INTO decisions (parent_id,fingerprint,decision,reason,decided_at,state,updated_at)
                      VALUES (?,?,?,?,?,?,?)""", (*key, decision, reason, now, state, now))
        return state


def progress(path, key, state, message, *, stage=None, created_id=None, baseline_ids=None, detail=None):
    now = utc_now()
    with transaction(path) as db:
        db.execute("""
            UPDATE decisions SET state=?, message=?, updated_at=?,
              stage=COALESCE(?, stage), created_id=COALESCE(?, created_id),
              baseline_ids=COALESCE(?, baseline_ids)
            WHERE parent_id=? AND fingerprint=?
        """, (state, message, now, stage, created_id,
              encode(baseline_ids) if baseline_ids is not None else None, *key))
        db.execute("""
            INSERT INTO execution_events (parent_id,fingerprint,occurred_at,event,detail)
            VALUES (?,?,?,?,?)
        """, (*key, now, message, encode(detail if detail is not None else {})))
