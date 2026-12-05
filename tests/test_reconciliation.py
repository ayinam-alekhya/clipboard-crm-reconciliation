import hashlib
import json
import sqlite3
from unittest.mock import Mock

import pytest
import requests

from reconciliation import __main__ as pipeline
from reconciliation import storage
from reconciliation.audit import load_queue, record_decision
from reconciliation.matching import normalize, normalize_street
from reconciliation.sources import CRMClient, Roster, SourceError, scrape
from reconciliation.storage import persist

PARENT = dict(account_id="P1", name="Bellhaven Senior Living (Parent Account)",
              parent_id="", billing_street="", status="Active")
STAMP = "2026-12-04T20:00:00+00:00"


def facility(**fields):
    return dict(url="https://example.com/communities/cedar", name="Cedar House",
                street="18 Northwest Oak Avenue", city="Hudson", state="OH", zip="44236",
                phone="330-555-0100", care_offerings=["Assisted Living"], scraped_at=STAMP) | fields


def account(account_id="A1", **fields):
    return dict(account_id=account_id, name="Cedar House", parent_id="P1",
                billing_street="18 NW Oak Ave.", billing_city="HUDSON", billing_state="OH",
                billing_zip="44236", phone="(330) 555-0100", care_type="Assisted Living",
                status="Active", lifetime_revenue=0, outstanding_ar=0,
                note="", duplicate_of_account="", chow_current_account="") | fields


def reconcile(accounts, facilities=None, errors=None):
    sites = [facility()] if facilities is None else facilities
    return pipeline.reconcile(Roster(sites, {}, errors or [], STAMP), [PARENT, *accounts])


def actions(result):
    return result["facilities"][0]["actions"]


def test_normalization_and_exact_match():
    assert normalize("  Résidence O’Neill & Co. ") == "residence oneill and co"
    assert normalize_street("18 N.W. Oak Avenue") == "18 nw oak ave"
    assert normalize_street("P.O. Box 100") == "po box 100"
    result = reconcile([account()])
    item = result["facilities"][0]
    assert item["selected_id"] == "A1"
    assert item["candidates"][0]["signals"]["full_address"]
    assert item["facility"]["street"] == "18 Northwest Oak Avenue"
    assert item["normalized"]["street"] == "18 nw oak ave"
    assert actions(result)[0]["kind"] == "correct"


def test_fuzzy_corroboration_and_rank():
    close = account(name="Ceder House", billing_zip="44235", phone="")
    other = account("A2", name="Cedar Gardens", billing_street="99 N Oak Rd", phone="")
    item = reconcile([other, close])["facilities"][0]
    assert item["selected_id"] == "A1"
    assert item["candidates"][0]["name_similarity"] > 85
    assert item["candidates"][0]["score"] > item["candidates"][1]["score"]
    assert not item["candidates"][0]["signals"]["full_address"]


def test_multiple_candidates_and_missing_accounts():
    competing = account("A2", name="Cedar House West", parent_id="P2", phone="")
    preferred = reconcile([competing, account()])
    assert preferred["facilities"][0]["selected_id"] == "A1"
    assert [action["kind"] for action in actions(preferred)] == ["review"]
    assert reconcile([account(), account("A2")])["facilities"][0]["confidence"] == "review"
    assert actions(reconcile([]))[0]["kind"] == "create"
    distant = account(billing_city="Boulder", billing_state="CO", billing_zip="80301",
                      billing_street="919 Pearl St", phone="")
    assert actions(reconcile([distant]))[0]["kind"] == "review"


def distant_namesake(**fields):
    return account(parent_id="P2", billing_city="Boulder", billing_state="CO", billing_zip="80301",
                   billing_street="919 Pearl St", phone="303-555-0100") | fields


def test_distant_namesake_is_excluded_and_persisted_as_create_evidence(tmp_path):
    distant = distant_namesake()
    result = reconcile([distant])
    proposal, = actions(result)
    assert proposal["kind"] == "create"
    assert proposal["operations"][0]["fields"]["billing_city"] == "Hudson"
    path = tmp_path / "proposals.sqlite3"
    persist(path, result["facilities"], "P1", STAMP, True)
    row, = load_queue(path)
    excluded, = row["payload"]["proposal"]["evidence"]["excluded_candidates"]
    assert excluded["account"] == distant
    assert "Exact-name namesake excluded" in excluded["reason"]
    assert row["status"] == "pending"


@pytest.mark.parametrize("potential_connection", [
    {"phone": "330-555-0100"}, {"phone": ""}, {"billing_state": "OH"},
    {"billing_street": "PO Box 19"}, {"parent_id": "P1"},
    {"note": "Relocation under investigation"}, {"status": "Inactive"},
    {"chow_current_account": "A2"},
])
def test_namesake_exclusion_requires_complete_conflicting_evidence(potential_connection):
    result = reconcile([distant_namesake(**potential_connection)])
    assert [proposal["kind"] for proposal in actions(result)] == ["review"]
    assert not result["facilities"][0].get("excluded_candidates")


def test_distant_namesake_does_not_hide_rebranded_local_account():
    renamed = account("A2", name="Oak Nursing Center")
    result = reconcile([distant_namesake(), renamed])
    assert result["facilities"][0]["selected_id"] == "A2"
    assert [proposal["kind"] for proposal in actions(result)] == ["update"]


def test_incoming_relationship_keeps_distant_namesake_in_review():
    source = account("A2", name="Other Facility", billing_city="Salem", billing_zip="44460",
                     billing_street="1 Main St", phone="", duplicate_of_account="A1")
    result = reconcile([distant_namesake(), source])
    assert [proposal["kind"] for proposal in actions(result)] == ["review"]


def test_one_account_cannot_be_selected_for_two_facilities():
    sites = [facility(), facility(url="https://example.com/communities/other", name="Other House")]
    result = reconcile([account()], sites)
    assert all(row["selected_id"] is None for row in result["facilities"])


def test_duplicate_resolution_and_billing_protection():
    alternate = account("A2", phone="330-555-0101")
    resolution, = actions(reconcile([alternate, account()]))
    assert resolution["kind"] == "duplicate"
    patch, = resolution["operations"]
    assert patch["account_id"] == "A2"
    assert patch["fields"]["status"] == "Inactive"
    assert patch["fields"]["duplicate_of_account"] == "A1"
    assert actions(reconcile([alternate | {"lifetime_revenue": 5}, account()]))[0]["kind"] == "review"
    assert actions(reconcile([alternate | {"note": "Investigate balances"}, account()]))[0]["kind"] == "review"


@pytest.mark.parametrize("link_field", ["chow_current_account", "duplicate_of_account"])
def test_existing_relationships_select_current_and_prevent_repeat(link_field):
    old = account("A0", parent_id="P2", lifetime_revenue=100, outstanding_ar=25, **{link_field: "A1"})
    result = reconcile([old, account()])
    assert result["facilities"][0]["selected_id"] == "A1"
    assert actions(result)[0]["kind"] == "correct"
    assert actions(reconcile([old]))[0]["kind"] == "review"
    assert actions(reconcile([old, account(parent_id="P2")]))[0]["kind"] == "review"


@pytest.mark.parametrize(("revenue", "ar", "kind"), [
    (0, 0, "reparent"), (100, 0, "reparent"), (0, 25, "reparent"), (100, 25, "chow"),
    (None, 25, "review"), (100, None, "review"), ("unknown", 25, "review"),
    (True, 25, "review"), (float("nan"), 25, "review"), (-1, 25, "review"),
])
def test_ownership_sop(revenue, ar, kind):
    old = account(parent_id="P2", note="Historical note", lifetime_revenue=revenue, outstanding_ar=ar)
    action, = actions(reconcile([old]))
    assert action["kind"] == kind
    if kind == "reparent":
        assert action["operations"][0]["fields"]["parent_id"] == "P1"
        assert action["after"]["note"] == "Historical note"
    if kind == "chow":
        create, patch = action["operations"]
        assert create["fields"]["parent_id"] == "P1"
        assert not {"lifetime_revenue", "outstanding_ar"} & create["fields"].keys()
        assert patch["fields"] == {"chow_current_account": {"from_result": "new_account", "field": "account_id"}}
        assert action["after"]["old_account"] == action["before"] | patch["fields"]
    if kind == "review":
        assert not action["operations"]


def test_missing_financial_key_blocks_ownership():
    old = account(parent_id="P2")
    del old["outstanding_ar"]
    assert actions(reconcile([old]))[0]["kind"] == "review"


def test_incomplete_roster_blocks_stale_and_create():
    unrelated = account(name="Unlisted site", billing_street="1 Main St", billing_city="Salem",
                        billing_zip="44460", phone="")
    assert reconcile([unrelated])["counts"]["stale"] == 1
    result = reconcile([unrelated], errors=["Directory page failed"])
    assert result["counts"]["stale"] == result["counts"]["create"] == 0
    assert result["counts"]["review"] == 1


def test_incomplete_roster_supersedes_pending_absence_proposals(tmp_path):
    path = tmp_path / "proposals.sqlite3"
    unrelated = account(name="Unlisted site", billing_street="1 Main St", billing_city="Salem",
                        billing_zip="44460", phone="")
    for errors in ([], ["Incomplete roster"]):
        result = reconcile([unrelated], errors=errors)
        persist(path, result["facilities"] + result["unmatched_bellhaven_accounts"],
                "P1", STAMP, result["website_complete"])
    with sqlite3.connect(path) as db:
        assert dict(db.execute("SELECT kind, status FROM proposals")) == {
            "create": "superseded", "stale": "superseded", "review": "pending",
        }


def test_decisions_material_changes_and_supersession(tmp_path):
    path = tmp_path / "proposals.sqlite3"

    def save(phone, stamp=STAMP, updated_at=STAMP):
        result = reconcile([account(phone=phone, updated_at=updated_at)], [facility(scraped_at=stamp)])
        persist(path, result["facilities"], "P1", stamp, True)
        return actions(result)[0]

    first = save("330-555-0101")
    second = save("330-555-0101", stamp="later", updated_at="new server timestamp")
    assert first["fingerprint"] == second["fingerprint"]
    with sqlite3.connect(path) as db:
        assert db.execute("SELECT COUNT(*) FROM proposals").fetchone()[0] == 1
        for state in ("approved", "rejected"):
            db.execute("UPDATE proposals SET status = ?", (state,))
            db.commit()
            assert save("330-555-0101")["status"] == state
    changed = save("330-555-0102")
    assert changed["status"] == "pending"
    assert changed["fingerprint"] != first["fingerprint"]
    save("330-555-0103")
    with sqlite3.connect(path) as db:
        assert dict(db.execute("SELECT status, COUNT(*) FROM proposals GROUP BY status")) == {
            "pending": 1, "rejected": 1, "superseded": 1,
        }


def save_coaddress_review(path, selected, alternate):
    result = reconcile([selected, alternate])
    persist(path, result["facilities"], "P1", STAMP, True)
    return next(action for action in actions(result) if action["kind"] == "review")


@pytest.mark.parametrize("decision", ["approved", "rejected"])
def test_coaddress_review_reuses_legacy_decision_after_selected_phone_update(tmp_path, monkeypatch, decision):
    path = tmp_path / "proposals.sqlite3"
    selected = account(phone="330-555-0109")
    alternate = account("A2", name="Oak Home", parent_id="P2", phone="330-555-0102")
    corrected = selected | {"phone": facility()["phone"]}

    def legacy_fingerprint(value):
        return hashlib.sha256(storage.encode(value).encode()).hexdigest()

    with monkeypatch.context() as legacy:
        legacy.setattr(storage, "proposal_fingerprint", legacy_fingerprint)
        original = save_coaddress_review(path, selected, alternate)
        record_decision(path, ("P1", original["fingerprint"]), decision, "Confirm ownership", executable=False)
        reopened = save_coaddress_review(path, corrected, alternate)
        assert reopened["fingerprint"] != original["fingerprint"]
        assert reopened["status"] == "pending"
    for _ in range(2):
        refreshed = save_coaddress_review(path, corrected, alternate)
        assert refreshed["fingerprint"] == original["fingerprint"]
        assert refreshed["status"] == decision
    rows = {row["fingerprint"]: row for row in load_queue(path)}
    assert rows[original["fingerprint"]]["decision"]["reason"] == "Confirm ownership"
    assert rows[reopened["fingerprint"]]["status"] == "superseded"
    assert rows[reopened["fingerprint"]]["decision"] is None


@pytest.mark.parametrize("material_change", [
    {"account_id": "A3"}, {"parent_id": "P3"}, {"outstanding_ar": 25}, {"phone": "330-555-0100"},
    {"duplicate_of_account": "unverified-target"},
])
def test_coaddress_review_reopens_for_material_competitor_evidence(tmp_path, material_change):
    path = tmp_path / "proposals.sqlite3"
    selected = account()
    alternate = account("A2", name="Oak Home", parent_id="P2", phone="330-555-0102")
    original = save_coaddress_review(path, selected, alternate)
    record_decision(path, ("P1", original["fingerprint"]), "approved", "Confirm ownership", executable=False)
    changed = save_coaddress_review(path, selected, alternate | material_change)
    assert changed["fingerprint"] != original["fingerprint"]
    assert changed["status"] == "pending"
    assert next(row for row in load_queue(path) if row["fingerprint"] == original["fingerprint"])["status"] == "approved"


def response(*, html=None, body=None, status=200):
    return Mock(text=html, status_code=status, json=Mock(return_value=body))


DETAIL = """<h1>Facility</h1><dl class="detail">
<dt>Address</dt><dd>18 N.W. Oak Ave<br>Hudson, OH 44236</dd>
<dt>Care Offerings</dt><dd><span class="badge">Assisted Living</span></dd>
<dt>Phone</dt><dd>330-555-0100</dd></dl>"""


def website_pages():
    return {
        "/": response(html='<h1>Home</h1>We serve 3 communities. <a href="/communities">Directory</a>'
                    '<a href="/communities/featured?source=home">Featured</a>'),
        "/communities": response(html='<p>Page 1 of 2 · 2 communities listed</p>'
                               '<div class="cardgrid"><div class="card"><h3><a href="/communities/a">A</a></h3></div></div>'
                               '<div class="pager"><a href="/communities?page=2">Next →</a></div>'),
        "/communities?page=2": response(html='<p>Page 2 of 2 · 2 communities listed</p>'
                                      '<div class="cardgrid"><div class="card"><h3><a href="/communities/b">B</a></h3></div></div>'),
        "/communities/a": response(html=DETAIL.replace("Facility", "A")),
        "/communities/b": response(html=DETAIL.replace("Facility", "B")),
        "/communities/featured": response(html=DETAIL.replace("Facility", "Featured")),
    }


@pytest.mark.parametrize("failure", [None, "/communities?page=2", "/communities/featured", "/"])
def test_website_pagination_featured_and_incomplete_detection(failure):
    pages = website_pages()
    if failure:
        pages[failure] = response(status=503)
    session = Mock()
    session.get.side_effect = lambda url, **_: pages[url.removeprefix("https://example.com")]
    roster = scrape("https://example.com", session)
    assert roster.complete == (failure is None)
    if roster.complete:
        assert {site["name"] for site in roster.facilities} == {"A", "B", "Featured"}
        assert all(site["scraped_at"] and site["zip"] == "44236" for site in roster.facilities)


def test_featured_alias_with_same_details_is_deduplicated():
    pages = website_pages()
    pages["/communities/featured"] = pages["/communities/a"]
    session = Mock()
    session.get.side_effect = lambda url, **_: pages[url.removeprefix("https://example.com")]
    roster = scrape("https://example.com", session)
    assert len(roster.facilities) == 2
    assert len(roster.facilities[0]["source_urls"]) == 2
    assert not roster.complete


def test_paginated_crm_rejects_duplicates_and_handles_rate_limit():
    session = Mock()
    accounts = [account(f"A{i}") for i in range(50)]
    session.request.side_effect = [
        response(body={"data": accounts, "page": 1, "page_size": 50, "total": 51}),
        response(body={"data": [accounts[-1]], "page": 2, "page_size": 50, "total": 51}),
        response(status=429),
    ]
    with pytest.raises(SourceError, match="repeated account ID"):
        CRMClient("https://crm.example.com/api", "mock", session).accounts()
    with pytest.raises(SourceError, match="HTTP 429"):
        CRMClient("https://crm.example.com/api", "mock", session).accounts()
    session.request.side_effect = requests.Timeout
    with pytest.raises(SourceError, match="connection"):
        CRMClient("https://crm.example.com/api", "mock", session).accounts()


def test_write_transport_requires_opt_in_and_is_mocked():
    session = Mock()
    client = CRMClient("https://crm.example.com", "mock", session)
    with pytest.raises(SourceError, match="writes are disabled"):
        client.create_account({"name": "Candidate"})
    with pytest.raises(SourceError, match="writes are disabled"):
        client.update_account("A1", {"parent_id": "P1"})
    session.request.assert_not_called()
    session.request.return_value = response(body={"account_id": "A1"}, status=201)
    opted_in = CRMClient("https://crm.example.com", "mock", session, allow_writes=True)
    assert opted_in.create_account({"name": "Candidate"}) == {"account_id": "A1"}
    opted_in.update_account("A1", {"parent_id": "P1"})
    assert [call.args[0] for call in session.request.call_args_list] == ["POST", "PATCH"]


def test_repeated_pipeline_is_get_only(tmp_path, monkeypatch):
    pages = website_pages()
    env = tmp_path / ".env"
    env.write_text("BELLHAVEN_WEBSITE_URL=https://example.com\nCRM_API_BASE_URL=https://crm.example.com/api/v1\n")
    env.write_text(env.read_text() + "CRM_API_TOKEN=fixture-token\n")
    calls = []

    def request(self, method, url, **kwargs):
        calls.append(method)
        assert method == "GET"
        if url.startswith("https://crm.example.com/"):
            assert kwargs["headers"]["Authorization"] == "Bearer fixture-token"
            return response(body={"data": [PARENT], "page": 1, "page_size": 50, "total": 1})
        assert "Authorization" not in kwargs.get("headers", {})
        return pages[url.removeprefix("https://example.com")]

    monkeypatch.setattr(requests.Session, "request", request)
    output = tmp_path / "out"
    first = pipeline.run(output, env)
    second = pipeline.run(output, env)
    assert first["counts"] == second["counts"]
    assert first["counts"]["create"] == 3
    assert len(calls) == 14
    with sqlite3.connect(output / "proposals.sqlite3") as db:
        assert db.execute("SELECT count(*) FROM proposals WHERE status = 'pending'").fetchone()[0] == 3
    assert json.loads((output / "reconciliation.json").read_text())["website_complete"]
    for name in ("reconciliation.json", "reconciliation.md", "proposals.sqlite3"):
        assert b"fixture-token" not in (output / name).read_bytes()
