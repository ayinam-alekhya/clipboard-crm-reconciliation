"""Persist proposal history and keep decided fingerprints out of the queue."""
import hashlib
import json
import sqlite3
from contextlib import closing

from .proposals import account_facts


def encode(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, allow_nan=False)


def subject_evidence(row):
    if "facility" not in row:
        return {"account": account_facts(row["account"])}
    candidates = [
        item | {"account": account_facts(item["account"])}
        for item in row["candidates"] if item["level"] >= 2
    ]
    return {
        "facility": {key: value for key, value in row["facility"].items()
                     if key not in ("scraped_at", "in_directory", "administrator", "source_urls")},
        "normalized": row["normalized"],
        "selected_id": row["selected_id"],
        "confidence": row["confidence"],
        "candidates": candidates,
    }


def proposal_fingerprint(evidence):
    proposal = evidence["proposal"]
    if proposal["kind"] == "review" and not proposal["operations"]:
        subject = evidence["subject"]
        details = proposal["evidence"]
        # For co-address and billing-address findings, the selected account's
        # phone is incidental once the same identity remains selected.
        address_issue = "competitor_ids" in details or "website_street" in details
        selected = subject.get("selected_id")
        candidates = []
        for candidate in subject.get("candidates", []):
            account = candidate["account"]
            if address_issue and account["account_id"] == selected:
                account = {key: value for key, value in account.items() if key != "phone"}
            candidates.append(account)
        subject = subject | {"candidates": sorted(candidates, key=lambda account: account["account_id"])}
        if "competitor_ids" in details:
            details = details | {"competitor_ids": sorted(details["competitor_ids"])}
        before = proposal["before"]
        if address_issue and before and before.get("account_id") == selected:
            before = {key: value for key, value in before.items() if key != "phone"}
        proposal = proposal | {"before": before, "evidence": details}
        evidence = {"subject": subject, "proposal": proposal}
    return hashlib.sha256(encode(evidence).encode()).hexdigest()


def persist(path, rows, parent_id, timestamp, complete, *, secret=None):
    entries = {}
    for row in rows:
        for action in row["actions"]:
            if action["kind"] == "correct":
                continue
            proposal = {key: value for key, value in action.items() if key not in ("fingerprint", "status")}
            evidence = {"subject": subject_evidence(row), "proposal": proposal}
            payload = encode(evidence)
            if secret and secret in payload:
                raise ValueError("A credential was detected in the proposal evidence.")
            fingerprint = proposal_fingerprint(evidence)
            entries[fingerprint] = (action, payload)

    with closing(sqlite3.connect(path, timeout=20)) as db, db:
        db.execute("""
            CREATE TABLE IF NOT EXISTS proposals (
                parent_id TEXT NOT NULL,
                fingerprint TEXT NOT NULL,
                kind TEXT NOT NULL,
                payload TEXT NOT NULL,
                status TEXT NOT NULL CHECK (status IN ('pending','approved','rejected','superseded')),
                created_at TEXT NOT NULL,
                last_seen_at TEXT NOT NULL,
                status_changed_at TEXT NOT NULL,
                PRIMARY KEY (parent_id, fingerprint)
            )
        """)
        db.execute("BEGIN IMMEDIATE")
        current = dict(db.execute(
            "SELECT fingerprint, status FROM proposals WHERE parent_id = ?", (parent_id,)
        ))
        # Resolve legacy review hashes without changing keys referenced by
        # decisions or execution events. A decided row wins over a duplicate.
        review_keys = {}
        for old_key, payload in db.execute("""
            SELECT fingerprint, payload FROM proposals
            WHERE parent_id = ? AND kind = 'review'
            ORDER BY CASE status WHEN 'approved' THEN 0 WHEN 'rejected' THEN 0
                                 WHEN 'pending' THEN 1 ELSE 2 END,
                     status_changed_at DESC, fingerprint
        """, (parent_id,)):
            review_keys.setdefault(proposal_fingerprint(json.loads(payload)), old_key)
        for fingerprint, (action, payload) in entries.items():
            if action["kind"] == "review":
                fingerprint = review_keys.get(fingerprint, fingerprint)
            previous = current.pop(fingerprint, None)
            if previous is None:
                db.execute("INSERT INTO proposals VALUES (?, ?, ?, ?, 'pending', ?, ?, ?)",
                           (parent_id, fingerprint, action["kind"], payload, timestamp, timestamp, timestamp))
            elif previous == "superseded":
                db.execute("""
                    UPDATE proposals SET status = 'pending', last_seen_at = ?, status_changed_at = ?
                    WHERE parent_id = ? AND fingerprint = ?
                """, (timestamp, timestamp, parent_id, fingerprint))
            else:
                db.execute("UPDATE proposals SET last_seen_at = ? WHERE parent_id = ? AND fingerprint = ?",
                           (timestamp, parent_id, fingerprint))
            action.update(fingerprint=fingerprint, status=previous if previous in ("approved", "rejected") else "pending")
        for fingerprint, status in current.items():
            if status == "pending":
                db.execute("""
                    UPDATE proposals SET status = 'superseded', status_changed_at = ?
                    WHERE parent_id = ? AND fingerprint = ? AND (? OR kind IN ('stale', 'create'))
                """, (timestamp, parent_id, fingerprint, complete))
