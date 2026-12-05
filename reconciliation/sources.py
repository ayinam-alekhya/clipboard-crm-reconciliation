"""Read the public roster and the authenticated account list."""
import math
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote, urljoin, urlsplit

import requests
from bs4 import BeautifulSoup
from dotenv import dotenv_values
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

from .matching import comparable


class SourceError(RuntimeError):
    pass


class CRMError(SourceError):
    def __init__(self, method, status=None):
        self.status = status
        message = f"HTTP {status}" if status is not None else "a connection or response error"
        super().__init__(f"CRM {method} failed with {message}.")


def utc_now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def read_session():
    retry = Retry(
        total=3, backoff_factor=0.5, backoff_max=10, retry_after_max=30,
        status_forcelist=(429, 500, 502, 503, 504), allowed_methods={"GET"},
    )
    session = requests.Session()
    session.mount("https://", HTTPAdapter(max_retries=retry))
    return session


def config(path=Path(".env")):
    values = dotenv_values(path, interpolate=False)
    keys = ("BELLHAVEN_WEBSITE_URL", "CRM_API_BASE_URL", "CRM_API_TOKEN")
    if any(not values.get(key) for key in keys):
        raise SourceError("Configure BELLHAVEN_WEBSITE_URL, CRM_API_BASE_URL and CRM_API_TOKEN in .env.")
    return [values[key] for key in keys]


class CRMClient:
    def __init__(self, base_url, token, session=None, *, allow_writes=False):
        base = base_url.rstrip("/")
        if urlsplit(base).scheme != "https" or not urlsplit(base).hostname:
            raise SourceError("CRM base URL must use HTTPS.")
        if base.endswith("/api"):
            base += "/v1"
        self.base = base if base.endswith("/api/v1") else base + "/api/v1"
        self._headers = {"Authorization": f"Bearer {token}"}
        self._token = token
        self.session = session if session is not None else read_session()
        self.write_session = session if session is not None else requests.Session()
        self.allow_writes = allow_writes

    def _request(self, method, path, **kwargs):
        try:
            transport = self.session if method == "GET" else self.write_session
            response = transport.request(
                method, self.base + path, headers=self._headers,
                timeout=(5, 20), allow_redirects=False, **kwargs,
            )
            if not 200 <= response.status_code < 300:
                raise CRMError(method, response.status_code)
            if self._token and isinstance(response.text, str) and self._token in response.text:
                raise CRMError(method)
            return response.json()
        except (requests.RequestException, ValueError):
            raise CRMError(method) from None

    def accounts(self):
        rows = []
        ids = set()
        page = 1
        total = None
        while True:
            body = self._request("GET", "/accounts", params={"page": page, "page_size": 50})
            if not isinstance(body, dict):
                raise SourceError("CRM account list did not return an object.")
            batch, size, count = (body.get(k) for k in ("data", "page_size", "total"))
            if (body.get("page") != page or not isinstance(batch, list)
                    or type(size) is not int or size != 50 or type(count) is not int or count < 0
                    or (total is not None and total != count)):
                raise SourceError("CRM pagination metadata is inconsistent.")
            total = count
            if len(batch) != min(size, max(0, total - len(rows))):
                raise SourceError("CRM account page is incomplete.")
            for row in batch:
                account_id = row.get("account_id") if isinstance(row, dict) else None
                if not isinstance(account_id, str) or not account_id or account_id in ids:
                    raise SourceError("CRM account page has a missing or repeated account ID.")
                ids.add(account_id)
                rows.append(row)
            if len(rows) == total:
                return rows
            page += 1

    def account(self, account_id):
        return self._request("GET", "/accounts/" + quote(account_id, safe=""))

    def create_account(self, payload):
        """Explicit opt-in transport. The sandbox does not document payload validation."""
        if not self.allow_writes:
            raise SourceError("CRM writes are disabled.")
        return self._request("POST", "/accounts", json=payload)

    def update_account(self, account_id, payload):
        """Explicit opt-in transport. No write contract or retry guarantee is assumed."""
        if not self.allow_writes:
            raise SourceError("CRM writes are disabled.")
        return self._request("PATCH", "/accounts/" + quote(account_id, safe=""), json=payload)


def find_parent(accounts):
    matches = [
        row for row in accounts
        if " ".join(row.get("name", "").casefold().split()) == "bellhaven senior living (parent account)"
        and row.get("parent_id") == "" and not row.get("billing_street")
        and row.get("status") == "Active"
    ]
    if len(matches) != 1:
        raise SourceError("Expected one active Bellhaven corporate parent.")
    return matches[0]


@dataclass
class Roster:
    facilities: list
    pages: dict
    errors: list
    scraped_at: str

    @property
    def complete(self):
        return bool(self.facilities) and not self.errors


def scrape(base_url, session=None, prior_count=0):
    session = session if session is not None else read_session()
    base = base_url.rstrip("/") + "/"
    origin = urlsplit(base)
    errors, pages, facilities = [], {}, []
    timestamp = utc_now()

    def canonical(href, current):
        parsed = urlsplit(urljoin(current, href))
        if (parsed.scheme, parsed.netloc) != (origin.scheme, origin.netloc):
            return None
        return parsed._replace(fragment="").geturl()

    def fetch(url):
        try:
            response = session.get(url, timeout=(5, 20), allow_redirects=False)
            if response.status_code != 200:
                raise ValueError
            return BeautifulSoup(response.text, "html.parser")
        except (requests.RequestException, ValueError):
            errors.append(f"Could not fetch {url}")
            return None

    def facility_links(soup, selector, current):
        links = set()
        for link in soup.select(selector):
            url = canonical(link["href"], current)
            if url and re.fullmatch(r"/communities/[^/]+/?", urlsplit(url).path):
                links.add(urlsplit(url)._replace(query="", path=urlsplit(url).path.rstrip("/")).geturl())
        return links

    home = fetch(base)
    featured = facility_links(home, "a[href]", base) if home is not None else set()
    home_count = None
    if home is not None:
        if not home.select_one('h1') or not home.select_one('a[href="/communities"]'):
            errors.append("Homepage is missing expected roster navigation.")
        advertised = re.search(r"\bserve (\d+) communities\b", home.get_text(" ", strip=True), re.I)
        if advertised:
            home_count = int(advertised[1])
    directory = set()
    page_url = urljoin(base, "/communities")
    expected = None
    while page_url:
        if page_url in pages or len(pages) >= 100:
            errors.append("Directory pagination repeated a page or exceeded its safety limit.")
            break
        soup = fetch(page_url)
        if soup is None:
            break
        links = facility_links(soup, ".cardgrid .card h3 a[href]", page_url)
        summary = re.search(r"Page (\d+) of (\d+)\s*·\s*(\d+) communities listed", soup.get_text(" ", strip=True))
        page_number = len(pages) + 1
        if not summary:
            errors.append(f"Directory page {page_number} has no roster metadata.")
            break
        current, total_pages, total_listed = map(int, summary.groups())
        if (current != page_number or current > total_pages or not links or directory.intersection(links)
                or expected not in (None, (total_pages, total_listed))):
            errors.append(f"Directory page {page_number} has inconsistent roster data.")
            break
        expected = total_pages, total_listed
        pages[page_url] = len(links)
        directory.update(links)
        next_links = [
            canonical(link["href"], page_url) for link in soup.select(".pager a[href]")
            if link.get_text(" ", strip=True).casefold().startswith("next")
        ]
        if current == total_pages and not next_links:
            break
        if (current >= total_pages or len(next_links) != 1 or not next_links[0]
                or urlsplit(next_links[0]).path != "/communities"):
            errors.append(f"Directory page {page_number} has invalid Next pagination.")
            break
        page_url = next_links[0]
    if not expected or (len(pages), len(directory)) != expected:
        errors.append("Directory pages and facility links did not reconcile to the advertised totals.")
    if home_count is not None and len(directory | featured) < home_count:
        errors.append(f"Homepage advertises {home_count} communities but fewer distinct links were found.")

    identities = {}
    for url in sorted(directory | featured):
        soup = fetch(url)
        if soup is None:
            continue
        try:
            fields = {dt.get_text(" ", strip=True): dt.find_next_sibling("dd")
                      for dt in soup.select("dl.detail dt")}
            address = fields["Address"]
            lines = [line.strip() for line in address.get_text("\n", strip=True).splitlines()]
            street, locality = lines
            city, state, zip_code = re.fullmatch(r"(.+),\s*([A-Z]{2})\s+(\d{5}(?:-\d{4})?)", locality).groups()
            name = soup.select_one("h1").get_text(" ", strip=True)
            care = [item.get_text(" ", strip=True) for item in fields["Care Offerings"].select(".badge")]
            if not (name and street and city and care and all(care)):
                raise ValueError
            facility = dict(url=url, name=name, street=street, city=city, state=state, zip=zip_code,
                            care_offerings=care, scraped_at=timestamp, in_directory=url in directory)
            for label in ("Phone", "Administrator"):
                field = fields.get(label)
                facility[label.lower()] = field.get_text(" ", strip=True) if field else ""
            normalized = comparable(facility)
            identity = tuple(normalized[key] for key in ("name", "street", "city", "state", "zip"))
            if identity in identities:
                existing = identities[identity]
                existing["source_urls"].append(url)
                existing["in_directory"] |= facility["in_directory"]
                errors.append(f"Multiple detail URLs identify one facility at {url}. Verify roster coverage.")
                continue
            facility["source_urls"] = [url]
            identities[identity] = facility
            facilities.append(facility)
        except (AttributeError, KeyError, ValueError):
            errors.append(f"Incomplete facility detail at {url}")
    if prior_count and len(facilities) < math.ceil(prior_count * 0.9):
        errors.append(f"Roster fell from {prior_count} to {len(facilities)} facilities, exceeding the 10% drop threshold.")
    return Roster(facilities, pages, errors, timestamp)
