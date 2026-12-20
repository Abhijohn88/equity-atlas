"""Standalone Read-Only Source-of-Truth Data Audit & Summary Workflow.

Scans watchlist.json and live Supabase tables (companies, financials, quarantine_queue)
with zero AI judgment, compares each company's age (ipo_year) against exact verified
fiscal years collected, and writes:
  1. validation_summary.json (machine-readable authoritative counts)
  2. validation_summary.md   (human-readable summary table for GitHub Actions Job Summary)
"""

import argparse
from datetime import datetime, timezone
import json
import os
from typing import Any, Dict, List

from supabase_client import SupabaseClient
from validator import evaluate_history_completeness


def _load_watchlist(path: str = "watchlist.json") -> Dict[str, dict]:
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f).get("markets", {})


def classify_company_age_vs_data(
    ipo_year: int,
    years_collected: List[int],
    target_end_year: int = 2025,
    window_years: int = 10,
) -> Dict[str, Any]:
    """Compare company age (ipo_year) against collected fiscal years with zero guesswork."""
    unique_years = sorted(set(y for y in years_collected if isinstance(y, int)))
    if not unique_years:
        window_start = max(ipo_year, target_end_year - window_years + 1)
        expected_seq = list(range(window_start, target_end_year + 1))
        return {
            "expected_years": len(expected_seq),
            "collected_years": 0,
            "years_list": [],
            "years_range": "—",
            "missing_years": expected_seq,
            "gap_years": [],
            "age_data_match": False,
            "verified_2020_plus_no_gap": False,
            "audit_status": "NO_FINANCIALS",
        }

    res = evaluate_history_completeness(
        ipo_year=ipo_year,
        collected_fiscal_years=unique_years,
        target_end_year=target_end_year,
        window_years=window_years,
    )
    window_start = max(ipo_year, target_end_year - window_years + 1)
    years_in_window = [y for y in unique_years if y >= window_start]
    age_match = res.status in {"COMPLETE_FULL", "COMPLETE_YOUNG"}

    min_launch = max(ipo_year, 2020)
    recent_years = [y for y in years_in_window if y >= min_launch]
    recent_has_gap = any((recent_years[i] - recent_years[i - 1]) > 1 for i in range(1, len(recent_years))) if len(recent_years) >= 2 else False
    starts_at_launch = bool(recent_years) and recent_years[0] == min_launch
    reaches_recent = bool(recent_years) and recent_years[-1] >= (target_end_year - 1)
    verified_2020_plus_no_gap = starts_at_launch and reaches_recent and not recent_has_gap and not res.gap_years

    years_range = f"{min(unique_years)}–{max(unique_years)}" if len(unique_years) > 1 else str(unique_years[0])
    audit_status = res.status
    if not age_match and audit_status == "INCOMPLETE_BACKFILL" and verified_2020_plus_no_gap:
        audit_status = "VERIFIED_2020_PLUS_CONTINUOUS"

    return {
        "expected_years": res.expected_years,
        "collected_years": res.collected_years,
        "years_list": unique_years,
        "years_range": years_range,
        "missing_years": res.missing_years,
        "gap_years": res.gap_years,
        "age_data_match": age_match,
        "verified_2020_plus_no_gap": verified_2020_plus_no_gap,
        "audit_status": audit_status,
    }


def build_audit_summary(
    watchlist_markets: Dict[str, dict],
    companies_rows: List[dict],
    financials_rows: List[dict],
    quarantine_rows: List[dict],
    countries: List[str],
    target_end_year: int = 2025,
    window_years: int = 10,
) -> Dict[str, Any]:
    """Compute authoritative summary counts across flagship watchlist and entire Supabase database."""
    comp_map: Dict[tuple, dict] = {
        (str(r.get("country_code", "")).upper(), str(r.get("ticker", "")).upper()): r
        for r in companies_rows
    }

    years_by_company: Dict[tuple, List[int]] = {}
    for row in financials_rows:
        cc = str(row.get("country_code", "")).upper()
        tkr = str(row.get("ticker", "")).upper()
        end_date = str(row.get("end_date") or "")
        if len(end_date) >= 4 and end_date[:4].isdigit():
            years_by_company.setdefault((cc, tkr), []).append(int(end_date[:4]))

    quarantine_by_company: Dict[tuple, int] = {}
    for q in quarantine_rows:
        if q.get("resolved", False):
            continue
        key = (str(q.get("country_code", "")).upper(), str(q.get("ticker", "")).upper())
        quarantine_by_company[key] = quarantine_by_company.get(key, 0) + 1

    flagship_details: List[Dict[str, Any]] = []
    status_counts: Dict[str, int] = {}
    entity_counts: Dict[str, int] = {}
    by_market: Dict[str, Dict[str, int]] = {}

    for cc in countries:
        cc_u = cc.upper()
        market_items = watchlist_markets.get(cc_u, {}).get("tickers", [])
        mkt_stats = {
            "tracked": len(market_items),
            "with_financials": 0,
            "age_data_exact_match": 0,
            "verified_2020_plus_continuous": 0,
            "gap_detected": 0,
            "incomplete_backfill": 0,
            "no_financials": 0,
            "publish_ready": 0,
        }
        for item in market_items:
            tkr = str(item["ticker"]).upper()
            ipo_year = int(item.get("ipo_year") or (target_end_year - window_years + 1))
            key = (cc_u, tkr)
            c_row = comp_map.get(key, {})
            years_col = years_by_company.get(key, [])
            age_check = classify_company_age_vs_data(
                ipo_year=ipo_year,
                years_collected=years_col,
                target_end_year=target_end_year,
                window_years=window_years,
            )
            entity_status = str(c_row.get("entity_status") or "MISSING_IN_DB").upper()
            validation_status = str(c_row.get("validation_status") or "UNVERIFIED").upper()
            pub_ready = bool(c_row.get("publish_ready", False))
            q_count = quarantine_by_company.get(key, 0)

            status_counts[age_check["audit_status"]] = status_counts.get(age_check["audit_status"], 0) + 1
            entity_counts[entity_status] = entity_counts.get(entity_status, 0) + 1

            if age_check["collected_years"] > 0:
                mkt_stats["with_financials"] += 1
            if age_check["age_data_match"]:
                mkt_stats["age_data_exact_match"] += 1
            elif age_check["verified_2020_plus_no_gap"]:
                mkt_stats["verified_2020_plus_continuous"] += 1
            if age_check["audit_status"] == "GAP_DETECTED":
                mkt_stats["gap_detected"] += 1
            elif age_check["audit_status"] == "INCOMPLETE_BACKFILL":
                mkt_stats["incomplete_backfill"] += 1
            elif age_check["audit_status"] == "NO_FINANCIALS":
                mkt_stats["no_financials"] += 1
            if pub_ready:
                mkt_stats["publish_ready"] += 1

            flagship_details.append({
                "country_code": cc_u,
                "ticker": tkr,
                "name": item.get("name", ""),
                "lei": item.get("lei", ""),
                "ipo_year": ipo_year,
                "expected_years": age_check["expected_years"],
                "collected_years": age_check["collected_years"],
                "years_range": age_check["years_range"],
                "missing_years": age_check["missing_years"],
                "gap_years": age_check["gap_years"],
                "age_data_match": age_check["age_data_match"],
                "verified_2020_plus_no_gap": age_check["verified_2020_plus_no_gap"],
                "audit_status": age_check["audit_status"],
                "entity_status": entity_status,
                "validation_status": validation_status,
                "publish_ready": pub_ready,
                "quarantine_items": q_count,
            })
        by_market[cc_u] = mkt_stats

    total_tracked = len(flagship_details)
    total_with_fin = sum(1 for d in flagship_details if d["collected_years"] > 0)
    total_age_match = sum(1 for d in flagship_details if d["age_data_match"])
    total_2020_plus = sum(1 for d in flagship_details if (not d["age_data_match"]) and d["verified_2020_plus_no_gap"])
    total_gaps = sum(1 for d in flagship_details if d["audit_status"] == "GAP_DETECTED")
    total_no_fin = sum(1 for d in flagship_details if d["audit_status"] == "NO_FINANCIALS")
    total_pub_ready = sum(1 for d in flagship_details if d["publish_ready"])

    return {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "target_end_year": target_end_year,
        "history_window_years": window_years,
        "countries": [c.upper() for c in countries],
        "database_totals": {
            "total_companies_rows": len(companies_rows),
            "total_financials_rows": len(financials_rows),
            "total_quarantine_rows": len(quarantine_rows),
        },
        "flagship_summary": {
            "total_tracked": total_tracked,
            "with_financials": total_with_fin,
            "age_data_exact_match": total_age_match,
            "verified_2020_plus_continuous_pending_pre2020": total_2020_plus,
            "gap_detected": total_gaps,
            "incomplete_backfill_other": status_counts.get("INCOMPLETE_BACKFILL", 0),
            "no_financials": total_no_fin,
            "publish_ready_true": total_pub_ready,
            "by_audit_status": status_counts,
            "by_entity_status": entity_counts,
            "by_market": by_market,
        },
        "companies": flagship_details,
    }


def render_markdown_summary(summary: Dict[str, Any]) -> str:
    fs = summary["flagship_summary"]
    db = summary["database_totals"]
    lines = [
        "# Equity Atlas — Authoritative Data Audit Summary",
        f"Generated: `{summary['generated_at']}` | Target Window: `{summary['history_window_years']}Y ending FY{summary['target_end_year']}`",
        "",
        "## Headline Counts (Source of Truth)",
        "| Metric | Count |",
        "| --- | ---: |",
        f"| Flagship companies tracked (`PT, BE, HR, RO`) | **{fs['total_tracked']}** |",
        f"| Flagships with verified financial rows | **{fs['with_financials']}** |",
        f"| **Age vs. data collected — EXACT match** (`COMPLETE_FULL` / `COMPLETE_YOUNG`) | **{fs['age_data_exact_match']}** |",
        f"| Continuous `2020+` verified (no gaps; older years pending) | **{fs['verified_2020_plus_continuous_pending_pre2020']}** |",
        f"| Internal year gaps (`GAP_DETECTED`) | **{fs['gap_detected']}** |",
        f"| Incomplete (missing `2020+` years) | **{fs['incomplete_backfill_other']}** |",
        f"| No financials collected yet | **{fs['no_financials']}** |",
        f"| Marked `publish_ready = true` in DB | **{fs['publish_ready_true']}** |",
        f"| Total DB rows (`companies` / `financials` / `quarantine_queue`) | `{db['total_companies_rows']}` / `{db['total_financials_rows']}` / `{db['total_quarantine_rows']}` |",
        "",
        "## Breakdown by Market",
        "| Market | Tracked | With Data | Age=Data Match | 2020+ Continuous | Gaps | No Data | Publish Ready |",
        "| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    for cc, ms in fs["by_market"].items():
        lines.append(
            f"| **{cc}** | {ms['tracked']} | {ms['with_financials']} | {ms['age_data_exact_match']} | "
            f"{ms['verified_2020_plus_continuous']} | {ms['gap_detected']} | {ms['no_financials']} | {ms['publish_ready']} |"
        )

    lines.extend([
        "",
        "## Per-Company Audit Table",
        "| Market | Ticker | IPO | Collected / Expected | Years Range | Audit Status | Entity Status | Publish Ready | Missing Years |",
        "| --- | --- | ---: | :---: | :---: | --- | --- | :---: | --- |",
    ])
    for c in summary["companies"]:
        missing_str = ",".join(str(y) for y in c["missing_years"]) if c["missing_years"] else "—"
        lines.append(
            f"| {c['country_code']} | `{c['ticker']}` | {c['ipo_year']} | {c['collected_years']}/{c['expected_years']} | "
            f"{c['years_range']} | `{c['audit_status']}` | `{c['entity_status']}` | {'YES' if c['publish_ready'] else 'NO'} | {missing_str} |"
        )
    return "\n".join(lines) + "\n"


def _fetch_all(sb: SupabaseClient, table: str, select: str, page_size: int = 1000) -> List[dict]:
    rows: List[dict] = []
    offset = 0
    while True:
        batch = sb._request(
            "GET",
            table,
            params={"select": select, "limit": str(page_size), "offset": str(offset)},
        ) or []
        rows.extend(batch)
        if len(batch) < page_size:
            break
        offset += page_size
    return rows


def run_self_test() -> None:
    wl = {
        "PT": {
            "tickers": [
                {"ticker": "FULL", "name": "Full 10Y Co", "ipo_year": 1995, "lei": "L1"},
                {"ticker": "YNG", "name": "Young Co", "ipo_year": 2023, "lei": "L2"},
                {"ticker": "CONT", "name": "2020+ Co", "ipo_year": 2000, "lei": "L3"},
                {"ticker": "MISS", "name": "No Data Co", "ipo_year": 2001, "lei": "L4"},
            ]
        }
    }
    comps = [
        {"country_code": "PT", "ticker": "FULL", "entity_status": "ACTIVE", "validation_status": "VERIFIED", "publish_ready": True},
        {"country_code": "PT", "ticker": "YNG", "entity_status": "ACTIVE", "validation_status": "VERIFIED", "publish_ready": True},
        {"country_code": "PT", "ticker": "CONT", "entity_status": "ACTIVE", "validation_status": "VERIFIED", "publish_ready": False},
    ]
    fins = (
        [{"country_code": "PT", "ticker": "FULL", "end_date": f"{y}-12-31"} for y in range(2016, 2026)]
        + [{"country_code": "PT", "ticker": "YNG", "end_date": f"{y}-12-31"} for y in range(2023, 2026)]
        + [{"country_code": "PT", "ticker": "CONT", "end_date": f"{y}-12-31"} for y in range(2020, 2025)]
    )
    summary = build_audit_summary(wl, comps, fins, [], ["PT"], target_end_year=2025, window_years=10)
    fs = summary["flagship_summary"]
    assert fs["total_tracked"] == 4
    assert fs["with_financials"] == 3
    assert fs["age_data_exact_match"] == 2
    assert fs["verified_2020_plus_continuous_pending_pre2020"] == 1
    assert fs["no_financials"] == 1
    podr = classify_company_age_vs_data(1998, [2023, 2024], target_end_year=2025)
    assert podr["verified_2020_plus_no_gap"] is False and podr["audit_status"] == "INCOMPLETE_BACKFILL", podr
    snp = classify_company_age_vs_data(2001, [2020, 2021, 2022], target_end_year=2025)
    assert snp["verified_2020_plus_no_gap"] is False and snp["audit_status"] == "INCOMPLETE_BACKFILL", snp
    md = render_markdown_summary(summary)
    assert "Age vs. data collected — EXACT match" in md
    print("DATA AUDIT TESTS PASSED")


def main() -> None:
    parser = argparse.ArgumentParser(description="Authoritative read-only data audit summary")
    parser.add_argument("--mode", choices=["test", "audit"], default="test")
    parser.add_argument("--countries", default="PT,BE,HR,RO")
    parser.add_argument("--out-dir", default="audit_report")
    parser.add_argument("--target-end-year", type=int, default=2025)
    args = parser.parse_args()

    if args.mode == "test":
        run_self_test()
        return

    sb = SupabaseClient()
    wl = _load_watchlist()
    codes = [c.strip().upper() for c in args.countries.split(",") if c.strip()]
    companies_rows = _fetch_all(sb, "companies", "country_code,ticker,entity_status,history_status,validation_status,publish_ready")
    financials_rows = _fetch_all(sb, "financials", "country_code,ticker,end_date")
    quarantine_rows = _fetch_all(sb, "quarantine_queue", "country_code,ticker,reasons,resolved")

    summary = build_audit_summary(
        watchlist_markets=wl,
        companies_rows=companies_rows,
        financials_rows=financials_rows,
        quarantine_rows=quarantine_rows,
        countries=codes,
        target_end_year=args.target_end_year,
    )
    os.makedirs(args.out_dir, exist_ok=True)
    with open(os.path.join(args.out_dir, "validation_summary.json"), "w", encoding="utf-8") as f:
        json.dump(summary, f, indent=2)
    md = render_markdown_summary(summary)
    with open(os.path.join(args.out_dir, "validation_summary.md"), "w", encoding="utf-8") as f:
        f.write(md)

    print(json.dumps(summary["flagship_summary"], indent=2))
    gh_summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if gh_summary:
        with open(gh_summary, "a", encoding="utf-8") as f:
            f.write(md)


if __name__ == "__main__":
    main()
