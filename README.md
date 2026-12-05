# Bellhaven CRM reconciliation

Bellhaven’s roster changes as senior care facilities are acquired, renamed, or sold. This project reconciles the public roster with the sandbox CRM, proposes corrections, and gives Sales Operations a local review queue. A daily run gathers evidence and prepares proposals. The Streamlit application records a human decision and verifies any approved change in the CRM.

## Install and run

Use Python 3.11+ on macOS or Linux. From the project root:

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
# For first-time setup only
cp .env.example .env
```

Set `CRM_API_TOKEN` in the ignored `.env`. The example supplies the website and CRM URLs. Keep the token and local CRM artifacts in their ignored locations.

```sh
.venv/bin/python -m reconciliation
.venv/bin/python -m streamlit run app.py --server.address 127.0.0.1 --browser.gatherUsageStats false
.venv/bin/python -m pytest -q
```

Open [the local review app](http://127.0.0.1:8501). The CLI accepts `--env-file` and `--output`. The app accepts the equivalent environment variables `BELLHAVEN_ENV_FILE` and `BELLHAVEN_DATA_DIR`. Use the same output directory for the app and scheduled pipeline so they share the proposal history and lock. This is a local single-reviewer interface with no separate application login.

## Project structure

| Path | Purpose |
| --- | --- |
| `app.py` | Overview, review queue, decision history, export, and read-only pipeline controls |
| `reconciliation/sources.py` | Website scraper and authenticated CRM transport |
| `reconciliation/matching.py`, `proposals.py` | Identity evidence, candidate ranking, and reconciliation rules |
| `reconciliation/storage.py`, `audit.py` | Stable proposal fingerprints, decisions, execution events, and recovery checkpoints |
| `reconciliation/execution.py`, `locking.py` | Approval, CRM preflight, verification, recovery, and local process lock |
| `reconciliation/__main__.py` | Read-only pipeline command and reports |
| `data/reconciliation.md`, `data/reconciliation.json` | Latest reconciliation and unmatched Bellhaven accounts |
| `data/proposals.sqlite3` | Persistent proposal, decision, and execution history |
| `schedule/bellhaven.cron.example`, `tests/` | Sample schedule and pytest suite |

## Matching and review

The scraper follows directory pagination and homepage facility links. Completeness checks compare advertised and observed counts, detail pages, and the prior roster baseline. Incomplete runs exit with code 2 and suppress creation and stale ownership proposals. Failed CRM retrieval exits with code 1 and preserves the previous reports.

The matcher searches all facility accounts and prioritizes exact normalized address, then corroborating name, locality, ZIP and phone evidence. RapidFuzz ranks name similarity. Scores are relative heuristics. Shared addresses and close names require review when they fail to establish a unique match. Existing CHOW and duplicate links contribute evidence about which account is current.

An exact-name CRM record can be excluded as a namesake when it is active under a different parent, has a different street, city, state, ZIP prefix, and phone area code, and has no notes or CHOW or duplicate links. Incomplete evidence or signs of a possible relocation keep the record in consideration. A new-account proposal retains any excluded namesake and the exclusion reason under **Additional evidence**.

The website shows a physical address. Existing billing fields require independent confirmation. Portsmouth’s ZIP difference and Ashtabula’s PO Box are review findings. The app permits only a local disposition for the legacy Stage 2 ZIP proposal. New-account proposals display the address fields sourced from the website so the reviewer can confirm their use for initial account creation. Website care offerings remain evidence, with a care type proposed only for a single literal match to an observed CRM value.

## Approvals and recovery

1. Filter **Review queue**, open a proposal, compare the source values with the CRM snapshot, and inspect matching alternatives. Use **Fetch current CRM record** for an on-demand GET.
2. Review the exact intended operations and enter a reason. Acknowledge the operations and choose **Approve** to authorize a CRM attempt. **Reject** and **Approve local disposition** record local decisions.
3. The executor records the decision in SQLite, checks the latest CRM identity, parent, balances and relevant relationships, and blocks stale evidence. Duplicate resolution verifies both accounts and requires zero balances on the losing record. Ownership investigations propose `Needs Review` and append a note while preserving existing notes and ownership.
4. Open **Decision history** for the verified state, timestamps, reviewer reason, execution events, and affected account IDs. In the CRM browser, search for those IDs and compare the live fields to the audited operation. For CHOW, open both records and verify the link and the original parent and financial history. Export the reconciliation and decision summary from the same screen.

When both lifetime revenue and outstanding A/R are positive, the CHOW plan creates a new facility account under Bellhaven, saves the returned ID, and patches only `chow_current_account` on the original. The new account must verify with zero balances. With valid financial values and either balance at zero, the plan can directly re-parent. Invalid or missing balances require investigation.

If CHOW creation succeeds and linking fails, **Decision history → Recheck or resume approved execution** verifies the saved account and resumes the link step. If a POST response was lost, the executor compares the current CRM to the pre-POST account list. It recovers only a unique newly present candidate-created account with matching fields and no plausible new competitor. Unresolved outcomes remain visible for human investigation. Resume checks for the record without repeating a recorded POST. A crash during PATCH recovery is handled by fetching the account and checking whether the desired state already exists before sending another PATCH.

The database keeps the Stage 2 proposal table and adds decisions and execution events when the first decision is recorded. Unchanged approved or rejected fingerprints stay out of the pending queue across refreshes. Material changes may produce a new proposal, and obsolete pending proposals are superseded. The local lock serializes pipeline refreshes and approvals for this database. A successful state requires a post-write GET. SQLite history should be backed up with the other project data.

Manual review fingerprints use the underlying issue and account evidence. Matching scores and candidate ordering are excluded. For co-address and billing-address investigations, a phone correction on the same selected account does not reopen the finding. Candidate identity, ownership, balances, relationships and conflicting alternative evidence can still trigger review. Existing decisions retain their original SQLite keys and reasons.

The fingerprint fix superseded the phone-driven duplicate findings for Monroe, Port Clinton and Erie. After the namesake improvement, the full suite passed 76 tests and the latest GET-only run found 35 facilities, 125 CRM accounts, and one pending create proposal for Amberly Manor in Hudson, Ohio. The 32 decisions and 54 audit events remain intact. See [FINAL_VALIDATION.md](FINAL_VALIDATION.md) for the evidence and run results.

## Daily read-only schedule

Use [the sample crontab](schedule/bellhaven.cron.example). Replace every `/absolute/project` placeholder and ensure its `data/` directory exists and is writable before activation. The sample runs at **06:00 in the cron daemon’s local timezone**. For example, a host using America/New_York runs at 06:00 Eastern and follows daylight saving time. Set the host timezone or use `CRON_TZ` only if your cron implementation supports it.

The job uses the absolute virtual environment and persistent `data/proposals.sqlite3` and appends output to `data/reconciliation-cron.log`. An overlapping run exits with a lock message. The cron command generates proposals via GET only. The example is inactive until installed by the operator.

## API assumptions and limitations

The Swagger and OpenAPI metadata document the account POST and PATCH routes but provide no request bodies, accepted status values, or typed success responses. The app shows minimal write payloads using fields observed in GET responses. `Needs Review`, write acceptance, and returned create IDs must be confirmed by actual approved execution. HTTP validation and auth failures are recorded without upstream response bodies. The write transport performs no automatic HTTP retry.

The sandbox documentation provides no idempotency key or conditional-write contract. SQLite prevents local repeat submissions, and live checks detect material changes before and after operations. A separate CRM actor can still change records between those checks. The local audit trail and conservative recovery behavior make uncertain outcomes visible. [API documentation](https://analyst-assessment-production.up.railway.app/api/docs)

## Demo checklist

1. Open **Overview** and explain the full CRM scope and latest roster counts.
2. Open a strong match, an ambiguous match, and an ownership investigation. Compare the evidence and proposed operations.
3. Inspect a CHOW proposal and walk through the two operations and the saved-ID recovery path.
4. Show **Decision history** and export a summary. Use an isolated test database for demonstrating mock approval or failure.
5. Use **Pipeline controls** to show how the daily GET-only run refreshes the queue.

See [DISCOVERY.md](DISCOVERY.md) for Stage 1 source coverage and observed CRM fields.
