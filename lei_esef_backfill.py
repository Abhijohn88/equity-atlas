"""Targeted By-LEI Historical ESEF Backfill & Benchmark Discovery.

For every flagship company in watchlist.json (65/65 LEIs across PT, BE, HR, RO):
  1. Queries filings.xbrl.org directly by LEI (no newest-page limit!).
  2. Discovers the real `esef_start_year` and all `esef_years_available` from the regulator index.
  3. Downloads, validates (IFRS 5 + declared rounding + 12M duration + closing instant),
     and promotes every available 2020-2025 ESEF filing into Supabase.
  4. Writes an authoritative benchmark report comparing:
       - ESEF-Era Coverage (`esef_start_year` -> latest available)
       - Full 10Y / Listing-Era Coverage (pre-ESEF PDF backfill needed)
"""

import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
import json
import os
from typing import Any, Dict, List

from config import PHASE1_MARKETS
from downloaders import fetch_filings_by_lei
from pipeline import _load_watchlist, _process_candidate
from supabase_client import SupabaseClient


def _process_company_lei(
    code: str,
    item: dict,
    wl_tickers: Dict[str, dict],
    wl_by_lei: Dict[str, dict],
    seen_ids: set,
    force: bool = False,
) -> Dict[str, Any]:
    ticker = item["ticker"]
    lei = (item.get("lei") or "").upper()
    market = PHASE1_MARKETS[code]
    ipo_year = int(item.get("ipo_year") or 2016)
    result: Dict[str, Any] = {
        "country_code": code,
        "ticker": ticker,
        "name": item.get("name", ""),
        "lei": lei,
        "ipo_year": ipo_year,
        "esef_start_year": None,
        "esef_latest_year": None,
        "esef_years_available": [],
        "filings_found": 0,
        "promoted_filings": 0,
        "quarantined_filings": 0,
        "errors": 0,
        "fin_rows": [],
        "filings_log_rows": [],
        "quarantine_rows": [],
        "company_update": None,
        "note": "",
    }
    if not lei:
        result["note"] = "MISSING_LEI"
        return result

    try:
        candidates = fetch_filings_by_lei(lei, code, page_size=25)
    except Exception as exc:
        result["errors"] += 1
        result["note"] = f"INDEX_ERROR: {str(exc)[:120]}"
        return result

    result["filings_found"] = len(candidates)
    avail_years = sorted({
        int(c.period_end[:4])
        for c in candidates
        if c.period_end and len(c.period_end) >= 4 and c.period_end[:4].isdigit()
    })
    result["esef_years_available"] = avail_years
    if avail_years:
        result["esef_start_year"] = avail_years[0]
        result["esef_latest_year"] = avail_years[-1]

    for cand in candidates:
        if not force and cand.filing_id in seen_ids:
            continue
        try:
            res = _process_candidate(cand, market, wl_tickers, wl_by_lei)
            if res["gate_failures"]:
                result["quarantined_filings"] += 1
                print(f"[QUARANTINE] {code}:{ticker} {cand.filing_id} -> {'; '.join(res['gate_failures'][:3])[:240]}")
                result["quarantine_rows"].append({
                    "country_code": code,
                    "ticker": ticker,
                    "filing_id": cand.filing_id,
                    "gate_name": "LEI_ESEF_BACKFILL",
                    "reasons": res["gate_failures"],
                })
                result["filings_log_rows"].append({
                    "filing_id": cand.filing_id,
                    "country_code": code,
                    "lei": cand.lei,
                    "company_name": cand.company_name,
                    "period_end": cand.period_end or "2025-12-31",
                    "source_url": cand.json_url or cand.package_url or "",
                    "status": "quarantined",
                    "notes": "; ".join(res["gate_failures"])[:300],
                })
                continue

            result["fin_rows"].extend(res["fin_rows"])
            result["promoted_filings"] += 1
            result["company_update"] = {
                "country_code": code,
                "ticker": ticker,
                "lei": cand.lei,
                "name": cand.company_name,
                "currency": market.currency,
                "incorporation_date": res["incorporation_date"],
                "entity_status": res["entity_status"],
                "history_status": res["completeness"].status,
                "validation_status": "VERIFIED",
                "publish_ready": res["publish_ready"],
            }
            result["filings_log_rows"].append({
                "filing_id": cand.filing_id,
                "country_code": code,
                "lei": cand.lei,
                "company_name": cand.company_name,
                "period_end": cand.period_end or "2025-12-31",
                "source_url": cand.json_url or cand.package_url or "",
                "status": "ingested",
                "notes": "LEI_ESEF_BACKFILL",
            })
        except Exception as exc:
            result["errors"] += 1
            print(f"[ERROR] {code}:{ticker} {cand.filing_id} -> {str(exc)[:240]}")
            result["filings_log_rows"].append({
                "filing_id": cand.filing_id,
                "country_code": code,
                "lei": cand.lei,
                "company_name": cand.company_name,
                "period_end": cand.period_end or "2025-12-31",
                "source_url": cand.json_url or cand.package_url or "",
                "status": "error",
                "notes": str(exc)[:300],
            })
    return result


def render_benchmark_markdown(report: Dict[str, Any]) -> str:
    s = report["summary"]
    lines = [
        "# Equity Atlas — By-LEI ESEF Backfill & Benchmark Discovery",
        f"Generated: `{report['generated_at']}`",
        "",
        "## Headline Summary",
        "| Metric | Count |",
        "| --- | ---: |",
        f"| Flagships checked by LEI | **{s['checked']}** |",
        f"| Flagships with ESEF filings on `filings.xbrl.org` | **{s['with_esef_index']}** |",
        f"| Flagships with **0** filings on `filings.xbrl.org` | **{s['zero_esef_index']}** |",
        f"| New/updated filings promoted this run | **{s['promoted_filings']}** |",
        f"| Quarantined filings this run | **{s['quarantined_filings']}** |",
        f"| Fetch/parse errors | **{s['errors']}** |",
        f"| **ESEF-era exact matches** (all published ESEF years verified in DB) | **{s['esef_era_complete']}** |",
        "",
        "## Per-Company ESEF Benchmark",
        "| Market | Ticker | IPO | `esef_start_year` | Available ESEF Years | Verified DB Years | ESEF Complete? | Promoted | Quarantined |",
        "| --- | --- | ---: | :---: | --- | --- | :---: | ---: | ---: |",
    ]
    for c in report["companies"]:
        avail = ",".join(str(y) for y in c["esef_years_available"]) if c["esef_years_available"] else "NONE"
        db_yrs = ",".join(str(y) for y in c["db_years"]) if c["db_years"] else "—"
        esef_ok = "YES" if c["esef_era_complete"] else "NO"
        lines.append(
            f"| {c['country_code']} | `{c['ticker']}` | {c['ipo_year']} | {c['esef_start_year'] or '—'} | "
            f"{avail} | {db_yrs} | **{esef_ok}** | {c['promoted_filings']} | {c['quarantined_filings']} |"
        )
    return "\n".join(lines) + "\n"


def _fetch_db_years(sb: SupabaseClient) -> Dict[tuple, List[int]]:
    rows: List[dict] = []
    offset = 0
    while True:
        batch = sb._request("GET", "financials", params={"select": "country_code,ticker,end_date", "limit": "1000", "offset": str(offset)}) or []
        rows.extend(batch)
        if len(batch) < 1000:
            break
        offset += 1000
    by_co: Dict[tuple, set] = {}
    for r in rows:
        ed = str(r.get("end_date") or "")
        if len(ed) >= 4 and ed[:4].isdigit():
            key = (str(r.get("country_code", "")).upper(), str(r.get("ticker", "")).upper())
            by_co.setdefault(key, set()).add(int(ed[:4]))
    return {k: sorted(v) for k, v in by_co.items()}


def run_lei_backfill(countries: List[str], force: bool = False, max_workers: int = 5, out_dir: str = "lei_benchmark") -> Dict[str, Any]:
    sb = SupabaseClient()
    wl_markets = _load_watchlist()

    tasks = []
    for code in countries:
        wl_list = wl_markets.get(code, {}).get("tickers", [])
        wl_tickers = {item["ticker"]: item for item in wl_list}
        wl_by_lei = {item["lei"].upper(): item for item in wl_list if item.get("lei")}
        seen_ids = sb.get_ingested_filing_ids(code)
        for item in wl_list:
            tasks.append((code, item, wl_tickers, wl_by_lei, seen_ids))

    results: List[Dict[str, Any]] = []
    with ThreadPoolExecutor(max_workers=max_workers) as pool:
        futs = [pool.submit(_process_company_lei, c, it, wt, wl, si, force) for c, it, wt, wl, si in tasks]
        for fut in as_completed(futs):
            res = fut.result()
            if res["company_update"]:
                sb.upsert_rows("companies", [res["company_update"]], on_conflict="country_code,ticker")
            if res["fin_rows"]:
                # Deduplicate by (country_code, ticker, period_label) keeping last
                dedup = {(r["country_code"], r["ticker"], r["period_label"]): r for r in res["fin_rows"]}
                sb.upsert_rows("financials", list(dedup.values()), on_conflict="country_code,ticker,period_label")
            if res["quarantine_rows"]:
                sb.upsert_rows("quarantine_queue", res["quarantine_rows"])
            if res["filings_log_rows"]:
                sb.upsert_rows("filings_log", res["filings_log_rows"], on_conflict="filing_id")
            results.append(res)

    db_years_map = _fetch_db_years(sb)
    companies_out = []
    for r in sorted(results, key=lambda x: (x["country_code"], x["ticker"])):
        db_yrs = db_years_map.get((r["country_code"], r["ticker"]), [])
        avail = r["esef_years_available"]
        esef_complete = bool(avail) and all(y in db_yrs for y in avail)
        companies_out.append({
            "country_code": r["country_code"],
            "ticker": r["ticker"],
            "lei": r["lei"],
            "ipo_year": r["ipo_year"],
            "esef_start_year": r["esef_start_year"],
            "esef_years_available": avail,
            "db_years": db_yrs,
            "esef_era_complete": esef_complete,
            "promoted_filings": r["promoted_filings"],
            "quarantined_filings": r["quarantined_filings"],
            "errors": r["errors"],
            "note": r["note"],
        })

    report = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "summary": {
            "checked": len(companies_out),
            "with_esef_index": sum(1 for c in companies_out if c["esef_years_available"]),
            "zero_esef_index": sum(1 for c in companies_out if not c["esef_years_available"]),
            "promoted_filings": sum(c["promoted_filings"] for c in companies_out),
            "quarantined_filings": sum(c["quarantined_filings"] for c in companies_out),
            "errors": sum(c["errors"] for c in companies_out),
            "esef_era_complete": sum(1 for c in companies_out if c["esef_era_complete"]),
        },
        "companies": companies_out,
    }
    os.makedirs(out_dir, exist_ok=True)
    with open(os.path.join(out_dir, "esef_benchmark_summary.json"), "w", encoding="utf-8") as f:
        json.dump(report, f, indent=2)
    md = render_benchmark_markdown(report)
    with open(os.path.join(out_dir, "esef_benchmark_summary.md"), "w", encoding="utf-8") as f:
        f.write(md)

    print(json.dumps(report["summary"], indent=2))
    gh_summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if gh_summary:
        with open(gh_summary, "a", encoding="utf-8") as f:
            f.write(md)
    return report


def run_self_test() -> None:
    report = {
        "generated_at": "2026-12-17T00:00:00+00:00",
        "summary": {"checked": 1, "with_esef_index": 1, "zero_esef_index": 0, "promoted_filings": 2, "quarantined_filings": 0, "errors": 0, "esef_era_complete": 1},
        "companies": [{"country_code": "PT", "ticker": "EDP", "ipo_year": 1997, "esef_start_year": 2020, "esef_years_available": [2020, 2021, 2022, 2023, 2024, 2025], "db_years": [2020, 2021, 2022, 2023, 2024, 2025], "esef_era_complete": True, "promoted_filings": 2, "quarantined_filings": 0}],
    }
    md = render_benchmark_markdown(report)
    assert "ESEF-era exact matches" in md and "YES" in md
    print("LEI ESEF BACKFILL TESTS PASSED")


def main() -> None:
    parser = argparse.ArgumentParser(description="By-LEI Historical ESEF Backfill & Benchmark Discovery")
    parser.add_argument("--mode", choices=["test", "run"], default="test")
    parser.add_argument("--countries", default="PT,BE,HR,RO")
    parser.add_argument("--force", action="store_true")
    parser.add_argument("--out-dir", default="lei_benchmark")
    args = parser.parse_args()

    if args.mode == "test":
        run_self_test()
        return

    codes = [c.strip().upper() for c in args.countries.split(",") if c.strip()]
    run_lei_backfill(codes, force=args.force, out_dir=args.out_dir)


if __name__ == "__main__":
    main()
