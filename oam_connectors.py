"""Automated National OAM / Exchange Discovery Connectors (Zero-AI Workflow).

Currently implements:
  - Romania (RO): Bucharest Stock Exchange (BVB / IRIS) public portal (`bvb.ro`)
      * Discovers official `<TICKER>-Raport-anual-<YEAR>` / `Annual-report` NewsItems.
      * Prioritizes official cent-exact ESEF `.zip` packages (`<LEI>-YYYY-12-31-*-en.zip`).
      * Falls back to full Annual Report PDFs (skipping short Availability announcements).

Future slots:
  - Croatia (HR): ZSE / HANFA SRPI portal
  - Belgium (BE): FSMA STORI portal
"""

import argparse
from dataclasses import dataclass, field
from datetime import datetime, timezone
import json
import os
import re
from typing import Any, Dict, List, Optional, Tuple
import urllib.parse
import urllib.request

from config import PHASE1_MARKETS
from esef_parser import parse_esef_zip
from pipeline import _load_watchlist
from supabase_client import SupabaseClient
from validator import (
    evaluate_history_completeness,
    evaluate_publish_readiness,
    validate_filing_batch,
)

USER_AGENT = "Mozilla/5.0 (EquityAtlasBot/1.0; +https://equityatlas.local)"
BVB_BASE = "https://bvb.ro"
BVB_M_BASE = "https://m.bvb.ro"

# Regexes tuned to live BVB IRIS HTML
_NEWS_ITEM_RE = re.compile(
    r'href=["\'](?P<path>/FinancialInstruments/SelectedData/NewsItem/[^"\']+)["\']',
    re.IGNORECASE,
)
_INFOCONT_FILE_RE = re.compile(
    r'href=["\'](?P<path>(?:https?://(?:www\.|m\.)?bvb\.ro)?/infocont/[^"\']+\.(?:zip|pdf))["\']',
    re.IGNORECASE,
)
_ANNUAL_SLUG_RE = re.compile(
    r"(?:raport[-_\s]*anual|annual[-_\s]*report|situatii[-_\s]*financiare[-_\s]*anuale)[^/]*?(20[12]\d)",
    re.IGNORECASE,
)
_SKIP_FILE_RE = re.compile(
    r"(?:availab|disponibilitat|comply[-_]?or[-_]?explain|aplici[-_]?sau[-_]?explici|convocat|notice|announcement)",
    re.IGNORECASE,
)
_ESEF_ZIP_RE = re.compile(r"([A-Z0-9]{20})[-_](20[12]\d)[-_]12[-_]31.*\.(zip)$", re.IGNORECASE)


@dataclass
class BvbFilingDiscovery:
    country_code: str
    ticker: str
    lei: str
    year: int
    news_url: str
    esef_zip_urls: List[str] = field(default_factory=list)
    pdf_urls: List[str] = field(default_factory=list)

    @property
    def best_url(self) -> Optional[str]:
        return (self.esef_zip_urls[0] if self.esef_zip_urls else (self.pdf_urls[0] if self.pdf_urls else None))


def _http_get_bytes(url: str, timeout: int = 45) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read()


def _abs_bvb_url(path: str) -> str:
    if path.startswith("http"):
        return path
    return urllib.parse.urljoin(BVB_BASE, path)


def parse_bvb_news_links(html: str, ticker: str, target_years: Tuple[int, int] = (2020, 2025)) -> List[Tuple[int, str]]:
    """Extract (year, absolute_news_url) pairs for annual reports from BVB HTML."""
    found: Dict[int, str] = {}
    tkr_upper = ticker.upper()
    for match in _NEWS_ITEM_RE.finditer(html):
        path = match.group("path")
        # Ensure link belongs to this ticker
        slug = path.rsplit("/", 2)[-2] if "/" in path else path
        if not slug.upper().startswith(f"{tkr_upper}-") and f"-{tkr_upper}-" not in slug.upper():
            continue
        ym = _ANNUAL_SLUG_RE.search(slug)
        if not ym:
            continue
        yr = int(ym.group(1))
        if target_years[0] <= yr <= target_years[1] and yr not in found:
            found[yr] = _abs_bvb_url(path)
    return sorted(found.items(), key=lambda x: x[0])


def parse_bvb_news_item_files(html: str, lei: str = "") -> Tuple[List[str], List[str]]:
    """Extract prioritized (esef_zip_urls, full_pdf_urls) from a BVB NewsItem HTML page."""
    zips: List[str] = []
    pdfs: List[str] = []
    lei_u = lei.upper()

    for m in _INFOCONT_FILE_RE.finditer(html):
        raw_url = _abs_bvb_url(m.group("path"))
        fname = raw_url.rsplit("/", 1)[-1]
        if _SKIP_FILE_RE.search(fname):
            continue
        if raw_url.lower().endswith(".zip"):
            if _ESEF_ZIP_RE.search(fname) or (lei_u and lei_u in fname.upper()):
                zips.append(raw_url)
        elif raw_url.lower().endswith(".pdf"):
            if re.search(r"(?:annual[-_]?report|raport[-_]?anual|financial[-_]?statements|merged)", fname, re.IGNORECASE):
                pdfs.append(raw_url)

    # Prefer English ESEF ZIPs and English Annual Report PDFs first
    zips.sort(key=lambda u: (0 if "-en." in u.lower() else 1, u))
    pdfs.sort(key=lambda u: (0 if re.search(r"[-_]en[-_\.]", u, re.IGNORECASE) else 1, u))
    return list(dict.fromkeys(zips)), list(dict.fromkeys(pdfs))


def discover_bvb_annual_filings(
    ticker: str,
    lei: str,
    target_years: Tuple[int, int] = (2020, 2025),
    pw_page: Any = None,
) -> List[BvbFilingDiscovery]:
    """Query BVB public issuer page + NewsItem pages to discover official ESEF ZIPs / PDFs."""
    urls_to_try = [
        f"{BVB_BASE}/FinancialInstruments/Details/FinancialInstrumentsDetails.aspx?s={ticker.upper()}&t=2",
        f"{BVB_M_BASE}/FinancialInstruments/Details/FinancialInstrumentsDetails.aspx?s={ticker.lower()}",
    ]
    news_hits: Dict[int, str] = {}
    if pw_page is not None:
        for page_url in urls_to_try:
            try:
                pw_page.goto(page_url, wait_until="networkidle", timeout=30000)
                pw_page.wait_for_timeout(1500)
                html = pw_page.content()
                for yr, n_url in parse_bvb_news_links(html, ticker, target_years=target_years):
                    news_hits.setdefault(yr, n_url)
                for tab_name in ("News", "Stiri", "Financials", "Informatii financiare"):
                    try:
                        loc = pw_page.locator(
                            f"a:has-text('{tab_name}'), button:has-text('{tab_name}'), li:has-text('{tab_name}')"
                        ).first
                        if loc.count() > 0:
                            loc.click(timeout=3000)
                            pw_page.wait_for_timeout(1500)
                            tab_html = pw_page.content()
                            for yr, n_url in parse_bvb_news_links(tab_html, ticker, target_years=target_years):
                                news_hits.setdefault(yr, n_url)
                    except Exception:
                        continue
            except Exception:
                continue
    else:
        for page_url in urls_to_try:
            try:
                html = _http_get_bytes(page_url, timeout=30).decode("utf-8", errors="ignore")
                for yr, n_url in parse_bvb_news_links(html, ticker, target_years=target_years):
                    news_hits.setdefault(yr, n_url)
            except Exception:
                continue

    discoveries: List[BvbFilingDiscovery] = []
    for yr, n_url in sorted(news_hits.items()):
        try:
            n_html = _http_get_bytes(n_url, timeout=30).decode("utf-8", errors="ignore")
            zips, pdfs = parse_bvb_news_item_files(n_html, lei=lei)
            if zips or pdfs:
                discoveries.append(
                    BvbFilingDiscovery(
                        country_code="RO",
                        ticker=ticker.upper(),
                        lei=lei.upper(),
                        year=yr,
                        news_url=n_url,
                        esef_zip_urls=zips,
                        pdf_urls=pdfs,
                    )
                )
        except Exception:
            continue
    return discoveries


def _fetch_existing_ro_years(sb: SupabaseClient) -> Dict[str, set]:
    rows = sb._request(
        "GET",
        "financials",
        params={"select": "ticker,end_date", "country_code": "eq.RO", "limit": "1000"},
    ) or []
    out: Dict[str, set] = {}
    for r in rows:
        ed = str(r.get("end_date") or "")
        if len(ed) >= 4 and ed[:4].isdigit():
            out.setdefault(str(r["ticker"]).upper(), set()).add(int(ed[:4]))
    return out


def run_ro_bvb_backfill(out_dir: str = "oam_benchmark") -> Dict[str, Any]:
    """Automated RO BVB/IRIS discovery + ESEF ZIP parse + validation + Supabase upsert."""
    sb = SupabaseClient()
    wl = _load_watchlist()
    ro_list = wl.get("RO", {}).get("tickers", [])
    market = PHASE1_MARKETS["RO"]
    existing = _fetch_existing_ro_years(sb)

    summary = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "renderer": "urllib",
        "checked": 0,
        "discovered_filings": 0,
        "promoted_zips": 0,
        "pdf_candidates_found": 0,
        "quarantined": 0,
        "errors": 0,
        "companies": [],
    }

    pw_ctx = None
    pw_browser = None
    pw_page = None
    try:
        try:
            from playwright.sync_api import sync_playwright

            pw_ctx = sync_playwright().start()
            pw_browser = pw_ctx.chromium.launch(headless=True)
            pw_page = pw_browser.new_page(user_agent=USER_AGENT)
            summary["renderer"] = "playwright"
        except Exception:
            pw_page = None
            summary["renderer"] = "urllib"

        for item in ro_list:
            ticker = item["ticker"].upper()
            lei = (item.get("lei") or "").upper()
            ipo_year = int(item.get("ipo_year") or 2016)
            have_years = existing.get(ticker, set())
            missing = [y for y in range(max(ipo_year, 2020), 2026) if y not in have_years]
            if not missing:
                continue

            summary["checked"] += 1
            rec: Dict[str, Any] = {
                "ticker": ticker,
                "missing_before": missing,
                "discovered": [],
                "promoted_years": [],
                "errors": [],
            }
            try:
                discoveries = discover_bvb_annual_filings(
                    ticker,
                    lei,
                    target_years=(min(missing), max(missing)),
                    pw_page=pw_page,
                )
            except Exception as exc:
                summary["errors"] += 1
                rec["errors"].append(str(exc)[:150])
                summary["companies"].append(rec)
                continue

            for disc in discoveries:
                if disc.year not in missing:
                    continue
                summary["discovered_filings"] += 1
                rec["discovered"].append({"year": disc.year, "zips": len(disc.esef_zip_urls), "pdfs": len(disc.pdf_urls), "url": disc.best_url})

                if disc.esef_zip_urls:
                    try:
                        raw_zip = _http_get_bytes(disc.esef_zip_urls[0], timeout=60)
                        periods = parse_esef_zip(raw_zip, target_currency=market.currency)
                        if not periods:
                            rec["errors"].append(f"{disc.year}: empty parse")
                            continue
                        v_res = validate_filing_batch(periods)
                        if not v_res.passed:
                            summary["quarantined"] += 1
                            sb.upsert_rows("quarantine_queue", [{
                                "country_code": "RO",
                                "ticker": ticker,
                                "filing_id": f"BVB-{ticker}-{disc.year}",
                                "gate_name": "RO_BVB_ESEF_ZIP",
                                "reasons": v_res.errors,
                            }])
                            continue

                        fin_rows = []
                        for p in periods:
                            fin_rows.append({
                                "country_code": "RO",
                                "ticker": ticker,
                                "period_label": p.period_label,
                                "end_date": p.end_date.isoformat(),
                                "currency": p.currency,
                                "facts_json": p.facts_millions,
                                "raw_facts_exact": p.raw_facts_exact,
                            })
                        dedup = {(r["country_code"], r["ticker"], r["period_label"]): r for r in fin_rows}
                        sb.upsert_rows("financials", list(dedup.values()), on_conflict="country_code,ticker,period_label")

                        all_years = sorted(have_years | {int(p.end_date.year) for p in periods})
                        comp = evaluate_history_completeness(ipo_year=ipo_year, collected_fiscal_years=all_years)
                        pub_ready = evaluate_publish_readiness("ACTIVE", comp.status, "VERIFIED")
                        sb.upsert_rows("companies", [{
                            "country_code": "RO",
                            "ticker": ticker,
                            "lei": lei,
                            "name": item.get("name", ticker),
                            "currency": market.currency,
                            "entity_status": "ACTIVE",
                            "history_status": comp.status,
                            "validation_status": "VERIFIED",
                            "publish_ready": pub_ready,
                        }], on_conflict="country_code,ticker")
                        have_years.update(int(p.end_date.year) for p in periods)
                        summary["promoted_zips"] += 1
                        rec["promoted_years"].append(disc.year)
                    except Exception as exc:
                        summary["errors"] += 1
                        rec["errors"].append(f"{disc.year}: {str(exc)[:150]}")
                elif disc.pdf_urls:
                    summary["pdf_candidates_found"] += 1

            summary["companies"].append(rec)
    finally:
        if pw_browser is not None:
            try:
                pw_browser.close()
            except Exception:
                pass
        if pw_ctx is not None:
            try:
                pw_ctx.stop()
            except Exception:
                pass

    os.makedirs(out_dir, exist_ok=True)
    with open(os.path.join(out_dir, "ro_bvb_discovery_summary.json"), "w", encoding="utf-8") as f:
        json.dump(summary, f, indent=2)
    print(json.dumps({k: v for k, v in summary.items() if k != "companies"}, indent=2))
    return summary


def run_self_test() -> None:
    sample_index = '''
    <a href="/FinancialInstruments/SelectedData/NewsItem/SNG-Raport-anual-2025/2DC8B">Raport anual 2025</a>
    <a href="/FinancialInstruments/SelectedData/NewsItem/TLV-Raport-anual-2024/ABCD1">Ignore other ticker</a>
    <a href="/FinancialInstruments/SelectedData/NewsItem/SNG-Raport-semestrial-S1-2025/XYZ12">Ignore half year</a>
    '''
    hits = parse_bvb_news_links(sample_index, "SNG")
    assert hits == [(2025, "https://bvb.ro/FinancialInstruments/SelectedData/NewsItem/SNG-Raport-anual-2025/2DC8B")], hits

    sample_item = '''
    <a href="/infocont/infocont26/SNG_20260326075516_2025-Annual-Report-Availability.pdf">Availability</a>
    <a href="/infocont/infocont26/SNG_20260326082045_Annual-Report-2025-EN.pdf">Annual EN</a>
    <a href="/infocont/infocont26/SNG_20260326075550_2549009R7KJ38D9RW354-2025-12-31-1-ro.zip">ESEF RO</a>
    <a href="/infocont/infocont26/SNG_20260326075550_2549009R7KJ38D9RW354-2025-12-31-1-en.zip">ESEF EN</a>
    <a href="/infocont/infocont26/SNG_20260326075550_SNG-Comply-or-Explain-Statement.zip">Skip</a>
    '''
    zips, pdfs = parse_bvb_news_item_files(sample_item, lei="2549009R7KJ38D9RW354")
    assert len(zips) == 2 and "-en.zip" in zips[0], zips
    assert len(pdfs) == 1 and "Annual-Report-2025-EN.pdf" in pdfs[0], pdfs
    print("OAM CONNECTORS SELF-TEST PASSED")


def main() -> None:
    parser = argparse.ArgumentParser(description="Automated National OAM / Exchange Discovery Connectors")
    parser.add_argument("--mode", choices=["test", "run-ro"], default="test")
    parser.add_argument("--out-dir", default="oam_benchmark")
    args = parser.parse_args()
    if args.mode == "test":
        run_self_test()
    elif args.mode == "run-ro":
        run_ro_bvb_backfill(out_dir=args.out_dir)


if __name__ == "__main__":
    main()
