# Bellhaven CRM reconciliation discovery

**December 4, 2026 · Stage 1**

The public website exposes **35 unique facilities**. The unfiltered CRM account list returned **121 unique accounts**, comprising 115 facility records and six named parent accounts. The Bellhaven parent is **Bellhaven Senior Living (Parent Account)**, ID **`0015QAPLGS3FVYEEEM`**. Its account detail matched the list record, and 29 records reference that ID as their parent. All remote requests were GETs. [CRM API documentation](https://analyst-assessment-production.up.railway.app/api/docs)

## Website coverage and extraction

- Start at the homepage and the communities directory. Follow the “Next” link in `.pager` through the three directory pages (16, 16 and 2 facility links). Collect `.cardgrid .card h3 a[href]` and union with direct `/communities/<slug>` links found on the public landing pages. Deduplicate by resolved detail URL. Findlay appears on the homepage and is absent from all three directory pages. The public sitemap and robots routes returned 404, so the count reflects the public links discovered. [Homepage](https://analyst-assessment-production.up.railway.app/) · [Directory](https://analyst-assessment-production.up.railway.app/communities) · [Findlay detail](https://analyst-assessment-production.up.railway.app/communities/bellhaven-meadows-of-findlay)
- All 35 details yielded a name from `h1` and a complete address and care list from `dl.detail`. Match each `dt` label to its following `dd`. Under Address, split on the HTML line break, then parse the second line as city, two-letter state and ZIP. Preserve ZIP as text. Under Care Offerings, read each `span.badge` separately. Phone and administrator are also available. Use the footer address only as corporate context.
- The site lists Short-Term Rehabilitation & Nursing at 19 locations, Assisted Living at 13, and Memory Support at five. Findlay and Erie have two offerings each. CRM `care_type` is a single string with observed values Skilled Nursing, Assisted Living, Memory Care and Independent Living, plus blanks on parent rows. Any crosswalk or rule for selecting a single value requires review.

## API contract and observed response

All routes below are relative to `/api/v1`. The Swagger UI loads the linked OpenAPI document. [OpenAPI JSON](https://analyst-assessment-production.up.railway.app/api/openapi.json)

| Route | Methods and documented success | Request and response evidence |
| --- | --- | --- |
| `/accounts` | GET 200, POST 201 | GET accepts optional string filters `q`, `city`, `state`, `zip`, `street`, `parent_id` and integer `page` and `page_size` (defaults 1 and 50). Observed JSON envelope contains `data`, `page`, `page_size`, `total`. Unfiltered pages returned 50, 50 and 21 records against total 121. POST is the documented create operation. |
| `/accounts/{account_id}` | GET 200, PATCH 200 | Required string path ID. GET returned a bare account object. PATCH is the documented update operation. |
| `/contacts` | GET 200, POST 201 | GET accepts `account_id` and `q` as optional strings and the same pagination parameters. POST is the documented create operation. |
| `/contacts/{contact_id}` | GET 200, PATCH 200 | Required string path ID. PATCH is the documented update operation. |
| `/me` | GET 200 | No documented inputs. |

Observed account fields across all 121 records:

| Observed JSON type | Fields |
| --- | --- |
| String | `account_id`, `name`, `parent_id`, `parent_name`, `billing_street`, `billing_city`, `billing_state`, `billing_zip`, `care_type`, `status`, `phone`, `chow_current_account`, `duplicate_of_account`, `note`, `updated_at` |
| Integer | `lifetime_revenue`, `outstanding_ar` |
| Boolean | `created_by_candidate` |

Bearer authentication worked for the account GETs. The OpenAPI document omits the security scheme and write request bodies, leaves success payload schemas empty, and defines validation error schemas for parameterized routes. Writable fields, required fields, relationship validation, status enums, transactional guarantees and idempotency remain unverified. No PUT, DELETE, merge, or dedicated CHOW route is documented. Contact and identity response shapes, search semantics and maximum page size were outside the account retrieval checks.

## Reconciliation findings

The address comparison joins across all CRM facilities using normalized street, city, state and ZIP. It normalizes case, punctuation, common street suffixes and the directional variants present in the data. This produced **29 website facilities with 35 CRM address candidates**, including five facilities with multiple candidates. Of those 35 CRM rows, 24 have the Bellhaven parent, 11 have another or blank parent, and 14 have a different name after basic normalization. These are overlapping record-level signals.

| Category | Observed evidence and remaining uncertainty |
| --- | --- |
| Parent discrepancies | Lima is under Harborview, Findlay has a blank parent, and Marietta and Tiffin are under Cedar Trail despite matching site names and addresses. Zanesville shares its site address with Cedar Trail of Zanesville, a likely combined name and parent discrepancy. The current CRM assignments are confirmed. The underlying ownership events and dates remain unverified. |
| Name drift | Chagrin Falls and Willow Creek align by address with Riverbend Manor Care Center and Sunny Acres Retirement Home, respectively, both under Bellhaven. Ashland and Grove City show wording or abbreviation differences. Reported names alone cannot establish a legal rename. |
| Duplicate and shared-address candidates | Owosso has two active Bellhaven rows with the same normalized name and address. The website phone matches `001EGU7BMJ942ZTRE6`, supporting it as a candidate current record. Monroe has three co-addressed rows across three parents. Erie and Port Clinton each have a Bellhaven row and a co-addressed Harborview row. Kettering has two co-addressed rows with different names, one under Harborview and one with no parent, and neither phone matches the website. Shared addresses can reflect duplicate records, distinct operations, or ownership history. |
| Address discrepancies | Ashtabula has a CRM PO Box and a website street address with the same city and ZIP. Portsmouth matches on name and street but differs on ZIP (CRM 45626, website 45662). Billing and physical address differences require review before any overwrite. |
| Ambiguous and likely missing | Amberly Manor has an exact CRM name in Colorado Springs, CO, while the website facility is in Hudson, OH. Union Square Senior Living shares New Albany, OH and ZIP 43054 with Bellhaven at Union Square, but the street and phone differ. Batavia and Carlisle have no normalized address, exact name, or same-city/state CRM candidates and are the strongest missing-account candidates. New Carlisle is a separate Ohio facility. |
| Possible stale ownership | Alliance, Coldwater and Sandusky remain active under Bellhaven and are absent from the discovered website roster. Their absence warrants ownership verification. Sandusky has lifetime revenue of 130,000 and outstanding A/R of 5,200, with no successor owner established by the website. |

## CHOW review

All 121 account records have empty strings for `chow_current_account`, `duplicate_of_account` and `note`. CRM status is Active on 112 and Inactive on nine. There are 11 rows with both positive lifetime revenue and positive outstanding A/R, 36 with positive revenue and zero A/R, and 74 with both zero.

| Leading candidate | CRM ID | Recorded parent | Lifetime revenue | Outstanding A/R |
| --- | --- | --- | ---: | ---: |
| Bellhaven of Marietta | `001A34WFSUYHCRBLFT` | Cedar Trail Communities | 51,250 | 3,800 |
| Bellhaven of Tiffin | `001U6RW32TY0WSXZZB` | Cedar Trail Communities | 84,000 | 12,400 |

Both are active and match the website by name and normalized address. Both satisfy the financial condition for CHOW if the ownership change is confirmed. Akron, Defiance and Meadville also have both balances positive, with matching current Bellhaven parent assignments. Positive balances alone do not establish a change of ownership. Under the supplied SOP, a confirmed ownership change with both balances positive requires preserving the old account, creating a new account under the correct parent, and linking the old account to the new one via `chow_current_account`. The field exists in the read response. Its write contract remains unverified.

## Local evidence

The ignored `data/` directory contains `website-facilities.json`, `crm-accounts.json`, `crm-openapi.json` and `address-comparison.json`. The comparison contains account IDs grouped by observed address agreement and by other exact-name or same-city/state signals. It assigns no canonical matches or actions.
