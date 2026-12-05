"""Run with python -m reconciliation."""
import argparse
import json
import math
from collections import Counter
from pathlib import Path
from tempfile import NamedTemporaryFile

from .locking import workflow_lock
from .matching import match_facilities
from .proposals import classify
from .sources import CRMClient, SourceError, config, find_parent, scrape
from .storage import persist

LABELS = {
    "correct": "Correct matches",
    "update": "Facility updates",
    "reparent": "Direct re-parenting",
    "chow": "CHOW operations",
    "create": "New CRM accounts",
    "duplicate": "Duplicate resolutions",
    "stale": "Potential stale ownership",
    "review": "Manual review findings",
}


def baseline(output):
    lengths = [0]
    for name, field in [("website-facilities.json", "facilities"), ("reconciliation.json", "facilities")]:
        try:
            data = json.loads((output / name).read_text())
            if data.get("website_complete", True):
                lengths.append(len(data[field]))
            previous_count = data.get("website_baseline_count")
            if type(previous_count) is int and previous_count > 0:
                lengths.append(previous_count)
        except (OSError, ValueError, KeyError, TypeError):
            continue
    return max(lengths)


def atomic_write(path, content):
    with NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as temp:
        temp.write(content)
    Path(temp.name).replace(path)


def reconcile(roster, accounts):
    # Treat non-finite JSON extensions as invalid finance rather than failing
    # when trying to save the resulting manual-review finding.
    accounts = [
        {key: str(value) if isinstance(value, float) and not math.isfinite(value) else value
         for key, value in account.items()}
        for account in accounts
    ]
    parent = find_parent(accounts)
    parent_id = parent["account_id"]
    matches = match_facilities(roster.facilities, accounts, parent_id)
    unmatched = classify(matches, accounts, parent_id, roster.complete)
    counts = Counter(action["kind"] for row in matches + unmatched for action in row["actions"])
    return dict(scraped_at=roster.scraped_at, website_complete=roster.complete,
                website_errors=roster.errors, directory_pages=roster.pages, parent=parent,
                website_facility_count=len(matches), crm_account_count=len(accounts),
                unresolved_facility_count=sum(row["confidence"] == "review" for row in matches),
                counts={kind: counts[kind] for kind in LABELS},
                facilities=matches, unmatched_bellhaven_accounts=unmatched)


def pretty_value(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True)


def action_lines(actions):
    lines = []
    for action in actions:
        status = f" ({action['status']})" if action.get("status") else ""
        lines.append(f"- **{LABELS[action['kind']]}{status}.** {action['reason']}")
        if action.get("status") in ("approved", "rejected"):
            continue
        before = action["before"] or {}
        for operation in action["operations"]:
            fields = operation["fields"]
            if operation["method"] == "POST":
                lines.append(f"  - Create with `{pretty_value(fields)}`.")
            else:
                parts = [f"`{key}` {pretty_value(before.get(key))} → {pretty_value(value)}"
                         for key, value in fields.items()]
                lines.append(f"  - Update `{operation['account_id']}` · " + "; ".join(parts))
        if action["kind"] == "stale":
            lines.append(f"  - Lifetime revenue {before.get('lifetime_revenue')}, outstanding A/R {before.get('outstanding_ar')}.")
        if action["kind"] == "chow":
            lines.append(f"  - Old account stays under `{before['parent_id']}`. Lifetime revenue {before['lifetime_revenue']}, outstanding A/R {before['outstanding_ar']}.")
    return lines


def report(result):
    lines = [
        "# Bellhaven reconciliation", "",
        f"Scraped {result['scraped_at']} · Bellhaven parent `{result['parent']['account_id']}`.",
        f"Website roster {'passed' if result['website_complete'] else 'failed'} completeness checks.",
        "", "## Counts", "",
        f"- Website facilities · {result['website_facility_count']}",
        f"- CRM accounts · {result['crm_account_count']}",
        f"- Unresolved facility identities · {result['unresolved_facility_count']}",
        *[f"- {label} · {result['counts'][kind]}" for kind, label in LABELS.items()],
        "", "A facility can have more than one finding. Counts describe current evidence. "
        "Operations shown below are pending local proposals.",
    ]
    if result["website_errors"]:
        lines += ["", "## Website completeness issues", ""] + [f"- {error}" for error in result["website_errors"]]
    lines += ["", "## Facility-by-facility findings"]
    for row in result["facilities"]:
        facility = row["facility"]
        lines += [
            "", f"### {facility['name']}", "",
            f"{facility['street']}, {facility['city']}, {facility['state']} {facility['zip']} · "
            f"{', '.join(facility['care_offerings'])}. [Website detail]({facility['url']})",
            "", f"Selected account · `{row['selected_id'] or 'None'}` · {row['confidence']}. {row['reason']}", "",
            *action_lines(row["actions"]),
        ]
        for item in row["candidates"]:
            account = item["account"]
            signals = ", ".join(key for key, value in item["signals"].items() if value)
            label = "Selected evidence" if account["account_id"] == row["selected_id"] else "Alternative"
            parent = account.get("parent_name") or "No parent"
            lines.append(f"- {label} · {account['name']} (`{account['account_id']}`, "
                         f"{parent}) · score {item['score']}, name similarity {item['name_similarity']}. "
                         f"{item['reason']}. Signals · {signals or 'none'}.")
        for item in row.get("excluded_candidates", []):
            account = item["account"]
            lines.append(f"- Excluded namesake · {account['name']} (`{account['account_id']}`) · "
                         f"{account['billing_street']}, {account['billing_city']}, "
                         f"{account['billing_state']} {account['billing_zip']} · {item['reason']}")
    lines += ["", "## Unmatched Bellhaven CRM accounts", ""]
    for row in result["unmatched_bellhaven_accounts"]:
        account = row["account"]
        lines += [f"- **{account['name']}** (`{account['account_id']}`) · {row['reason']}"]
    lines += ["", "### Stale ownership investigations", ""]
    for row in result["unmatched_bellhaven_accounts"]:
        if row["actions"]:
            lines += [f"**{row['account']['name']}** (`{row['account']['account_id']}`)", "",
                      *action_lines(row["actions"]), ""]
    return "\n".join(lines) + "\n"


def run(output, env_file):
    with workflow_lock(output / "proposals.sqlite3"):
        return run_locked(output, env_file)


def run_locked(output, env_file):
    website, crm_base, token = config(env_file)
    prior_count = baseline(output)
    roster = scrape(website, prior_count=prior_count)
    accounts = CRMClient(crm_base, token).accounts()
    result = reconcile(roster, accounts)
    result["website_baseline_count"] = max(prior_count, len(roster.facilities) if roster.complete else 0)
    if token in json.dumps(result, ensure_ascii=False) or token in report(result):
        raise SourceError("A credential was detected in source data. Local output was blocked.")
    output.mkdir(parents=True, exist_ok=True, mode=0o700)
    persist(output / "proposals.sqlite3", result["facilities"] + result["unmatched_bellhaven_accounts"],
            result["parent"]["account_id"], roster.scraped_at, roster.complete, secret=token)
    atomic_write(output / "reconciliation.json", json.dumps(result, ensure_ascii=False, indent=2) + "\n")
    atomic_write(output / "reconciliation.md", report(result))
    return result


def main():
    parser = argparse.ArgumentParser(description="Run the read-only Bellhaven reconciliation pipeline.")
    parser.add_argument("--output", type=Path, default=Path("data"))
    parser.add_argument("--env-file", type=Path, default=Path(".env"))
    args = parser.parse_args()
    try:
        result = run(args.output, args.env_file)
    except SourceError as error:
        parser.exit(1, f"{error}\n")
    print(f"Website facilities: {result['website_facility_count']}; CRM accounts: {result['crm_account_count']}")
    for kind, label in LABELS.items():
        print(f"{label}: {result['counts'][kind]}")
    print(f"Unresolved facility identities: {result['unresolved_facility_count']}")
    print(f"Report: {args.output / 'reconciliation.md'}")
    if not result["website_complete"]:
        for error in result["website_errors"]:
            print(error)
        parser.exit(2)


if __name__ == "__main__":
    main()
