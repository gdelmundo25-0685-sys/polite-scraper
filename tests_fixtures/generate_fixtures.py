"""
Generates local HTML fixtures that mirror books.toscrape.com's real DOM
structure (verified against the site's documented markup), then drops
them straight into cache/ under the exact hashed filenames main.py would
use for the real URLs. This lets us exercise the full pipeline --
caching, parsing, schema validation, idempotency, reporting -- with zero
live network access.

We deliberately:
- Cache catalogue pages 1 and 2 fully (with all 40 detail pages).
- Leave catalogue page 3 UNCACHED, so main.py's live fetch attempt for it
  fails (this sandbox has no route to the real internet) -- exercising
  the try/except-per-page resilience path and populating failed_pages.
- Give one book a missing description, to exercise the Optional field.
- Give one book a malformed price, to exercise the invalid-record path.
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))
import main as scraper  # noqa: E402

CACHE_DIR = scraper.CACHE_DIR
CACHE_DIR.mkdir(parents=True, exist_ok=True)

RATINGS = ["One", "Two", "Three", "Four", "Five"]


def detail_html(title: str, price: str, availability: str, rating: str, description: str | None) -> str:
    desc_block = ""
    if description is not None:
        desc_block = f"""
        <div id="product_description">
          <h2>Product Description</h2>
        </div>
        <p>{description}</p>
        """
    return f"""
    <html><body>
      <div class="product_main">
        <h1>{title}</h1>
        <p class="price_color">{price}</p>
        <p class="instock availability">
            <i class="icon-ok"></i> {availability}
        </p>
        <p class="star-rating {rating}"></p>
      </div>
      {desc_block}
    </body></html>
    """


def catalogue_html(page_num: int, book_slugs: list[str]) -> str:
    articles = ""
    for slug in book_slugs:
        # Page 1 (index) style relative link vs deeper catalogue pages --
        # both resolve fine via urljoin against the real page URL, but we
        # mirror the "same directory" relative style used by page-N.html.
        href = f"{slug}/index.html"
        articles += f"""
        <article class="product_pod">
          <h3><a href="{href}" title="{slug}">{slug}</a></h3>
          <p class="price_color">£{20 + len(slug) % 30}.99</p>
        </article>
        """
    return f"<html><body><div>Page {page_num}</div>{articles}</body></html>"


def write_cache(url: str, html: str) -> None:
    path = scraper._cache_path_for(url)
    path.write_text(html, encoding="utf-8")


# --- Build 40 books across catalogue pages 1 and 2 (page 3 left uncached) ---
book_urls_by_page = {1: [], 2: []}
counter = 0
for page_num in (1, 2):
    slugs = [f"book-{page_num}-{i}" for i in range(20)]
    page_url = scraper.CATALOGUE_PAGE_URLS[page_num - 1]
    write_cache(page_url, catalogue_html(page_num, slugs))

    for i, slug in enumerate(slugs):
        counter += 1
        detail_url = f"{scraper.BASE_URL}catalogue/{slug}/index.html"
        rating = RATINGS[counter % 5]
        description = f"A thrilling tale, book #{counter}." if counter != 5 else None
        # Inject one malformed price (book #12) to test invalid-record handling.
        price = "£not-a-price" if counter == 12 else f"£{10 + counter}.50"
        html = detail_html(
            title=f"Book Title {counter}",
            price=price,
            availability="In stock (19 available)",
            rating=rating,
            description=description,
        )
        write_cache(detail_url, html)

print(f"Wrote {len(list(CACHE_DIR.glob('*.html')))} cache files.")
print("Catalogue page 3 intentionally left uncached to test failure handling.")
