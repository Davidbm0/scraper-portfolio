# B2B Config-Driven Web Extraction & Defensive Endpoint Audit Engine

> **One Python engine, one declarative YAML config per authorized data source — built for reliable B2B ETL, structured CSV/JSON/JSONL feeds, and defensive anti-scraping / compliance audits.**

![B2B Web Extraction Architecture](assets/pipeline_architecture.png)

---

## 1. Business Problem Solved

Fragile one-off scraping scripts break every time a vendor tweaks a CSS class, rate-limits requests, or changes pagination. This engine separates **extraction infrastructure** (Python) from **target definitions** (YAML), delivering:
* **Structured B2B Output Ready for Clients:** Export simultaneously to **CSV** (Excel / Google Sheets), **JSON**, and **JSONL** (warehouse / BI ingestion) via `--format csv|json|jsonl|all`.
* **Automated Data-Quality Telemetry (`*.metrics.json`):** Every run writes row count, pages fetched, throughput (`rows/s`), required-field failure count, and per-column completeness (`%`) — catching broken selectors immediately instead of delivering silent empty rows.
* **Compliance-First Rate Limiting & Backoff:** Per-host cached `robots.txt` enforcement, polite inter-page throttling, and exponential backoff on `HTTP 429 / 5xx` honoring `Retry-After` headers.
* **Defensive Anti-Scraping & Endpoint Readiness Audit (`--audit-url`):** Built-in `defense_audit.py` module inspects `robots.txt`, CDN/WAF telemetry (`CF-Ray`, CloudFront, Akamai), rate-limit & security headers (`HSTS`, `CSP`, `Retry-After`), and recommends the proper compliant ingestion path (API-first JSON vs. static HTML vs. explicit partner API). **Strictly defensive — never bypasses CAPTCHAs, WAF challenges, or authentication gates.**

---

## 2. Quick Start

```bash
python -m venv .venv && .venv\Scripts\activate
pip install -r requirements.txt

# 1. Extract structured catalog into CSV + JSON + JSONL + quality metrics
python scraper.py --config config/books.yaml --format all --max-pages 3

# 2. Run a defensive anti-scraping / endpoint readiness audit
python scraper.py --audit-url https://books.toscrape.com

# 3. Run offline unit tests
python -m unittest discover -s tests -v
```

---

## 3. Declarative YAML Configuration (Add a Source in ~15 Lines)

```yaml
name: catalog_feed
start_urls:
  - https://books.toscrape.com/
item_selector: "article.product_pod"
pagination_next: "li.next a"
delay_s: 1.0
max_pages: 5
max_retries: 3
fields:
  title:  { selector: "h3 a", extract: "attr:title", required: true }
  price:  { selector: "p.price_color", extract: "price", required: true }
  rating: { selector: "p.star-rating", extract: "rating" }
  stock:  { selector: "p.instock" }
```

Extraction normalizers: `text` (default), `attr:<name>`, `price` (currency-stripped numeric), `rating` (1–5 integer), `multi` (pipe-delimited list).

---

## 4. Sample Output & Telemetry

### Clean JSON Output (`output/books_toscrape.json`)
```json
[
  {
    "title": "A Light in the Attic",
    "price": "51.77",
    "rating": "3",
    "stock": "In stock"
  },
  {
    "title": "Sharp Objects",
    "price": "47.82",
    "rating": "4",
    "stock": "In stock"
  }
]
```

### Automated Run Telemetry (`output/books_toscrape.metrics.json`)
```json
{
  "pages_fetched": 2,
  "rows_extracted": 40,
  "elapsed_s": 1.84,
  "rows_per_sec": 21.7,
  "required_field_failures": 0,
  "field_completeness_pct": {
    "title": 100.0,
    "price": 100.0,
    "rating": 100.0,
    "stock": 100.0
  }
}
```

---

## 5. Production Scaling Architecture

* **Static HTML & Public APIs:** Handled directly by `scraper.py` (minimal RAM, zero browser overhead).
* **Authorized JS-Rendered Portals:** Plug a Playwright fetcher directly in front of `parse_items()` — the YAML schema, normalization, metrics, and CSV/JSON/Sheets export layer stay identical.
* **Website Owners (Anti-Scraping Defense):** Use `defense_audit.py` to verify `robots.txt`, rate-limit headers, and missing HTTP hardening headers on your own public endpoints.

---

*Built by **David Pocol** — Web Data Pipelines, Anti-Scraping & Automation Engineer.*
