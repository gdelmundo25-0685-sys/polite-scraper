"""
The Polite Scraper — books.toscrape.com

A caching, rate-limited, schema-validated scraper that pulls 60 book
records (first 3 catalogue pages) from the public scraping sandbox
https://books.toscrape.com/.

Design notes (the "why"):
- Caching is checked BEFORE every network call, keyed on the exact URL.
  This means re-running the script during development costs zero live
  requests once the cache is warm, and idempotency (always 60 records)
  falls out naturally because we always re-derive output from the same
  cached inputs rather than appending to a growing file.
- All I/O that can fail (network, parsing) is isolated per-page inside
  try/except blocks so one bad page can't take down the whole run.
- Pydantic is the single source of truth for "what a valid record looks
  like." Nothing gets written to books.json unless it passes validation.
"""

from __future__ import annotations

import json
import re
import sys
import time
import hashlib
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

import requests
from bs4 import BeautifulSoup
from pydantic import BaseModel, HttpUrl, ValidationError, field_validator

# --------------------------------------------------------------------------
# Configuration
# --------------------------------------------------------------------------

BASE_URL = "https://books.toscrape.com/"
# All three pages live under /catalogue/, so relative-link resolution
# (via urljoin against the *actual fetched URL*) is consistent whether
# we're looking at a listing page or a detail page.
CATALOGUE_PAGE_URLS = [f"{BASE_URL}catalogue/page-{i}.html" for i in (1, 2, 3)]

CACHE_DIR = Path(__file__).resolve().parent.parent / "cache"
OUTPUT_DIR = Path(__file__).resolve().parent.parent / "output"

USER_AGENT = "FlyRankInternship-A9/1.0 (+https://github.com/your-username/repo)"
REQUEST_TIMEOUT_SECONDS = 8
MIN_DELAY_BETWEEN_LIVE_REQUESTS_SECONDS = 0.5

HEADERS = {"User-Agent": USER_AGENT}


# --------------------------------------------------------------------------
# Schema
# --------------------------------------------------------------------------

class BookRecord(BaseModel):
    """Strict schema for one scraped book. Nothing reaches books.json
    without passing through this model."""

    title: str
    product_url: HttpUrl
    price_text: str
    price_gbp: float
    availability_text: str
    rating_text: str
    description: Optional[str] = None
    source_page: str
    fetched_at: str  # ISO 8601 timestamp, stored as str for clean JSON output

    @field_validator("title", "price_text", "availability_text", "rating_text")
    @classmethod
    def not_blank(cls, v: str) -> str:
        if not v or not v.strip():
            raise ValueError("field must not be blank")
        return v.strip()

    @field_validator("price_gbp")
    @classmethod
    def price_must_be_positive(cls, v: float) -> float:
        if v <= 0:
            raise ValueError("price_gbp must be a positive number")
        return v


# --------------------------------------------------------------------------
# Run statistics (feeds run-report.json)
# --------------------------------------------------------------------------

class RunStats:
    def __init__(self) -> None:
        self.start_time = datetime.now(timezone.utc)
        self.pages_fetched = 0   # total fetch operations, cache + live
        self.cache_hits = 0
        self.valid_records = 0
        self.invalid_records = 0
        self.failed_pages: list[dict] = []

    def to_report(self, duration_seconds: float) -> dict:
        return {
            "start_time": self.start_time.isoformat(),
            "duration_seconds": round(duration_seconds, 3),
            "pages_fetched": self.pages_fetched,
            "cache_hits": self.cache_hits,
            "valid_records": self.valid_records,
            "invalid_records": self.invalid_records,
            "failed_pages": self.failed_pages,
        }


# --------------------------------------------------------------------------
# Caching + fetching
# --------------------------------------------------------------------------

def _cache_path_for(url: str) -> Path:
    """Deterministic, filesystem-safe cache filename per URL."""
    digest = hashlib.sha256(url.encode("utf-8")).hexdigest()[:16]
    slug = re.sub(r"[^a-zA-Z0-9]+", "_", url).strip("_")[-60:]
    return CACHE_DIR / f"{digest}_{slug}.html"


def fetch(url: str, session: requests.Session, stats: RunStats) -> str:
    """Return HTML for `url`, using the cache if present.

    Only issues a live network request (with User-Agent + timeout) when
    the cache misses, and only sleeps the politeness delay after a LIVE
    request — cache hits are free and instant by design.
    """
    path = _cache_path_for(url)
    stats.pages_fetched += 1

    if path.exists():
        stats.cache_hits += 1
        return path.read_text(encoding="utf-8")

    response = session.get(url, headers=HEADERS, timeout=REQUEST_TIMEOUT_SECONDS)
    response.raise_for_status()
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    path.write_text(response.text, encoding="utf-8")

    # Politeness delay only applies to real network traffic.
    time.sleep(MIN_DELAY_BETWEEN_LIVE_REQUESTS_SECONDS)

    return response.text


# --------------------------------------------------------------------------
# Parsing
# --------------------------------------------------------------------------

def parse_catalogue_page(html: str, page_url: str) -> list[str]:
    """Extract absolute detail-page URLs from a catalogue listing page."""
    soup = BeautifulSoup(html, "html.parser")
    urls = []
    for anchor in soup.select("article.product_pod h3 a"):
        href = anchor.get("href")
        if href:
            # urljoin against the page's OWN url is what makes this correct
            # whether the page lives at the site root or inside /catalogue/.
            urls.append(requests.compat.urljoin(page_url, href))
    return urls


RATING_WORDS = {"One", "Two", "Three", "Four", "Five"}


def parse_price_gbp(price_text: str) -> float:
    """'£51.77' -> 51.77. Strips currency symbols/whitespace defensively."""
    cleaned = re.sub(r"[^0-9.]", "", price_text)
    return float(cleaned)


def parse_detail_page(html: str, url: str, source_page: str, fetched_at: str) -> dict:
    """Extract the 8 raw fields for one book detail page.

    Returns a plain dict; validation happens later via BookRecord so that
    parsing errors and schema errors are distinguishable in the report.
    """
    soup = BeautifulSoup(html, "html.parser")

    title_el = soup.select_one("div.product_main h1")
    title = title_el.get_text(strip=True) if title_el else ""

    price_el = soup.select_one("div.product_main p.price_color")
    price_text = price_el.get_text(strip=True) if price_el else ""

    availability_el = soup.select_one("div.product_main p.availability")
    availability_text = (
        availability_el.get_text(" ", strip=True) if availability_el else ""
    )

    rating_el = soup.select_one("div.product_main p.star-rating")
    rating_text = ""
    if rating_el:
        classes = rating_el.get("class", [])
        rating_text = next((c for c in classes if c in RATING_WORDS), "")

    # Description lives in a <p> immediately after #product_description,
    # and is genuinely absent on a handful of catalogue entries — hence
    # the schema allows null rather than requiring it.
    description = None
    desc_anchor = soup.select_one("#product_description")
    if desc_anchor:
        desc_p = desc_anchor.find_next_sibling("p")
        if desc_p:
            description = desc_p.get_text(strip=True)

    return {
        "title": title,
        "product_url": url,
        "price_text": price_text,
        "price_gbp": parse_price_gbp(price_text) if price_text else 0.0,
        "availability_text": availability_text,
        "rating_text": rating_text,
        "description": description,
        "source_page": source_page,
        "fetched_at": fetched_at,
    }


# --------------------------------------------------------------------------
# Orchestration
# --------------------------------------------------------------------------

def run() -> None:
    stats = RunStats()
    valid_records: list[dict] = []
    invalid_records: list[dict] = []
    session = requests.Session()

    # Step 1: walk the 3 catalogue pages, collect detail-page URLs.
    # (url, source_page) pairs, deduped while preserving first-seen order
    # so re-runs are deterministic -> idempotent output.
    seen: dict[str, str] = {}
    for page_url in CATALOGUE_PAGE_URLS:
        try:
            html = fetch(page_url, session, stats)
            for book_url in parse_catalogue_page(html, page_url):
                seen.setdefault(book_url, page_url)
        except Exception as exc:  # noqa: BLE001 - one bad page must not kill the run
            stats.failed_pages.append({"page": page_url, "error": str(exc)})

    # Step 2: visit each detail page, parse + validate.
    for book_url, source_page in seen.items():
        try:
            html = fetch(book_url, session, stats)
            fetched_at = datetime.now(timezone.utc).isoformat()
            raw = parse_detail_page(html, book_url, source_page, fetched_at)
            try:
                record = BookRecord(**raw)
                valid_records.append(json.loads(record.model_dump_json()))
                stats.valid_records += 1
            except ValidationError as ve:
                stats.invalid_records += 1
                invalid_records.append(
                    {"url": book_url, "type": "validation_error", "errors": ve.errors()}
                )
        except Exception as exc:  # noqa: BLE001
            stats.invalid_records += 1
            invalid_records.append(
                {"url": book_url, "type": "fetch_or_parse_error", "error": str(exc)}
            )

    # Step 3: write outputs. Overwriting (not appending) is what makes
    # duplicate runs idempotent — output always reflects exactly this run.
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    (OUTPUT_DIR / "books.json").write_text(
        json.dumps(valid_records, indent=2), encoding="utf-8"
    )
    (OUTPUT_DIR / "errors.json").write_text(
        json.dumps(invalid_records, indent=2), encoding="utf-8"
    )

    duration = (datetime.now(timezone.utc) - stats.start_time).total_seconds()
    (OUTPUT_DIR / "run-report.json").write_text(
        json.dumps(stats.to_report(duration), indent=2), encoding="utf-8"
    )

    print(f"Done. {stats.valid_records} valid, {stats.invalid_records} invalid.")
    print(f"Pages fetched: {stats.pages_fetched} (cache hits: {stats.cache_hits})")
    if stats.failed_pages:
        print(f"WARNING: {len(stats.failed_pages)} catalogue page(s) failed.", file=sys.stderr)


if __name__ == "__main__":
    run()
