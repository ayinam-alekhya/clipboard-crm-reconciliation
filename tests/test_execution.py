import json
from copy import deepcopy

import pytest
import requests

from reconciliation.audit import load_queue
from reconciliation.execution import approved_run, decide, plan, resume
from reconciliation.locking import workflow_lock
from reconciliation.sources import CRMClient, SourceError
from reconciliation.storage import persist

from test_reconciliation import PARENT, STAMP, account, reconcile


class Sandbox:
    """Exercises CRMClient against mocked HTTP responses."""
    def __init__(self, records=()):
        self.rows = {row["account_id"]: deepcopy(row) for row in (PARENT, *records)}
        self.writes = []
        self.post = "success"
        self.patch = "success"
        self.read_error = None

    def request(self, method, url, **kwargs):
        assert kwargs["headers"]["Authorization"] == "Bearer mock-stage-three-token"
        assert kwargs["allow_redirects"] is False
        account_id = url.split("/accounts", 1)[1].strip("/")
        if method == "GET":
            if self.read_error:
                return self.response(self.read_error, {})
            if account_id:
                return self.response(200, self.rows[account_id])
            rows = list(self.rows.values())
            return self.response(200, {"data": rows, "page": 1, "page_size": 50, "total": len(rows)})
        fields = deepcopy(kwargs["json"])
        self.writes.append((method, account_id, fields))
        if method == "POST":
            if isinstance(self.post, int):
                return self.response(self.post, {"detail": "do not persist upstream diagnostics"})
            if self.post == "lost-before":
                raise requests.Timeout
            record = fields | {"account_id": "NEW", "created_by_candidate": True, "status": "Active",
                               "lifetime_revenue": 0, "outstanding_ar": 0, "note": "",
                               "chow_current_account": "", "duplicate_of_account": ""}
            self.rows["NEW"] = record
            if self.post == "lost-after":
                raise requests.Timeout
            return self.response(201, record)
        assert method == "PATCH"
        if isinstance(self.patch, int):
            return self.response(self.patch, {"detail": "do not persist upstream diagnostics"})
        if self.patch != "ignored":
            self.rows[account_id].update(fields)
        if self.patch == "lost-after":
            raise requests.Timeout
        return self.response(200, self.rows[account_id])

    @staticmethod
    def response(status, body):
        response = requests.Response()
        response.status_code = status
        response._content = json.dumps(body).encode()
        return response

    def client(self):
        return CRMClient("https://crm.example.com", "mock-stage-three-token", self, allow_writes=True)


def queue(tmp_path, records, kind, facilities=None):
    database = tmp_path / "proposals.sqlite3"
    result = reconcile(records, facilities)
    persist(database, result["facilities"] + result["unmatched_bellhaven_accounts"], "P1", STAMP, True)
    row = next(row for row in load_queue(database) if row["kind"] == kind)
    return database, ("P1", row["fingerprint"])


def lookup(database, key):
    return next(row for row in load_queue(database) if row["fingerprint"] == key[1])


def approve(database, key, api):
    return decide(database, key, "approved", "Reviewed supporting evidence", client_factory=api.client)


def chow_original():
    return account(parent_id="P2", lifetime_revenue=140, outstanding_ar=20, note="Keep billing history")


def test_approval_required_rejection_and_repeat(tmp_path):
    records = [account(parent_id="P2")]
    api = Sandbox(records)
    db, key = queue(tmp_path, records, "reparent")
    with pytest.raises(SourceError, match="human approval"):
        approved_run(db, key, api.client())
    with pytest.raises(SourceError, match="recoverable"):
        resume(db, key, api.client)
    assert decide(db, key, "rejected", "Keep current parent", client_factory=api.client) == "rejected"
    with pytest.raises(SourceError, match="no longer pending"):
        approve(db, key, api)
    queue(tmp_path, records, "reparent")
    assert lookup(db, key)["decision"]["reason"] == "Keep current parent"
    assert lookup(db, key)["status"] == "rejected"
    assert not api.writes


def test_overlapping_workflow_cannot_claim_approval(tmp_path):
    original = account(parent_id="P2")
    api = Sandbox([original])
    db, key = queue(tmp_path, [original], "reparent")
    with workflow_lock(db), pytest.raises(SourceError, match="in progress"):
        approve(db, key, api)
    assert not api.writes
    assert lookup(db, key)["status"] == "pending"


def test_review_disposition_requires_no_crm_client(tmp_path):
    record = account(billing_street="PO Box 150")
    db, key = queue(tmp_path, [record], "review")
    assert decide(db, key, "approved", "Verify billing with the facility") == "recorded"
    assert not lookup(db, key)["events"]


@pytest.mark.parametrize(("revenue", "ar"), [(0, 0), (100, 0), (0, 100)])
def test_direct_reparent_and_verified_execution(tmp_path, revenue, ar):
    original = account(parent_id="P2", lifetime_revenue=revenue, outstanding_ar=ar, note="Keep note")
    api = Sandbox([original])
    db, key = queue(tmp_path, [original], "reparent")
    assert approve(db, key, api) == "applied"
    assert api.writes == [("PATCH", "A1", {"parent_id": "P1"})]
    assert api.rows["A1"] == original | {"parent_id": "P1"}
    with pytest.raises(SourceError, match="no longer pending"):
        approve(db, key, api)
    regenerated = reconcile([api.rows["A1"]])
    persist(db, regenerated["facilities"], "P1", STAMP, True)
    assert len(load_queue(db)) == 1
    assert lookup(db, key)["decision"]["state"] == "applied"


def test_chow_preserves_old_record_and_verifies_both(tmp_path):
    original = chow_original()
    api = Sandbox([original])
    db, key = queue(tmp_path, [original], "chow")
    assert approve(db, key, api) == "applied"
    assert api.rows["A1"] == original | {"chow_current_account": "NEW"}
    assert api.writes[0][0] == "POST"
    assert "lifetime_revenue" not in api.writes[0][2] and "outstanding_ar" not in api.writes[0][2]
    assert api.writes[1] == ("PATCH", "A1", {"chow_current_account": "NEW"})
    assert lookup(db, key)["decision"]["created_id"] == "NEW"
    aftermath = reconcile([api.rows["A1"], api.rows["NEW"]])
    assert aftermath["counts"]["duplicate"] == aftermath["counts"]["chow"] == 0


def test_partial_chow_saves_id_before_patch_and_retry_only_links(tmp_path):
    original = chow_original()
    api = Sandbox([original])
    api.patch = 422
    db, key = queue(tmp_path, [original], "chow")
    assert approve(db, key, api) == "partial"
    row = lookup(db, key)
    assert row["decision"]["created_id"] == "NEW"
    assert api.rows["A1"] == original
    assert [event["event"] for event in row["events"]][:3] == [
        "Attempting create", "Saved created account ID", "Attempting patch",
    ]
    api.patch = "success"
    assert resume(db, key, api.client) == "applied"
    assert [call[0] for call in api.writes] == ["POST", "PATCH", "PATCH"]


@pytest.mark.parametrize("kind", ["create", "chow"])
def test_ambiguous_post_recovery_never_posts_twice(tmp_path, kind):
    records = [] if kind == "create" else [chow_original()]
    api = Sandbox(records)
    api.post = "lost-after"
    db, key = queue(tmp_path, records, kind)
    assert approve(db, key, api) == "applied"
    assert lookup(db, key)["decision"]["created_id"] == "NEW"
    assert [call[0] for call in api.writes].count("POST") == 1


def test_unresolved_post_blocks_new_post_even_when_record_is_absent(tmp_path):
    api = Sandbox()
    api.post = "lost-before"
    db, key = queue(tmp_path, [], "create")
    assert approve(db, key, api) == "uncertain"
    assert resume(db, key, api.client) == "uncertain"
    assert len(api.writes) == 1


def test_existing_candidate_blocks_account_creation(tmp_path):
    api = Sandbox([account()])
    db, key = queue(tmp_path, [], "create")
    assert approve(db, key, api) == "stale"
    assert not api.writes


@pytest.mark.parametrize("change", [
    {"parent_id": "P1"}, {"name": "Other account"}, {"outstanding_ar": 0},
    {"lifetime_revenue": None}, {"duplicate_of_account": "OTHER"}, {"note": "New note"},
])
def test_material_changes_prevent_chow(tmp_path, change):
    original = chow_original()
    api = Sandbox([original | change])
    db, key = queue(tmp_path, [original], "chow")
    assert approve(db, key, api) == "stale"
    assert not api.writes


@pytest.mark.parametrize("http_status", [400, 401, 403, 422])
def test_validation_and_authentication_failures_are_audited(tmp_path, http_status):
    api = Sandbox()
    api.post = http_status
    db, key = queue(tmp_path, [], "create")
    assert approve(db, key, api) == "failed"
    row = lookup(db, key)
    assert str(http_status) in row["decision"]["message"]
    assert "upstream diagnostics" not in json.dumps(row)
    assert "mock-stage-three-token" not in json.dumps(row)
    with pytest.raises(SourceError, match="recoverable"):
        resume(db, key, api.client)
    assert len(api.writes) == 1


def test_preflight_auth_failure_makes_no_write(tmp_path):
    api = Sandbox()
    api.read_error = 401
    db, key = queue(tmp_path, [], "create")
    assert approve(db, key, api) == "failed"
    assert not api.writes


def test_success_response_without_write_is_not_applied(tmp_path):
    original = account(parent_id="P2")
    api = Sandbox([original])
    api.patch = "ignored"
    db, key = queue(tmp_path, [original], "reparent")
    assert approve(db, key, api) == "uncertain"
    assert lookup(db, key)["decision"]["state"] == "uncertain"
    api.patch = "success"
    assert resume(db, key, api.client) == "applied"


def test_duplicate_resolution_verifies_survivor_and_preserves_loser_fields(tmp_path):
    winner = account()
    loser = account("A2", phone="330-555-0101")
    api = Sandbox([winner, loser])
    db, key = queue(tmp_path, [winner, loser], "duplicate")
    assert approve(db, key, api) == "applied"
    assert api.rows["A1"] == winner
    assert api.rows["A2"]["status"] == "Inactive"
    assert api.rows["A2"]["duplicate_of_account"] == "A1"
    assert api.rows["A2"]["lifetime_revenue"] == 0


def test_stale_ownership_appends_notes_and_changes_only_review_status(tmp_path):
    original = account(note="Prior contact history")
    api = Sandbox([original])
    # Use a complete roster whose only site is unrelated to this CRM account.
    from test_reconciliation import facility
    sites = [facility(name="Other", city="Toledo", state="OH", zip="43612", phone="", street="1 Maple Ave")]
    db, key = queue(tmp_path, [original], "stale", sites)
    assert approve(db, key, api) == "applied"
    fields = api.writes[0][2]
    assert fields["status"] == "Needs Review"
    assert fields["note"].startswith(original["note"] + "\n")
    assert api.rows["A1"] == original | fields


def test_legacy_zip_patch_and_po_box_are_review_only(tmp_path):
    assert plan({"kind": "update", "payload": {"proposal": {
        "operations": [{"method": "PATCH", "fields": {"billing_zip": "44101"}}],
    }}}) == []
    for record in [account(billing_zip="44234"), account(billing_street="PO Box 150")]:
        proposal = reconcile([record])["facilities"][0]["actions"]
        assert [action["kind"] for action in proposal] == ["review"]
        assert proposal[0]["operations"] == []
