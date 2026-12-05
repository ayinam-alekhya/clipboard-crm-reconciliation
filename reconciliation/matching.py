"""Normalize source values and rank explainable facility candidates."""
import re
import unicodedata
from collections import Counter

from rapidfuzz import fuzz

STREET_WORDS = dict(street="st", avenue="ave", road="rd", drive="dr", boulevard="blvd",
                    court="ct", lane="ln", parkway="pkwy", highway="hwy", place="pl",
                    north="n", south="s", east="e", west="w",
                    northwest="nw", northeast="ne", southwest="sw", southeast="se")


def normalize(value):
    folded = unicodedata.normalize("NFKD", (value or "").casefold())
    plain = "".join(char for char in folded if not unicodedata.combining(char))
    return " ".join(re.findall(r"[^\W_]+", plain.replace("&", " and ").replace("'", "").replace("’", "")))


def normalize_street(value):
    text = normalize(value)
    text = re.sub(r"\bp o\b", "po", text)
    text = re.sub(r"\b([ns]) ([ew])\b", r"\1\2", text)
    return " ".join(STREET_WORDS.get(word, word) for word in text.split())


def comparable(record, prefix=""):
    phone = re.sub(r"\D", "", record.get("phone") or "")
    return {
        "name": normalize(record.get("name")),
        "street": normalize_street(record.get(prefix + "street")),
        "city": normalize(record.get(prefix + "city")),
        "state": normalize(record.get(prefix + "state")),
        "zip": (record.get(prefix + "zip") or "").strip().split("-")[0],
        "phone": phone[1:] if len(phone) == 11 and phone.startswith("1") else phone,
    }


def facility_accounts(accounts):
    parent_ids = {row.get("parent_id") for row in accounts if row.get("parent_id")}
    return [
        row for row in accounts
        if row["account_id"] not in parent_ids
        and not normalize(row.get("name")).endswith("parent account")
    ]


def candidate(site, account, crm, parent_id):
    signals = {field: bool(value) and value == crm[field] for field, value in site.items()}
    locality = signals["city"] and signals["state"]
    street = signals["street"] and locality
    address = street and signals["zip"]
    name_score = round(max(fuzz.ratio(site["name"], crm["name"]),
                           fuzz.token_sort_ratio(site["name"], crm["name"])), 1)
    phone = signals["phone"] and len(site["phone"]) >= 10
    signals.update(phone=phone, locality=locality, full_address=address,
                   parent_agrees=account.get("parent_id") == parent_id,
                   active=account.get("status") == "Active")
    if address:
        level, reason = 4, "Exact normalized street, city, state and ZIP"
    elif street and (signals["name"] or phone or name_score >= 85):
        level, reason = 3, "Exact street and locality with corroborating name or phone"
    elif locality and phone and (signals["zip"] or name_score >= 75):
        level, reason = 3, "Matching locality and phone with ZIP or name corroboration"
    elif locality and signals["zip"] and signals["name"] and crm["street"].startswith("po box "):
        level, reason = 3, "Exact name and locality; CRM uses a mailing PO Box"
    elif (signals["name"] or (locality and (signals["zip"] or name_score >= 65))
          or (signals["state"] and signals["zip"] and name_score >= 65) or phone):
        level, reason = 2, "Partial identity evidence with address or locality uncertainty"
    else:
        level, reason = 1, "Weak name or geographic evidence"
    score = round(20 * level + 0.10 * name_score + 5 * phone + 3 * signals["name"]
                  + signals["parent_agrees"] + signals["active"], 1)
    return dict(account=account, normalized=crm, signals=signals, name_similarity=name_score,
                level=level, score=score, reason=reason)


def choose(result):
    candidates = result["candidates"]
    plausible = [item for item in candidates if item["level"] >= 2]
    # A relationship on a plausible source can describe a different legal account.
    # Require a sufficiently supported current target before proposing changes.
    by_id = {item["account"]["account_id"]: item for item in plausible}
    linked = set()
    for item in plausible:
        account = item["account"]
        for field in ("chow_current_account", "duplicate_of_account"):
            target_id = account.get(field)
            if target_id:
                target = by_id.get(target_id)
                if target is None or target["level"] < 3:
                    return None, "review", f"Existing {field} points to a target without strong facility evidence."
                linked.add(target_id)
    eligible = [item for item in plausible if not any(item["account"].get(key) for key in
                ("duplicate_of_account", "chow_current_account"))]
    if linked:
        eligible = [item for item in eligible if item["account"]["account_id"] in linked]
        if len(eligible) != 1:
            return None, "review", "Existing account links conflict or require following a relationship chain."
    strong = [item for item in eligible if item["level"] >= 3]
    if not strong:
        if plausible:
            return None, "review", "Plausible competitors lack sufficient identity evidence."
        return None, "missing_candidate", "No plausible identity candidate across the full CRM population."
    best = strong[0]
    if len(strong) > 1:
        phone = [item for item in strong if item["signals"]["phone"]
                 and (item["signals"]["name"] or item["signals"]["full_address"])]
        canonical = [item for item in strong if all(item["signals"][field] for field in
                     ("name", "full_address", "parent_agrees", "active"))]
        preferred = phone if len(phone) == 1 else canonical
        if len(preferred) != 1:
            return None, "review", "Multiple strong candidates and no unique corroborating identity signal."
        best = preferred[0]
        return best["account"]["account_id"], "strong", "Multiple candidates; selected by corroborating phone or exact name, address and active Bellhaven parent."
    reason = best["reason"]
    if linked:
        reason += "; current target of an existing relationship"
    return best["account"]["account_id"], "strong", reason


def is_unrelated_namesake(site, item, linked_ids):
    account, crm, signals = item["account"], item["normalized"], item["signals"]
    return (
        signals["name"]
        and signals["active"]
        and bool(account.get("parent_id"))
        and not signals["parent_agrees"]
        and account["account_id"] not in linked_ids
        and not account.get("note")
        and all(site[key] and crm[key] and site[key] != crm[key]
                for key in ("city", "state", "street"))
        and all(re.fullmatch(r"[a-z]{2}", fields["state"])
                and re.fullmatch(r"\d{5}", fields["zip"])
                and re.fullmatch(r"\d{10}", fields["phone"])
                and re.match(r"^\d+\s+\S", fields["street"]) for fields in (site, crm))
        and site["zip"][:3] != crm["zip"][:3]
        and site["phone"][:3] != crm["phone"][:3]
    )


def match_facilities(facilities, accounts, parent_id):
    pool = [(row, comparable(row, "billing_")) for row in facility_accounts(accounts)]
    linked_ids = {account_id for row in accounts for field in ("duplicate_of_account", "chow_current_account")
                  if row.get(field) for account_id in (row["account_id"], row[field])}
    results = []
    for facility in facilities:
        site = comparable(facility)
        ranked = sorted((candidate(site, row, fields, parent_id) for row, fields in pool),
                        key=lambda row: (-row["score"], row["account"]["account_id"]))
        excluded, eligible = [], []
        for item in ranked:
            if is_unrelated_namesake(site, item, linked_ids):
                excluded.append(item | {"reason": "Exact-name namesake excluded. Active under another parent, "
                    "with a different physical street, city, state, ZIP prefix and phone area code, "
                    "and no note or CHOW or duplicate relationship linking its history."})
            else:
                eligible.append(item)
        plausible = [item for item in eligible if item["level"] >= 2]
        result = dict(facility=facility, normalized=site, candidates=plausible or eligible[:3])
        if excluded:
            result["excluded_candidates"] = excluded
        selected, confidence, reason = choose(result)
        result.update(selected_id=selected, confidence=confidence, reason=reason)
        results.append(result)
    selections = Counter(row["selected_id"] for row in results if row["selected_id"])
    for row in results:
        if selections[row["selected_id"]] > 1:
            row.update(selected_id=None, confidence="review",
                       reason="The same CRM account was selected for multiple website facilities.")
    return results
