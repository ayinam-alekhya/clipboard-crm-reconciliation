"""Local Streamlit review console for the Bellhaven assessment."""
import json
import os
from collections import Counter
from pathlib import Path

import streamlit as st
from dotenv import dotenv_values

from reconciliation.__main__ import LABELS, run
from reconciliation.audit import load_queue
from reconciliation.execution import RECOVERABLE, decide, plan, resume
from reconciliation.sources import CRMClient, SourceError, config

OUTPUT = Path(os.environ.get("BELLHAVEN_DATA_DIR", "data"))
ENV = Path(os.environ.get("BELLHAVEN_ENV_FILE", ".env"))
DATABASE = OUTPUT / "proposals.sqlite3"
TITLES = LABELS | {"review": "Manual review", "stale": "Ownership investigation",
                   "chow": "CHOW", "duplicate": "Duplicate resolution", "create": "New account"}


def get_report():
    try:
        return json.loads((OUTPUT / "reconciliation.json").read_text())
    except (OSError, ValueError):
        return {}


def crm(*, write=False):
    _, url, token = config(ENV)
    return CRMClient(url, token, allow_writes=write)


def approved_client():
    return crm(write=True)


def state(row):
    return row["decision"]["state"] if row["decision"] else row["status"]


def heading(value):
    return value.replace("_", " ").title()


def name(row):
    subject = row["payload"]["subject"]
    proposal = row["payload"]["proposal"]
    return (subject.get("facility") or subject.get("account") or proposal.get("before") or {}).get("name", "Unknown facility")


def confidence(row):
    return row["payload"]["subject"].get("confidence", "ownership investigation")


def account_ids(row):
    subject = row["payload"]["subject"]
    before = row["payload"]["proposal"].get("before") or {}
    current = row["decision"] or {}
    return sorted({account_id for account_id in (subject.get("selected_id"), before.get("account_id"),
                                                 current.get("created_id")) if account_id})


def overview(rows, report):
    st.header("Overview")
    counts = Counter(state(row) for row in rows)
    top = [
        ("Website facilities", report.get("website_facility_count", "—")),
        ("CRM accounts", report.get("crm_account_count", "—")),
        ("Correct matches", report.get("counts", {}).get("correct", "—")),
        ("Pending", counts["pending"]),
    ]
    bottom = [
        ("Approved", sum(row["status"] == "approved" for row in rows)),
        ("Rejected", counts["rejected"]),
        ("Failed", counts["failed"]),
        ("Unresolved identities", report.get("unresolved_facility_count", "—")),
    ]
    for metrics in (top, bottom):
        for column, (label, value) in zip(st.columns(4), metrics):
            column.metric(label, value)
    st.caption(f"Latest pipeline execution · {report.get('scraped_at', 'No run found')}")
    st.caption(f"Verified applied · {counts['applied']}   |   Partial · {counts['partial']}   |   "
               f"Unknown outcome · {counts['uncertain']}   |   Stale at approval · {counts['stale']}")
    st.subheader("Findings from the latest run")
    st.dataframe([{"Type": LABELS[kind], "Count": value} for kind, value in report.get("counts", {}).items()],
                 hide_index=True)
    if report and not report.get("website_complete"):
        st.warning("The latest website roster failed completeness checks.")
    if not report:
        st.info("Run the read-only pipeline to populate the overview.")


def field_table(site, record):
    fields = [
        ("Name", "name", "name"), ("Street", "street", "billing_street"),
        ("City", "city", "billing_city"), ("State", "state", "billing_state"),
        ("ZIP", "zip", "billing_zip"), ("Phone", "phone", "phone"),
        ("Care", "care_offerings", "care_type"), ("Parent", None, "parent_name"),
        ("Status", None, "status"), ("Lifetime revenue", None, "lifetime_revenue"),
        ("Outstanding A/R", None, "outstanding_ar"),
    ]
    return [
        {"Field": label, "Website": display(site.get(web)), "CRM": display(record.get(crm_key))}
        for label, web, crm_key in fields
    ]


def display(value):
    if value is None or value == "":
        return "—"
    if isinstance(value, list):
        return ", ".join(value)
    return json.dumps(value, ensure_ascii=False) if isinstance(value, dict) else str(value)


def feedback():
    result = st.session_state.pop("feedback", None)
    if result:
        if result == "applied":
            st.success("Approved and verified in CRM.")
        elif result == "recorded":
            st.success("Disposition recorded locally. No CRM request was sent.")
        elif result == "rejected":
            st.success("Rejection recorded locally. No CRM request was sent.")
        else:
            st.warning(f"Execution state · {heading(result)}. Open Decision history for details.")


def review(rows):
    st.header("Review queue")
    feedback()
    col_a, col_b, col_c = st.columns(3)
    kind = col_a.selectbox("Proposal type", ["All"] + sorted(TITLES.values()))
    certainty = col_b.selectbox("Confidence", ["All"] + sorted({confidence(row) for row in rows}))
    statuses = sorted({state(row) for row in rows} | {"pending"})
    status = col_c.selectbox("Status", ["All", *statuses], index=statuses.index("pending") + 1,
                             format_func=heading)
    query = st.text_input("Search facility name").strip().casefold()
    visible = sorted((row for row in rows if (kind == "All" or TITLES[row["kind"]] == kind)
                      and (certainty == "All" or confidence(row) == certainty)
                      and (status == "All" or state(row) == status) and query in name(row).casefold()),
                     key=lambda row: (name(row).casefold(), row["kind"], row["fingerprint"]))
    if not visible:
        st.info("No proposals match these filters.")
        return
    by_key = {(row["parent_id"], row["fingerprint"]): row for row in visible}
    keys = list(by_key)
    selected = st.session_state.get("review_selection")
    if selected not in by_key:
        st.session_state["review_selection"] = keys[0]
    position = keys.index(st.session_state["review_selection"])
    prev, middle, nxt = st.columns([1, 4, 1])
    if prev.button("Previous", disabled=position == 0):
        st.session_state["review_selection"] = keys[position - 1]
    if nxt.button("Next", disabled=position == len(keys) - 1):
        st.session_state["review_selection"] = keys[position + 1]
    key = middle.selectbox("Proposal", keys, key="review_selection",
                           format_func=lambda item: f"{name(by_key[item])} · {TITLES[by_key[item]['kind']]}")
    row = by_key[key]
    st.caption(f"{keys.index(key) + 1} of {len(keys)} proposals")
    proposal_detail(row)
    if state(row) != "pending":
        st.info(f"Current decision state · {heading(state(row))}")
        return
    executable = bool(plan(row))
    prefix = row["fingerprint"]
    with st.form("decision-" + prefix):
        reason = st.text_area("Decision reason", max_chars=2000)
        acknowledge = st.checkbox("I approve the displayed CRM operations for this proposal.") if executable else False
        buttons = st.columns(2)
        approve = buttons[0].form_submit_button("Approve" if executable else "Approve local disposition", type="primary")
        reject = buttons[1].form_submit_button("Reject")
    if approve and executable and not acknowledge:
        st.error("Confirm the displayed CRM operations before approving.")
    elif approve or reject:
        try:
            secret = dotenv_values(ENV, interpolate=False).get("CRM_API_TOKEN")
            result = decide(DATABASE, key, "approved" if approve else "rejected", reason,
                            client_factory=approved_client, secret=secret)
        except SourceError as error:
            st.error(str(error))
        else:
            st.session_state["feedback"] = result
            st.rerun()


def proposal_detail(row):
    payload = row["payload"]
    proposal = payload["proposal"]
    subject = payload["subject"]
    site = subject.get("facility") or {}
    before = proposal.get("before") or {}
    prior = before or next((item["account"] for item in subject.get("candidates", [])
                            if item["account"]["account_id"] == subject.get("selected_id")), {})
    record = prior
    st.subheader(name(row))
    st.caption(f"{TITLES[row['kind']]} · {heading(state(row))} · Identity confidence: {heading(confidence(row))}")
    st.write(proposal["reason"])
    if site.get("url"):
        st.link_button("Open website source", site["url"])
    ids = account_ids(row)
    st.caption("CRM account IDs · " + (", ".join(ids) if ids else "No account selected"))
    if ids:
        lookup = st.selectbox("CRM record to refresh", ids, key="lookup-" + row["fingerprint"])
        if st.button("Fetch current CRM record", key="fetch-" + row["fingerprint"]):
            try:
                record = crm().account(lookup)
                st.caption("Showing the current CRM response. The approval still uses the stored baseline.")
            except SourceError as error:
                st.error(str(error))
        else:
            st.caption("CRM values shown below are from the proposal snapshot.")
    st.dataframe(field_table(site, record), hide_index=True)
    if proposal.get("evidence"):
        with st.expander("Additional evidence"):
            st.json(proposal["evidence"])
    if subject.get("candidates"):
        with st.expander("Matching evidence and alternatives", expanded=subject.get("selected_id") is None):
            st.dataframe([
                {"Account": item["account"]["name"], "ID": item["account"]["account_id"],
                 "Role": "Selected" if item["account"]["account_id"] == subject.get("selected_id") else "Alternative",
                 "Score": item["score"], "Reason": item["reason"],
                 "Signals": ", ".join(key for key, value in item["signals"].items() if value)}
                for item in subject["candidates"]
            ], hide_index=True)
    operations = plan(row)
    if row["kind"] == "chow":
        st.info("When lifetime revenue and outstanding A/R are both positive, create a new account under Bellhaven "
                "and link the original to it. The original keeps its parent, financial history, status and notes.")
    if operations:
        st.subheader("Proposed field changes")
        st.dataframe([
            {"Target": op.get("account_id", "New account"), "Field": field,
             "Before": display(before.get(field) if op["method"] == "PATCH" else None), "After": display(value)}
            for op in operations for field, value in op["fields"].items()
        ], hide_index=True)
        with st.expander("Exact intended API operations", expanded=row["kind"] == "chow"):
            for op in operations:
                path = "/api/v1/accounts" + (f"/{op['account_id']}" if op["method"] == "PATCH" else "")
                st.caption(f"{op['method']} {path}")
                st.json(op["fields"])
            if row["kind"] == "stale":
                st.caption("Needs Review is a proposed status value. The sandbox does not document its accepted values.")
    elif proposal["operations"]:
        st.warning("This legacy proposal uses a website address to change CRM billing data. Only a local disposition is available.")
    else:
        st.info("This finding can be recorded as a local disposition.")


def history(rows, report):
    st.header("Decision history")
    feedback()
    decisions = sorted((row for row in rows if row["decision"] or row["status"] in {"approved", "rejected"}),
                       key=lambda row: (row["decision"] or {}).get("decided_at", row["status_changed_at"]), reverse=True)
    summary = [
        {"Facility": name(row), "Type": TITLES[row["kind"]],
         "Decision": (row["decision"] or {}).get("decision", row["status"]),
         "Time": (row["decision"] or {}).get("decided_at", row["status_changed_at"]),
         "Reason": (row["decision"] or {}).get("reason", ""),
         "Execution": state(row), "Accounts": ", ".join(account_ids(row))}
        for row in decisions
    ]
    st.download_button("Export reconciliation and decision summary",
                       json.dumps({"reconciliation": report, "decisions": summary}, ensure_ascii=False, indent=2),
                       file_name="bellhaven-summary.json", mime="application/json")
    if not decisions:
        st.info("No decisions have been recorded.")
        return
    st.dataframe(summary, hide_index=True)
    position = st.selectbox("Inspect decision", range(len(decisions)),
                            format_func=lambda idx: f"{name(decisions[idx])} · {heading(state(decisions[idx]))}")
    row = decisions[position]
    decision = row["decision"] or {}
    if decision.get("message"):
        st.write(decision["message"])
    if decision.get("created_id"):
        st.caption("Saved new account ID · " + decision["created_id"])
    with st.expander("Execution audit trail"):
        for event in row["events"]:
            st.caption(f"{event['occurred_at']} · {event['event']}")
            st.json(event["detail"])
    if state(row) in RECOVERABLE:
        st.info("Resume checks current CRM state. It will not repeat a recorded create attempt. "
                "A verified CHOW account can be linked after the original account is revalidated.")
        if st.button("Recheck or resume approved execution", key="resume-" + row["fingerprint"]):
            try:
                result = resume(DATABASE, (row["parent_id"], row["fingerprint"]), approved_client)
            except SourceError as error:
                st.error(str(error))
            else:
                st.session_state["feedback"] = result
                st.rerun()


def controls(report):
    st.header("Pipeline controls")
    st.write("Refresh the website and CRM snapshots and generate proposals for review.")
    st.caption(f"Last run · {report.get('scraped_at', 'No run found')}")
    completed = st.session_state.pop("pipeline_result", None)
    if completed:
        message, complete = completed
        (st.success if complete else st.warning)(message)
    if st.button("Run read-only reconciliation", type="primary"):
        try:
            with st.spinner("Retrieving the website roster and CRM accounts"):
                result = run(OUTPUT, ENV)
        except SourceError as error:
            st.error(str(error))
        else:
            message = (f"Reconciled {result['website_facility_count']} facilities against "
                       f"{result['crm_account_count']} CRM accounts.")
            if not result["website_complete"]:
                message += " Website completeness checks failed. " + " ".join(result["website_errors"])
            st.session_state["pipeline_result"] = (message, result["website_complete"])
            st.rerun()


def main():
    st.set_page_config(page_title="Bellhaven CRM Review", page_icon="🏢", layout="wide")
    st.sidebar.title("Bellhaven")
    st.sidebar.caption("CRM reconciliation")
    section = st.sidebar.radio("Workspace", ["Overview", "Review queue", "Decision history", "Pipeline controls"])
    rows, report = load_queue(DATABASE), get_report()
    if section == "Overview":
        overview(rows, report)
    elif section == "Review queue":
        review(rows)
    elif section == "Decision history":
        history(rows, report)
    else:
        controls(report)


main()
