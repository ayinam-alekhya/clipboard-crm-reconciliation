"""Execute an explicit, durable approval and verify the resulting CRM state."""
import json

from .audit import load_queue, progress, record_decision
from .locking import workflow_lock
from .matching import comparable, match_facilities
from .proposals import account_facts, finance
from .sources import CRMError, SourceError, find_parent

CREATE_FIELDS = {"name", "parent_id", "billing_street", "billing_city", "billing_state",
                 "billing_zip", "phone", "care_type"}
PATCH_FIELDS = {
    "update": {"name", "phone", "care_type"},
    "reparent": {"name", "phone", "care_type", "parent_id"},
    "duplicate": {"status", "duplicate_of_account", "note"},
    "stale": {"status", "note"},
    "chow": {"chow_current_account"},
}
RECOVERABLE = {"executing", "partial", "uncertain"}
REJECTED_HTTP = {400, 401, 403, 404, 405, 415, 422, 429}


class Stale(SourceError):
    pass


class Unverified(SourceError):
    pass


def plan(row):
    proposal = row["payload"]["proposal"]
    kind = row["kind"]
    before = proposal.get("before") or {}
    if kind == "stale" and before.get("account_id"):
        explanation = "Ownership review requested. The facility is absent from the complete Bellhaven website roster."
        fields = {"status": "Needs Review", "note": "\n".join(filter(None, (before.get("note"), explanation)))}
        return [{"method": "PATCH", "account_id": before["account_id"], "fields": fields}]
    operations = proposal["operations"]
    # Stage 2 proposed a physical-to-billing ZIP overwrite. Preserve that
    # record for audit and accept only a local disposition for legacy plans.
    if any(op["method"] == "PATCH" and "billing_zip" in op["fields"] for op in operations):
        return []
    return operations


def read_entry(database, key):
    row = next((row for row in load_queue(database)
                if (row["parent_id"], row["fingerprint"]) == key), None)
    if row is None:
        raise SourceError("Proposal is unavailable.")
    return row


def matches_fields(record, fields):
    return isinstance(record, dict) and all(key in record and record[key] == value for key, value in fields.items())


def same_facts(record, expected):
    return matches_fields(account_facts(record), expected) if isinstance(record, dict) else False


def verify_parent(client, accounts, parent_id):
    parent = find_parent(accounts)
    if parent["account_id"] != parent_id or not same_facts(client.account(parent_id), account_facts(parent)):
        raise Stale("The Bellhaven parent changed or could not be verified.")


def incoming_links(accounts, ids):
    return {(row["account_id"], field, row[field])
            for row in accounts for field in ("chow_current_account", "duplicate_of_account")
            if row.get(field) in ids}


def verify_source(client, accounts, row, expected):
    account_id = expected["account_id"]
    if not any(r["account_id"] == account_id and same_facts(r, expected) for r in accounts):
        raise Stale("The current CRM list differs from the approved account evidence.")
    record = client.account(account_id)
    if not same_facts(record, expected):
        raise Stale("The CRM account changed since the proposal was generated.")
    subject = row["payload"]["subject"]
    if row["kind"] != "stale" and subject.get("facility"):
        match, = match_facilities([subject["facility"]], accounts, row["parent_id"])
        if match["selected_id"] != subject.get("selected_id") or match["confidence"] != "strong":
            raise Stale("Latest CRM evidence no longer supports the approved identity.")
        expected_candidates = {candidate["account"]["account_id"]: candidate["account"]
                               for candidate in subject["candidates"]}
        current_candidates = {candidate["account"]["account_id"]: account_facts(candidate["account"])
                              for candidate in match["candidates"] if candidate["level"] >= 2}
        if current_candidates != expected_candidates:
            raise Stale("Potential CRM matches changed since the proposal was generated.")
    return record


def check_plan(row, operations):
    kind = row["kind"]
    expected_methods = {"create": ["POST"], "chow": ["POST", "PATCH"]}
    if [op["method"] for op in operations] != expected_methods.get(kind, ["PATCH"]):
        raise Stale("The stored operation sequence is unsupported.")
    proposal = row["payload"]["proposal"]
    before = proposal.get("before") or {}
    subject = row["payload"]["subject"]
    if kind in {"update", "reparent", "duplicate", "chow"} and subject.get("confidence") != "strong":
        raise Stale("This operation needs a strong facility identity.")
    site = subject.get("facility", {})
    for op in operations:
        fields = op["fields"]
        if not fields:
            raise Stale("The stored operation has no fields.")
        if op["method"] == "POST":
            if (not fields.keys() <= CREATE_FIELDS or fields.get("parent_id") != row["parent_id"]
                    or not all(fields.get(key) for key in ("name", "billing_street", "billing_city", "billing_state", "billing_zip"))):
                raise Stale("The create operation is missing required identity evidence or has unsupported fields.")
        elif op["account_id"] != before.get("account_id") or not fields.keys() <= PATCH_FIELDS.get(kind, set()):
            raise Stale("The stored patch target or fields are unsupported.")
        if "care_type" in fields and site.get("care_offerings") != [fields["care_type"]]:
            raise Stale("The proposed care type does not exactly match the website evidence.")
    if kind == "reparent" and operations[-1]["fields"].get("parent_id") != row["parent_id"]:
        raise Stale("The direct re-parent target differs from the approved Bellhaven parent.")


def verify_billing(row, old, fields, accounts, client):
    kind = row["kind"]
    if kind in {"chow", "reparent"}:
        values = finance(old)
        if (values is None or all(value > 0 for value in values) != (kind == "chow")
                or old.get("parent_id") == row["parent_id"] or old.get("chow_current_account")
                or old.get("duplicate_of_account") or incoming_links(accounts, {old["account_id"]})):
            raise Stale("Billing or ownership relationships no longer permit the approved operation.")
    if kind == "duplicate":
        survivor = row["payload"]["proposal"]["evidence"]["survivor"]
        if (finance(old) != (0, 0) or old.get("chow_current_account") or old.get("duplicate_of_account")
                or incoming_links(accounts, {old["account_id"]})
                or fields.get("duplicate_of_account") != survivor["account_id"]
                or fields.get("status") != "Inactive"
                or survivor["account_id"] != row["payload"]["subject"]["selected_id"]
                or survivor.get("status") != "Active"
                or survivor.get("chow_current_account") or survivor.get("duplicate_of_account")
                or survivor.get("parent_id") != row["parent_id"] or old.get("parent_id") != row["parent_id"]
                or not same_facts(client.account(survivor["account_id"]), survivor)):
            raise Stale("Duplicate safety checks failed for the loser or survivor.")
    if kind in {"duplicate", "stale"}:
        note = old.get("note") or ""
        if not fields.get("note") or (note and not fields["note"].startswith(note + "\n")):
            raise Stale("The note update would replace existing notes.")


def verify_created(client, account_id, fields, *, chow):
    record = client.account(account_id)
    if (not matches_fields(record, fields | {"account_id": account_id})
            or record.get("chow_current_account") or record.get("duplicate_of_account")
            or (chow and finance(record) != (0, 0))):
        raise Unverified("The created account does not match the approved fields or expected billing defaults.")
    return record


def recover_post(client, row, fields, baseline):
    accounts = client.accounts()
    new_rows = [record for record in accounts if record["account_id"] not in baseline]
    exact = [record for record in new_rows if matches_fields(record, fields)
             and record.get("created_by_candidate") is True]
    plausible, = match_facilities([row["payload"]["subject"]["facility"]], new_rows, row["parent_id"])
    competitors = [item for item in plausible["candidates"] if item["level"] >= 2]
    if len(exact) == 1 and len(competitors) == 1 and competitors[0]["account"] == exact[0]:
        return exact[0]["account_id"]
    raise Unverified("POST outcome remains unknown. Inspect CRM and the audit trail. No additional POST was sent.")


def approved_run(database, key, client):
    row = read_entry(database, key)
    decision = row["decision"]
    if not decision or decision["decision"] != "approved" or decision["state"] not in RECOVERABLE:
        raise SourceError("A recorded human approval in an executable state is required.")
    operations = plan(row)
    if not operations:
        raise SourceError("This disposition has no executable CRM operation.")
    kind = row["kind"]
    is_create = operations[0]["method"] == "POST"
    before = row["payload"]["proposal"].get("before")
    created_id = decision["created_id"]
    stage = decision["stage"]
    try:
        check_plan(row, operations)
        accounts = client.accounts()
        verify_parent(client, accounts, row["parent_id"])
        if is_create:
            fields = operations[0]["fields"]
            if not created_id and stage == "post_started":
                created_id = recover_post(client, row, fields, set(json.loads(decision["baseline_ids"])))
                progress(database, key, "executing", "Recovered created account from CRM", stage="created",
                         created_id=created_id, detail={"account_id": created_id})
                stage = "created"
            if not created_id:
                if kind == "chow":
                    old = verify_source(client, accounts, row, before)
                    verify_billing(row, old, operations[-1]["fields"], accounts, client)
                    if any(item["level"] >= 3 and item["account"].get("parent_id") == row["parent_id"]
                           for item in row["payload"]["subject"]["candidates"]):
                        raise Stale("A strongly matching Bellhaven account already exists. Investigate before creating a CHOW account.")
                else:
                    current, = match_facilities([row["payload"]["subject"]["facility"]], accounts, row["parent_id"])
                    if current["confidence"] != "missing_candidate":
                        raise Stale("A plausible CRM account now exists. Review it before creating anything.")
                baseline = [record["account_id"] for record in accounts]
                progress(database, key, "executing", "Attempting create", stage="post_started",
                         baseline_ids=baseline, detail=operations[0])
                stage = "post_started"
                try:
                    response = client.create_account(fields)
                except CRMError as error:
                    if error.status in REJECTED_HTTP:
                        progress(database, key, "failed", str(error), stage="post_declined")
                        return "failed"
                    response = None
                record = response.get("data", response) if isinstance(response, dict) else {}
                account_id = record.get("account_id") if isinstance(record, dict) else None
                if not isinstance(account_id, str) or not account_id.strip() or account_id in baseline:
                    account_id = recover_post(client, row, fields, set(baseline))
                created_id = account_id
                progress(database, key, "executing", "Saved created account ID", stage="created",
                         created_id=created_id, detail={"account_id": created_id})
                stage = "created"
            verify_created(client, created_id, fields, chow=kind == "chow")

        if kind != "create":
            patch = operations[-1]
            account_id = patch["account_id"]
            fields = {"chow_current_account": created_id} if kind == "chow" else patch["fields"]
            expected = before | fields
            if kind == "reparent":
                expected.pop("parent_name", None)  # Derived by CRM from parent_id.
            if stage == "patch_started" and same_facts(client.account(account_id), expected):
                progress(database, key, "applied", "Previously attempted patch verified",
                         detail={"account_id": account_id, "fields": fields})
                return "applied"
            if kind == "chow":
                old = client.account(account_id)
                if not same_facts(old, before):
                    raise Stale("The old CHOW account changed before linking. Investigate the saved new account.")
                accounts = client.accounts()
                verify_parent(client, accounts, row["parent_id"])
                verify_billing(row, old, fields, accounts, client)
                # Refetch immediately before the write after the full-list checks.
                if not same_facts(client.account(account_id), before):
                    raise Stale("The old CHOW account changed during preflight.")
            else:
                old = verify_source(client, accounts, row, before)
                verify_billing(row, old, fields, accounts, client)
            progress(database, key, "executing", "Attempting patch", stage="patch_started",
                     detail={"method": "PATCH", "account_id": account_id, "fields": fields})
            stage = "patch_started"
            try:
                client.update_account(account_id, fields)
            except CRMError as error:
                if error.status in REJECTED_HTTP:
                    progress(database, key, "partial" if created_id else "failed", str(error))
                    return "partial" if created_id else "failed"
            if not same_facts(client.account(account_id), expected):
                raise Unverified("The approved patch and preservation of the other fields could not be verified.")
            if kind == "chow":
                verify_created(client, created_id, operations[0]["fields"], chow=True)
        progress(database, key, "applied", "Verified in CRM", detail={
            "account_id": before["account_id"] if before else created_id,
            "created_account_id": created_id,
        })
        return "applied"
    except SourceError as error:
        if created_id:
            state = "partial"
        elif stage in {"post_started", "patch_started"}:
            state = "uncertain"
        else:
            state = "stale" if isinstance(error, Stale) else "failed"
        progress(database, key, state, str(error))
        return state


def require_clear_scope(database, row, key):
    subject = row["payload"]["subject"]
    site_url = subject.get("facility", {}).get("url")
    before = row["payload"]["proposal"].get("before") or {}
    target_ids = {value for value in (subject.get("selected_id"), before.get("account_id")) if value}
    for other in load_queue(database):
        if (other["parent_id"], other["fingerprint"]) == key:
            continue
        decision = other["decision"]
        if not decision or decision["state"] not in RECOVERABLE:
            continue
        other_subject = other["payload"]["subject"]
        other_before = other["payload"]["proposal"].get("before") or {}
        other_ids = {other_subject.get("selected_id"), other_before.get("account_id"), decision["created_id"]}
        other_site = other_subject.get("facility", {})
        if (target_ids & other_ids or (site_url and site_url == other_site.get("url"))
                or same_site(subject.get("facility"), other_site)):
            raise SourceError("This facility already has an unresolved execution. Review the earlier decision first.")


def same_site(left, right):
    if not left or not right:
        return False
    first, second = comparable(left), comparable(right)
    locality = all(first[key] and first[key] == second[key] for key in ("city", "state"))
    identity = any(first[key] and first[key] == second[key] for key in ("name", "street", "phone"))
    return locality and identity


def decide(database, key, decision, reason, *, client_factory=None, secret=None):
    if decision not in {"approved", "rejected"}:
        raise SourceError("Choose Approve or Reject.")
    if secret:
        reason = reason.replace(secret, "[redacted]")
    with workflow_lock(database):
        row = read_entry(database, key)
        execute = decision == "approved" and bool(plan(row))
        if execute:
            require_clear_scope(database, row, key)
            if client_factory is None:
                raise SourceError("Configure a CRM client before approving executable changes.")
            client = client_factory()
        state = record_decision(database, key, decision, reason, executable=execute)
        return approved_run(database, key, client) if execute else state


def resume(database, key, client_factory):
    with workflow_lock(database):
        row = read_entry(database, key)
        if not row["decision"] or row["decision"]["state"] not in RECOVERABLE:
            raise SourceError("This decision has no recoverable execution.")
        return approved_run(database, key, client_factory())
