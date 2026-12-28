#!/usr/bin/env python3
"""
B2B Config-Driven Web Extraction & Compliance Engine.

One Python engine, one YAML config per target site.
Features:
  - Declarative YAML selectors, normalization (price, rating, attr, multi) & pagination
  - Multi-format structured export: CSV (Google Sheets/Excel ready), JSON, and JSONL
  - Automatic schema completeness & run telemetry metrics (<out>.metrics.json)
  - Compliant rate limiting: robots.txt cache + exponential backoff honoring HTTP 429 Retry-After
  - Defensive anti-scraping / endpoint readiness auditor (--audit-url)

Usage:
    python scraper.py --config config/books.yaml --format all
    python scraper.py --config config/quotes.yaml --max-pages 5 --format json
    python scraper.py --audit-url https://books.toscrape.com
"""
from __future__ import annotations

import argparse
import csv
import json
import sys
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urljoin, urlparse
from urllib.robotparser import RobotFileParser

import requests
import yaml
from bs4 import BeautifulSoup

from defense_audit import audit_endpoint, format_report_dict

USER_AGENT = "B2BConfigScraper/2.0 (+https://github.com/Davidbm0/scraper-portfolio)"
TIMEOUT = 15
RETRY_STATUSES = {429, 500, 502, 503, 504}
RATING_WORDS = {"One": 1, "Two": 2, "Three": 3, "Four": 4, "Five": 5}


@dataclass
class FieldSpec:
    name: str
    selector: str
    extract: str = "text"  # text | attr:<name> | rating | price | multi
    required: bool = False


@dataclass
class SiteConfig:
    name: str
    start_urls: list[str]
    item_selector: str
    fields: list[FieldSpec]
    pagination_next: str | None = None
    delay_s: float = 1.0
    max_pages: int = 10
    max_retries: int = 3


def load_config(path: Path) -> SiteConfig:
    raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    fields = [
        FieldSpec(
            name=name,
            selector=spec["selector"],
            extract=spec.get("extract", "text"),
            required=bool(spec.get("required", False)),
        )
        for name, spec in raw["fields"].items()
    ]
    return SiteConfig(
        name=raw["name"],
        start_urls=list(raw["start_urls"]),
        item_selector=raw["item_selector"],
        fields=fields,
        pagination_next=raw.get("pagination_next"),
        delay_s=float(raw.get("delay_s", 1.0)),
        max_pages=int(raw.get("max_pages", 10)),
        max_retries=int(raw.get("max_retries", 3)),
    )


class RobotsChecker:
    """Per-host cached robots.txt compliance checker."""

    def __init__(self, enabled: bool = True):
        self.enabled = enabled
        self._cache: dict[str, RobotFileParser | None] = {}

    def allowed(self, url: str) -> bool:
        if not self.enabled:
            return True
        parsed = urlparse(url)
        host = parsed.netloc
        if host not in self._cache:
            parser = RobotFileParser()
            parser.set_url(f"{parsed.scheme}://{host}/robots.txt")
            try:
                parser.read()
            except Exception:
                parser = None
            self._cache[host] = parser
        parser = self._cache[host]
        return True if parser is None else parser.can_fetch(USER_AGENT, url)


def fetch_html_with_backoff(session: requests.Session, url: str, max_retries: int = 3) -> str | None:
    """Fetch URL with exponential backoff; honors Retry-After on HTTP 429."""
    for attempt in range(1, max_retries + 1):
        try:
            resp = session.get(url, timeout=TIMEOUT)
            if resp.status_code in RETRY_STATUSES and attempt < max_retries:
                retry_after = resp.headers.get("Retry-After")
                wait_s = float(retry_after) if (retry_after and retry_after.isdigit()) else (2.0 ** attempt)
                print(f"  HTTP {resp.status_code} on {url}; backing off {wait_s:.1f}s (attempt {attempt}/{max_retries})", file=sys.stderr)
                time.sleep(min(wait_s, 30.0))
                continue
            resp.raise_for_status()
            return resp.text
        except requests.RequestException as exc:
            if attempt == max_retries:
                print(f"  ! failed after {max_retries} attempts on {url}: {exc}", file=sys.stderr)
                return None
            time.sleep(2.0 ** attempt)
    return None


def extract_value(node, extract: str) -> str:
    if extract.startswith("attr:"):
        return node.get(extract[5:], "") or ""
    if extract == "rating":
        classes = [c for c in node.get("class", []) if c in RATING_WORDS]
        return str(RATING_WORDS[classes[0]]) if classes else ""
    if extract == "price":
        return "".join(ch for ch in node.get_text(strip=True) if ch.isdigit() or ch == ".")
    return node.get_text(strip=True)


def parse_items(html: str, fields: list[FieldSpec], item_selector: str) -> list[dict[str, str]]:
    """Pure HTML parsing function — easily unit-tested offline."""
    soup = BeautifulSoup(html, "html.parser")
    rows: list[dict[str, str]] = []
    for item in soup.select(item_selector):
        row: dict[str, str] = {}
        for spec in fields:
            nodes = item.select(spec.selector)
            if not nodes:
                row[spec.name] = ""
            elif spec.extract == "multi":
                row[spec.name] = " | ".join(n.get_text(strip=True) for n in nodes)
            else:
                row[spec.name] = extract_value(nodes[0], spec.extract)
        rows.append(row)
    return rows


def compute_metrics(rows: list[dict[str, str]], fields: list[FieldSpec], elapsed_s: float, pages: int) -> dict:
    total = len(rows)
    completeness = {}
    for f in fields:
        non_empty = sum(1 for r in rows if str(r.get(f.name, "")).strip() != "")
        completeness[f.name] = round(100.0 * non_empty / total, 1) if total else 0.0
    required_failures = sum(
        1 for r in rows if any(f.required and not str(r.get(f.name, "")).strip() for f in fields)
    )
    return {
        "timestamp_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "pages_fetched": pages,
        "rows_extracted": total,
        "elapsed_s": round(elapsed_s, 2),
        "rows_per_sec": round(total / max(elapsed_s, 0.001), 1),
        "required_field_failures": required_failures,
        "field_completeness_pct": completeness,
    }


def scrape_site(config: SiteConfig, robots: RobotsChecker) -> tuple[list[dict[str, str]], dict]:
    session = requests.Session()
    session.headers["User-Agent"] = USER_AGENT
    rows: list[dict[str, str]] = []
    pages_fetched = 0
    t0 = time.perf_counter()

    for start_url in config.start_urls:
        url: str | None = start_url
        page = 0
        while url and page < config.max_pages:
            if not robots.allowed(url):
                print(f"  robots.txt disallows {url}, stopping cleanly.", file=sys.stderr)
                break
            html = fetch_html_with_backoff(session, url, max_retries=config.max_retries)
            if html is None:
                break

            page_rows = parse_items(html, config.fields, config.item_selector)
            rows.extend(page_rows)
            pages_fetched += 1
            print(f"  page {page + 1}: {len(page_rows)} items ({url})")

            soup = BeautifulSoup(html, "html.parser")
            next_url = None
            if config.pagination_next:
                nxt = soup.select_one(config.pagination_next)
                if nxt and nxt.get("href"):
                    next_url = urljoin(url, nxt["href"])
            url = next_url
            page += 1
            if url and page < config.max_pages:
                time.sleep(config.delay_s)

    metrics = compute_metrics(rows, config.fields, time.perf_counter() - t0, pages_fetched)
    return rows, metrics


def export_data(rows: list[dict[str, str]], base_path: Path, fieldnames: list[str], fmt: str) -> list[Path]:
    base_path.parent.mkdir(parents=True, exist_ok=True)
    written: list[Path] = []
    formats = ["csv", "json", "jsonl"] if fmt == "all" else [fmt]

    for f in formats:
        p = base_path.with_suffix(f".{f}")
        if f == "csv":
            with p.open("w", newline="", encoding="utf-8") as fh:
                writer = csv.DictWriter(fh, fieldnames=fieldnames)
                writer.writeheader()
                writer.writerows(rows)
        elif f == "json":
            p.write_text(json.dumps(rows, indent=2, ensure_ascii=False), encoding="utf-8")
        elif f == "jsonl":
            with p.open("w", encoding="utf-8") as fh:
                for r in rows:
                    fh.write(json.dumps(r, ensure_ascii=False) + "\n")
        written.append(p)
    return written


def main() -> int:
    ap = argparse.ArgumentParser(description="B2B config-driven web extraction & defense audit engine.")
    ap.add_argument("--config", type=Path, help="YAML site config, e.g. config/books.yaml")
    ap.add_argument("--out", type=Path, default=None, help="Base output path (default: output/<site>.csv)")
    ap.add_argument("--format", choices=["csv", "json", "jsonl", "all"], default="csv", help="Export format")
    ap.add_argument("--max-pages", type=int, default=None, help="Override max pages from config")
    ap.add_argument("--delay", type=float, default=None, help="Override polite request delay (seconds)")
    ap.add_argument("--ignore-robots", action="store_true", help="Skip robots.txt check (authorized targets only)")
    ap.add_argument("--audit-url", type=str, default=None, help="Run defensive anti-scraping & compliance audit on a URL")
    args = ap.parse_args()

    if args.audit_url:
        report = audit_endpoint(args.audit_url, user_agent=USER_AGENT)
        print(json.dumps(format_report_dict(report), indent=2))
        return 0

    if not args.config:
        ap.error("--config is required unless --audit-url is specified.")

    config = load_config(args.config)
    if args.max_pages is not None:
        config.max_pages = args.max_pages
    if args.delay is not None:
        config.delay_s = args.delay

    base_out = args.out or (Path("output") / config.name)
    rows, metrics = scrape_site(config, RobotsChecker(enabled=not args.ignore_robots))
    if not rows:
        print("No rows extracted — verify YAML selectors.", file=sys.stderr)
        return 1

    written = export_data(rows, base_out, [f.name for f in config.fields], args.format)
    metrics_path = base_out.with_suffix(".metrics.json")
    metrics_path.write_text(json.dumps(metrics, indent=2), encoding="utf-8")

    print(f"{config.name}: {metrics['rows_extracted']} rows across {metrics['pages_fetched']} page(s) "
          f"in {metrics['elapsed_s']}s ({metrics['rows_per_sec']} rows/s)")
    print("Written:", ", ".join(str(p) for p in written), "+", str(metrics_path))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
