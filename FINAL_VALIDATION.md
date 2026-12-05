# Bellhaven final validation

**December 4, 2026 · Clipboard Sales Operations Analyst assessment**

The live CRM contains **125 accounts**, up from 121 in Stage 1. All **24 applied decisions** matched the audited operations when checked independently by GET. All original account IDs remain present. Final validation made no CRM writes and recorded no decisions.

## Before and after

| Metric | Stage 1 | Final CRM |
| --- | ---: | ---: |
| CRM accounts | 121 | 125 |
| Accounts under Bellhaven | 29 | 36 |
| Active | 112 | 112 |
| Inactive | 9 | 10 |
| Needs Review | 0 | 3 |
| CHOW links | 0 | 2 |
| Duplicate links | 0 | 1 |
| Accounts with notes | 0 | 4 |
| Website facilities | 35 | 35 |

Bellhaven’s parent ID is `0015QAPLGS3FVYEEEM`. The seven additional direct children are three re-parented accounts and four newly created accounts. The comparison covered every Stage 1 account and found business-field changes on 22 existing records. Each change was accounted for by an audited operation, including the derived parent display name on direct re-parenting. Record update timestamps were excluded from the business-field comparison. The CRM list and 26 independent account-detail GETs agreed for all create and patch targets. The read-only verification snapshot is saved in ignored `data/final-crm-accounts.json`.

## Decision and execution ledger

| State | Before initial validation | After initial two runs | After fingerprint fix and two further runs |
| --- | ---: | ---: | ---: |
| Approved decisions, including local dispositions | 32 | 32 | 32 |
| Applied and verified | 24 | 24 | 24 |
| Local disposition recorded | 8 | 8 | 8 |
| Rejected | 0 | 0 | 0 |
| Pending | 0 | 3 | 0 |
| Failed | 0 | 0 | 0 |
| Partial | 0 | 0 | 0 |
| Unknown outcome | 0 | 0 | 0 |
| Executing or stale at approval | 0 | 0 | 0 |
| Superseded proposal rows | 2 | 2 | 5 |

SQLite integrity and foreign keys passed. The audit contains 54 events, comprising 4 create attempts, 22 patch attempts, 4 saved create IDs, and 24 verified completions. Both validation runs preserved all decision and execution-event rows.

## Completed corrections

### Facility fields

| Facility | Verified name change | Verified phone change |
| --- | --- | --- |
| Sycamore Ridge | Bellhaven of Sycamore Ridge → Bellhaven at Sycamore Ridge | (419) 982-7764 → (260) 365-6510 |
| Monroe | — | (814) 291-2902 → (814) 412-2218 |
| Ashland | Bellhaven Health Care Center of Ashland → Bellhaven Healthcare Centre of Ashland | (734) 319-7813 → (517) 314-5115 |
| Chagrin Falls | Riverbend Manor Care Center → Bellhaven of Chagrin Falls | (517) 457-9548 → (231) 283-7448 |
| Chesterton | Chesterton Senior Commons → Bellhaven of Chesterton | — |
| Defiance | — | (231) 238-4862 → (330) 691-2711 |
| Goshen | — | (517) 409-8156 → (330) 405-6040 |
| Marion | — | (330) 314-3109 → (517) 847-7948 |
| Port Clinton | — | (614) 512-8712 → (330) 733-6423 |
| Grove City | Bellhaven Rehab and Nursing of Grove City → Bellhaven Rehabilitation & Nursing of Grove City | — |
| Erie | — | (419) 495-1741 → (614) 792-9343 |
| Willow Creek | Sunny Acres Retirement Home → Bellhaven Willow Creek | (216) 898-7925 → (419) 394-5494 |
| Dayton | Arbors at Bellhaven Dayton → The Arbors at Bellhaven - Dayton | (216) 659-9837 → (260) 254-7592 |

### Direct re-parenting and new accounts

| Facility | Account ID | Verified result |
| --- | --- | --- |
| Lima | `001LGFPBJY4N9MB6KL` | Harborview → Bellhaven. Phone changed from (734) 872-9575 to (231) 539-3617. |
| Findlay | `001UKEFGADQ8YCZ4YM` | Blank parent → Bellhaven. Phone changed from (330) 975-2492 to (231) 533-2969. |
| Zanesville | `001H1JMVZWP46D5VUF` | Cedar Trail → Bellhaven. Renamed from Cedar Trail of Zanesville to Bellhaven of Zanesville. Phone changed from (517) 817-8191 to (814) 599-2533. |
| Batavia | `001CED414B6BEE9F68` | New, Active under Bellhaven. 2000 Hospital Dr, Batavia, OH 45103. (231) 698-3092. |
| Carlisle | `0019933E81C91142AE` | New, Active under Bellhaven. 640 Walnut Bottom Rd, Carlisle, PA 17015. (260) 386-7765. |

### Duplicate and ownership review

- **Owosso.** The losing account `001QU150PM4Z15UA71` is Inactive and links via `duplicate_of_account` to `001EGU7BMJ942ZTRE6`. Its note reads “Duplicate candidate of 001EGU7BMJ942ZTRE6, supported by name, address and corroborating survivor evidence.” The surviving account remains Active under Bellhaven with its original business fields.
- **Alliance** (`00116ETS45BL7DTQP7`), **Coldwater** (`0016PVXH4B25HWR7QE`) and **Sandusky** (`001SXSF4ELF0Z2LGDM`) are Needs Review. Each retains its Bellhaven parent and financial balances. Each note reads “Ownership review requested. The facility is absent from the complete Bellhaven website roster.” Actual ownership remains unverified.

## CHOW billing SOP verification

| Facility | Original account | Original parent retained | Original lifetime revenue | Original outstanding A/R | Linked new account |
| --- | --- | --- | ---: | ---: | --- |
| Marietta | `001A34WFSUYHCRBLFT` | Cedar Trail Communities `001FWSQ30SFW6S7604` | 51,250 | 3,800 | `001965C4DF7B7719BC` |
| Tiffin | `001U6RW32TY0WSXZZB` | Cedar Trail Communities `001FWSQ30SFW6S7604` | 84,000 | 12,400 | `001DC9B5D653CDF1C1` |

Each original record’s only business-field change was `chow_current_account`, which points to its own new account. Name, parent, status, physical and contact fields, care type, existing notes, other links, and financial balances were preserved. Both new records are Active under Bellhaven and each has **zero lifetime revenue and zero outstanding A/R**. Marietta’s new record has 805 Colegate Dr, Marietta, OH 45750 and (614) 337-1967. Tiffin’s has 45 St Lawrence Dr, Tiffin, OH 44883 and (260) 589-2589.

## Eight manual review findings

The account identities are sufficiently supported for Ashtabula, Portsmouth, Monroe, Port Clinton, and Erie. The remaining questions for those five concern billing address or the disposition of other co-addressed records. The matcher now proposes a new account for Amberly Manor in Hudson. Union Square and Kettering remain unresolved.

| Finding | Evidence and disposition |
| --- | --- |
| Ashtabula | `001NXP9X46CWEPSLSV` matches the name, phone, city, state and ZIP. CRM bills to PO Box 517 and the website lists 3156 W Prospect Rd. The identity is established and the billing address needs independent confirmation. |
| Portsmouth | `001CF3LDWVRGL09P4F` matches the name, phone and street at 2222 Gallia St. CRM ZIP 45626 and website ZIP 45662 remain as recorded. The identity is established and the billing ZIP needs independent confirmation. |
| Monroe | `001U1750VLVJAGG1S5` matches name, address and now phone. The Cedar Trail and Harborview alternatives `0011AB44D05WLA9HTX` and `00159PL81N38KM4FHM` share 750 Stewart Rd but have different names and phones. Their originating ownership and relationship to the current account are unknown. |
| Port Clinton | `001UELXDAKFRKB8932` matches name, address and now phone. Harborview alternative `001JD2MWRA74LTSN24` shares 1420 Harbor Point Dr and has a different name and phone. Prior ownership or separate operations require verification. |
| Erie | `001CVBBCSDM7YHN220` matches name, address and now phone. Harborview alternative `001BLYF02K97SZLZHH` shares 4930 W Lake Rd but has a different name and phone. The public roster cannot establish its status or ownership history. |
| Amberly Manor | Exact-name candidate `0015D74ZLRY810RGY5` is at 918 S Nevada Ave, Colorado Springs, CO 80903, with phone (734) 358-9267. The website facility is at 4390 Darrow Rd, Hudson, OH 44236, with phone (330) 228-4392. No incoming or outgoing CHOW or duplicate links connect the Colorado account to any other record. Across all 125 CRM accounts, none matched the Hudson city/state, ZIP, street, Darrow street token, or phone. Three other Amberly-named accounts included Amberly Estates in Parma, OH, with a different name, address and phone. The latest pipeline excluded the Colorado namesake and saved the exclusion evidence with a pending create proposal for Hudson. The existing local disposition remains intact. [Hudson facility detail](https://analyst-assessment-production.up.railway.app/communities/amberly-manor) |
| Union Square | `001GNU41AVXZRLLJ9P` shares New Albany, OH 43054. The CRM uses 240 Market St and a different phone. The website lists 118 Union Square Dr. A move, rename, or distinct facility remain possible. |
| Kettering | `001WR41PYNWXCAE2X4` and `0016KTS1UAWBRXS09J` share 3313 Wilmington Pike with the site. `001B7XZAA3AFALS9GP` also appears to be co-addressed, using “Wilmington Pk.” The three have different names and phones, none matching the site phone, and their parent assignments differ. The available records do not establish which account represents Bellhaven’s current operation. |

## Idempotency and daily scheduling

Two GET-only runs against the persistent proposal database completed at approximately **5:57 p.m. Eastern**. Both found a complete 35-facility roster, 125 CRM accounts, 27 correct matches, eight review findings and zero proposed CRM writes. Neither run reopened a CHOW, duplicate, or other applied change. Five unchanged local dispositions remained decided.

The first run originally opened three **review-only** proposals for Monroe, Port Clinton, and Erie because the approved phone corrections changed the selected account’s phone, phone-match signal, and score. The competing accounts and reason for investigation were unchanged.

Manual review persistence now matches historical decisions by the underlying evidence, excluding derived scores and candidate ordering. A selected account’s phone correction is also excluded for co-address and billing-address findings when the selected identity stays the same. Material changes to identity, ownership, finances, relationships, or conflicting alternatives still qualify for a new proposal.

Two further GET-only runs on December 4 at **6:04:08 p.m. and 6:04:11 p.m. Eastern** both found 35 website facilities, 125 CRM accounts, 27 correct matches, eight review findings and zero proposed writes. The first run reused the prior dispositions and superseded the three redundant pending rows. The second run preserved exactly the same proposal fingerprints and statuses. No rows were added or deleted, and all 32 decisions and 54 audit events remained identical. No new approvals or rejections were recorded.

After the namesake rule was added, a GET-only run at **6:12:01 p.m. Eastern** found 35 website facilities, 125 CRM accounts, 27 correct matches, seven review findings, and two unresolved identities. It generated exactly one proposal, a pending create for Amberly Manor in Hudson under Bellhaven. The proposal includes the website address, phone, and Assisted Living offering, plus the excluded Colorado account and the exclusion rationale. There were no additional proposals. The 32 decisions, including the original Amberly disposition, and all 54 execution events remained unchanged.

The sample cron entry schedules the GET-only CLI for **06:00 in the cron daemon’s local timezone** after replacing the absolute project placeholders. It uses the project virtual environment, the persistent proposal database under `data/`, and `data/reconciliation-cron.log`. A second process was tested while holding the workflow lock on a temporary output directory. It exited with the expected overlap message before running the pipeline. Validation did not install or activate the schedule.

## Tests, credentials, and submission readiness

- `.venv/bin/python -m pytest -q` completed with **76 passed**. Regression coverage includes the fingerprint fix, exclusion of distinct namesakes, persistence of exclusion evidence, valid local accounts with different names, and cases that should remain in review because of incomplete evidence, possible relocation, or account relationships.
- The configured token was absent from project source, documentation, reports, local data and database artifacts, and reachable Git blobs. No separate export was present in the workspace. `.env` and `data/` are ignored. The Git index has no tracked files and `main` has no commits at validation time.
- The API still omits typed write request and response schemas and a documented conditional-write or idempotency contract. The approved operations exercised the payloads shown here, including `Needs Review`. The four new records have blank CRM care type, while their website care offerings are retained as evidence. No mapping was assumed.
- **Readiness:** The observed CRM changes and CHOW controls are verified for submission. The queue contains one pending Amberly Manor create proposal for the reviewer to approve or reject. Union Square and Kettering identities and the ownership investigations remain unresolved.
