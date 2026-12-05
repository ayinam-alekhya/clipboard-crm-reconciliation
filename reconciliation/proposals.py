"""Translate identity evidence into local proposals under the billing SOP."""
import math
from collections import Counter

from .matching import comparable, facility_accounts

CARE_TYPES = {"Assisted Living", "Independent Living", "Memory Care", "Skilled Nursing"}


def account_facts(account):
    return {field: value for field, value in account.items() if field != "updated_at"}


def finance(account):
    values = account.get("lifetime_revenue"), account.get("outstanding_ar")
    if any(type(value) not in (int, float) or value < 0
           or (isinstance(value, float) and not math.isfinite(value)) for value in values):
        return None
    return values


def site_fields(site):
    fields = {"name": site["name"], **{f"billing_{key}": site[key] for key in
                                     ("street", "city", "state", "zip")}}
    if site.get("phone"):
        fields["phone"] = site["phone"]
    offerings = site["care_offerings"]
    if len(offerings) == 1 and offerings[0] in CARE_TYPES:
        fields["care_type"] = offerings[0]
    return fields


def patch(account, fields):
    return dict(method="PATCH", account_id=account["account_id"], fields=fields)


def create(fields, result_key=None):
    operation = dict(method="POST", resource="accounts", fields=fields)
    if result_key:
        operation["save_result_as"] = result_key
    return operation


def add(row, kind, reason, *, before=None, after=None, operations=(), evidence=None):
    row["actions"].append(dict(kind=kind, reason=reason, before=before, after=after,
                               operations=list(operations), evidence=evidence or {}))


def update_fields(site, account):
    desired = site_fields(site)
    bill = comparable(account, "billing_")
    web = comparable(site)
    changes = {}
    if account.get("name") != desired["name"]:
        changes["name"] = desired["name"]
    if web["phone"] and web["phone"] != bill["phone"]:
        changes["phone"] = desired["phone"]
    # The site provides a physical address. A differing billing address needs review.
    if "care_type" in desired and desired["care_type"] != account.get("care_type"):
        changes["care_type"] = desired["care_type"]
    return changes


def selected_actions(row, selected, parent_id, linked_targets):
    account = selected["account"]
    site = row["facility"]
    original = account_facts(account)
    changes = update_fields(site, account)
    if account.get("status") != "Active":
        add(row, "review", "Selected account is not Active. Confirm lifecycle status before changing it.", before=original)
        return
    if account.get("parent_id") == parent_id:
        if changes:
            add(row, "update", "Website differs on facility fields supported by the observed account schema.",
                before=original, after=original | changes, operations=[patch(account, changes)])
    else:
        values = finance(account)
        if values is None:
            add(row, "review", "Verify missing or invalid billing values before changing ownership.", before=original)
        elif account["account_id"] in linked_targets:
            add(row, "review", "Selected account is already a relationship target. Verify ownership history before changing its parent.",
                before=original)
        elif all(value > 0 for value in values):
            new = site_fields(site) | {"parent_id": parent_id}
            link = {"chow_current_account": {"from_result": "new_account", "field": "account_id"}}
            add(row, "chow", "Different parent and both billing balances are positive.",
                before=original, after={"old_account": original | link, "new_account": new},
                operations=[create(new, "new_account"), patch(account, link)])
        else:
            changes["parent_id"] = parent_id
            add(row, "reparent", "Different parent and the two positive-balance CHOW conditions are not both met.",
                before=original, after=original | changes, operations=[patch(account, changes)])
    if not selected["signals"]["street"] or not selected["signals"]["zip"]:
        add(row, "review", "Verify billing street and ZIP independently of the website physical address.",
            before=original, evidence={"website_street": site["street"], "website_zip": site["zip"]})
    if not row["actions"]:
        add(row, "correct", "Selected account has the correct parent and no proposed field changes.")


def duplicate_actions(row, selected, claims, parent_id, linked_targets):
    survivor = selected["account"]
    survivor_id = survivor["account_id"]
    competitors = []
    for item in row["candidates"]:
        account = item["account"]
        account_id = account["account_id"]
        signals = item["signals"]
        if (account_id == survivor_id or not signals["full_address"]
                or account.get("duplicate_of_account") or account.get("chow_current_account")):
            continue
        same_identity = signals["name"] and selected["signals"]["name"] and selected["signals"]["full_address"]
        stronger = (selected["signals"]["phone"] and not signals["phone"]
                    or survivor.get("status") == "Active" and account.get("status") == "Inactive")
        type_agrees = not account.get("care_type") or account.get("care_type") == survivor.get("care_type")
        if (same_identity and stronger and type_agrees and survivor.get("status") == "Active"
                and survivor.get("parent_id") == account.get("parent_id") == parent_id
                and finance(account) == (0, 0) and not account.get("note")
                and account_id not in linked_targets and claims[account_id] == 1):
            explanation = f"Duplicate candidate of {survivor_id}, supported by name, address and corroborating survivor evidence."
            previous_note = account.get("note") or ""
            fields = {"status": "Inactive", "duplicate_of_account": survivor_id,
                      "note": "\n".join(filter(None, (previous_note, explanation)))}
            original = account_facts(account)
            add(row, "duplicate", explanation, before=original, after=original | fields,
                operations=[patch(account, fields)], evidence={"survivor": account_facts(survivor)})
        else:
            competitors.append(account_id)
    if competitors:
        add(row, "review", "Co-addressed CRM records require ownership or duplicate review.",
            evidence={"competitor_ids": competitors})
    if len(row["actions"]) > 1:
        row["actions"] = [action for action in row["actions"] if action["kind"] != "correct"]


def classify(matches, accounts, parent_id, complete):
    linked_targets = {
        row[field] for row in accounts for field in ("duplicate_of_account", "chow_current_account")
        if row.get(field)
    }
    claims = Counter(
        item["account"]["account_id"] for row in matches for item in row["candidates"] if item["level"] >= 2
    )
    chosen = {row["selected_id"] for row in matches if row["selected_id"]}
    for row in matches:
        row["actions"] = []
        selected = next((item for item in row["candidates"]
                         if item["account"]["account_id"] == row["selected_id"]), None)
        if selected:
            selected_actions(row, selected, parent_id, linked_targets)
            duplicate_actions(row, selected, claims, parent_id, linked_targets)
        elif row["confidence"] == "missing_candidate" and complete:
            new = site_fields(row["facility"]) | {"parent_id": parent_id}
            excluded = [
                {"account": account_facts(item["account"]), "reason": item["reason"]}
                for item in row.get("excluded_candidates", [])
            ]
            evidence = {"excluded_candidates": excluded} if excluded else None
            add(row, "create", row["reason"], after=new, operations=[create(new)], evidence=evidence)
        else:
            reason = row["reason"] if complete or row["confidence"] == "review" else "Roster incomplete; verify before proposing account creation."
            add(row, "review", reason)
    unmatched = []
    for account in facility_accounts(accounts):
        account_id = account["account_id"]
        if account.get("parent_id") != parent_id or account_id in chosen:
            continue
        row = dict(account=account, actions=[])
        if account.get("chow_current_account") or account.get("duplicate_of_account"):
            row["reason"] = "Existing CHOW or duplicate source."
        elif claims[account_id]:
            row["reason"] = "Plausible alternate or unresolved facility candidate."
        elif not complete:
            row["reason"] = "Roster incomplete; absence cannot establish stale ownership."
        elif account.get("status") != "Active":
            row["reason"] = "Inactive account outside the current roster."
        else:
            row["reason"] = "Active Bellhaven account has no plausible website match. Verify ownership and status."
            add(row, "stale", row["reason"], before=account_facts(account))
        unmatched.append(row)
    return unmatched
