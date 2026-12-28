#!/usr/bin/env python3
"""
Defensive Anti-Scraping & Endpoint Readiness Audit Module.

Inspects an authorized target URL (for site owners auditing their own defenses
or B2B engineers planning compliant data-extraction pipelines):
  - robots.txt policy verification
  - Rate-limiting & security headers (Retry-After, X-RateLimit-*, CSP, HSTS, Cache-Control)
  - CDN / WAF telemetry headers (Server, CF-Ray, Via, X-Cache)
  - Payload strategy recommendation (API/JSON vs static HTML vs authorized browser/API access)

Strictly defensive & compliant: never attempts to bypass CAPTCHAs, WAF challenges,
or authentication gates.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass
from urllib.parse import urlparse
from urllib.robotparser import RobotFileParser
import time
import requests


@dataclass
class DefenseAuditReport:
    url: str
    status_code: int
    latency_ms: float
    robots_allowed: bool
    content_type: str
    server_header: str
    cdn_waf_signals: list[str]
    rate_limit_headers: dict[str, str]
    security_headers_present: list[str]
    security_headers_missing: list[str]
    extraction_strategy: str


SECURITY_HEADERS = [
    "strict-transport-security",
    "content-security-policy",
    "x-frame-options",
    "x-content-type-options",
    "referrer-policy",
    "permissions-policy",
]


def audit_endpoint(url: str, user_agent: str = "B2BDataAudit/2.0", timeout: int = 15) -> DefenseAuditReport:
    parsed = urlparse(url)
    rp = RobotFileParser()
    rp.set_url(f"{parsed.scheme}://{parsed.netloc}/robots.txt")
    robots_allowed = True
    try:
        rp.read()
        robots_allowed = rp.can_fetch(user_agent, url)
    except Exception:
        robots_allowed = True

    t0 = time.perf_counter()
    resp = requests.get(url, headers={"User-Agent": user_agent}, timeout=timeout)
    latency_ms = round((time.perf_counter() - t0) * 1000.0, 1)

    hdrs = {k.lower(): v for k, v in resp.headers.items()}
    waf_signals: list[str] = []
    if "cf-ray" in hdrs or "cloudflare" in hdrs.get("server", "").lower():
        waf_signals.append("Cloudflare edge/WAF detected")
    if "x-amz-cf-id" in hdrs:
        waf_signals.append("AWS CloudFront detected")
    if "x-akamai-transformed" in hdrs or "akamai" in hdrs.get("server", "").lower():
        waf_signals.append("Akamai CDN/Bot Manager header detected")
    if resp.status_code in (403, 429):
        waf_signals.append(f"Active access/rate gate (HTTP {resp.status_code})")

    rate_hdrs = {
        k: v for k, v in hdrs.items()
        if any(tok in k for tok in ("ratelimit", "rate-limit", "retry-after"))
    }
    sec_present = [h for h in SECURITY_HEADERS if h in hdrs]
    sec_missing = [h for h in SECURITY_HEADERS if h not in hdrs]

    ctype = hdrs.get("content-type", "")
    if not robots_allowed:
        strategy = "STOP — disallowed by robots.txt; request explicit partner API/authorization."
    elif resp.status_code in (401, 403, 429):
        strategy = f"BLOCKED (HTTP {resp.status_code}) — use official API or partner credentials."
    elif "application/json" in ctype:
        strategy = "API-FIRST (JSON) — consume directly with schema validation & polite rate limiting."
    elif "text/html" in ctype and len(resp.text) > 500:
        strategy = "STATIC HTML — YAML selector pipeline with robots.txt compliance & backoff."
    else:
        strategy = "JS-RENDERED / SPARSE — verify official JSON API before considering authorized browser ingestion."

    return DefenseAuditReport(
        url=url,
        status_code=resp.status_code,
        latency_ms=latency_ms,
        robots_allowed=robots_allowed,
        content_type=ctype,
        server_header=hdrs.get("server", "unspecified"),
        cdn_waf_signals=waf_signals,
        rate_limit_headers=rate_hdrs,
        security_headers_present=sec_present,
        security_headers_missing=sec_missing,
        extraction_strategy=strategy,
    )


def format_report_dict(report: DefenseAuditReport) -> dict:
    return asdict(report)
