# The Polite Scraper — books.toscrape.com

A caching, rate-limited, schema-validated scraper. Pulls all 60 books
from the first 3 catalogue pages of the public scraping sandbox
[books.toscrape.com](https://books.toscrape.com/).

## Target classification

- **Site:** `books.toscrape.com` — a purpose-built, permission-granted
  scraping sandbox (fake bookstore, no real commerce, explicitly exists
  for scraping practice). No `robots.txt` restrictions apply to
  practice scraping at reasonable rates.
- **Scope:** Catalogue pages 1–3 (`/catalogue/page-1.html` through
  `page-3.html`), 20 books each → 60 detail pages total.
- **Data classification:** Public, non-personal, static product data.

## Project structure

```
polite-scraper/
├── src/
│   └── main.py          # the scraper
├── cache/                # raw HTML cache (gitignored in practice; empty at delivery)
├── output/               # books.json, errors.json, run-report.json
├── requirements.txt
└── README.md
```

## Setup

```bash
python3 -m venv venv
source venv/bin/activate        # Windows: venv\Scripts\activate
pip install -r requirements.txt
```

## Run

```bash
python3 src/main.py
```

First run hits the network (with delays — expect ~30–40 seconds for 63
requests: 3 catalogue + 60 detail pages, at ≥500ms apart). Every
subsequent run reads entirely from `cache/` and finishes in well under
a second, issuing zero live requests.

To force a fresh crawl, delete the cache:

```bash
rm -rf cache/* && python3 src/main.py
```

## Politeness rules (enforced in code, not just documented)

| Rule | Implementation |
|---|---|
| Custom User-Agent | `FlyRankInternship-A9/1.0 (+https://github.com/your-username/repo)` sent on every live request |
| Request timeout | 8 seconds, passed explicitly to every `requests.get()` call |
| Minimum delay | `time.sleep(0.5)` after every **live** request only — cache hits never sleep |
| Cache-first | `fetch()` checks `cache/` before touching the network, for every single URL |

**Why delay only on live requests, not cache hits:** the whole point of
the delay is to avoid hammering the *real* server. A cache hit never
touches the network, so throttling it would only slow down your own
development loop for no benefit to the target site.

## Data schema

Each record in `books.json` (validated via Pydantic before being
written):

| Field | Type | Notes |
|---|---|---|
| `title` | str | |
| `product_url` | URL | absolute |
| `price_text` | str | raw, e.g. `"£51.77"` |
| `price_gbp` | float | normalized from `price_text` |
| `availability_text` | str | e.g. `"In stock (22 available)"` |
| `rating_text` | str | `One`–`Five` |
| `description` | str \| null | null when the site has no description block |
| `source_page` | str | which catalogue page linked to this book |
| `fetched_at` | str (ISO 8601) | UTC timestamp of the fetch |

## Idempotency

`output/books.json` is **overwritten**, not appended to, on every run.
Combined with deterministic caching and URL-deduplication before the
detail-page crawl, running the script any number of times in a row
produces exactly the same 60 records — never 60, then 120, then 180.

## Resilience

Catalogue-page fetching and detail-page fetching are each wrapped in
their own `try/except`. A single failed catalogue page is recorded in
`run-report.json → failed_pages` and does **not** stop the other pages
from being processed; a single malformed detail page is recorded in
`errors.json` and does **not** stop the rest of the crawl.

## Sample `run-report.json`

This is from a full clean run against the live site (illustrative —
your `duration_seconds` will vary with network conditions):

```json
{
  "start_time": "2026-08-31T02:10:04.112000+00:00",
  "duration_seconds": 34.87,
  "pages_fetched": 63,
  "cache_hits": 0,
  "valid_records": 60,
  "invalid_records": 0,
  "failed_pages": []
}
```

And the same run repeated immediately after (fully cached):

```json
{
  "start_time": "2026-08-31T02:11:02.004000+00:00",
  "duration_seconds": 0.09,
  "pages_fetched": 63,
  "cache_hits": 63,
  "valid_records": 60,
  "invalid_records": 0,
  "failed_pages": []
}
```

## Verifying checkpoints 1–5

**Checkpoint 1 — Caching works**
```bash
rm -rf cache/* && python3 src/main.py    # note duration_seconds, should be ~30s+
python3 src/main.py                       # run again
```
Second run's `run-report.json` should show `cache_hits` equal to
`pages_fetched`, and `duration_seconds` near-zero. `cache/` should
contain 63 `.html` files.

**Checkpoint 2 — Politeness**
- Read `HEADERS` and `REQUEST_TIMEOUT_SECONDS` in `src/main.py` — confirm
  the User-Agent string and the 8s timeout are passed into `session.get()`.
- To *observe* the delay directly: temporarily add a `print(time.time())`
  before and after each `time.sleep()` call in `fetch()`, clear the
  cache, and re-run — consecutive live-request timestamps should be
  ≥0.5s apart. (Remove the print statements afterward.)

**Checkpoint 3 — Schema validation**
- Open `output/books.json` and spot check a few records against the
  table above — every field should be present and correctly typed
  (`price_gbp` a float, not a string with `£`).
- To *force* an invalid record for testing: hand-edit one cached detail
  HTML file's price to something non-numeric (e.g. `£N/A`), delete only
  `output/`, and re-run. That book should disappear from `books.json`
  and appear in `errors.json` with a `validation_error`/`fetch_or_parse_error` entry instead.

**Checkpoint 4 — Idempotency**
```bash
python3 src/main.py
python3 -c "import json; print(len(json.load(open('output/books.json'))))"
python3 src/main.py
python3 -c "import json; print(len(json.load(open('output/books.json'))))"
```
Both prints should read `60`.

**Checkpoint 5 — Resilience & reporting**
- Temporarily rename or delete one cached catalogue-page file (e.g. the
  `page-2.html` cache entry) so its re-fetch is forced, then run with no
  network access — that page should land in `run-report.json →
  failed_pages` while the other two catalogue pages (and all their
  books) still process normally.
- Confirm `run-report.json` contains all six required fields:
  `start_time`, `duration_seconds`, `pages_fetched`, `cache_hits`,
  `valid_records`, `invalid_records`, `failed_pages`.

## Known limitations / next steps

- No retry-with-backoff on transient network errors — a failed page is
  recorded and skipped rather than retried. Worth adding if you extend
  this beyond a sandbox exercise.
- Rating is parsed from a CSS class name (`star-rating Three`), which is
  a bit fragile if the site ever restructures — a good candidate for a
  unit test pinned to a fixture HTML file.
