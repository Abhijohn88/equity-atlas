"""Equity Atlas CLI orchestrator: concurrent GitHub Actions -> Validate -> Supabase ingestion + PDF backfill + tests."""

import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import date
from decimal import Decimal
import json
import os
import re
import tempfile
import time
import urllib.request
import uuid
from typing import Dict, List, Optional

from config import PHASE1_MARKETS
from downloaders import download_and_parse_candidate, fetch_filings_index, parse_filings_index_payload
from esef_parser import parse_xbrl_json
from gleif_client import fetch_gleif_entity
try:
    from pdf_extractor import extract_financials_from_pdf
except ImportError:
    extract_financials_from_pdf = None
from ratio_engine import compute_screener_ratios, validate_accounting_identities
from storage import export_company_json, generate_sitemap, init_db, upsert_company, upsert_periods, upsert_ratios
from supabase_client import SupabaseClient
from validator import evaluate_history_completeness, evaluate_publish_readiness, validate_eod_price, validate_filing_batch


def _slug_ticker(company_name: str, lei: str) -> str:
    tokens = re.findall(r"[A-Z0-9]+", company_name.upper())
    core = "".join(t for t in tokens if t not in {"SA", "SE", "NV", "AD", "PLC", "AG", "SGPS"})
    return (core[:8] or lei[:8])


def _load_watchlist(path: str = "watchlist.json") -> Dict[str, dict]:
    if not os.path.exists(path):
        return {}
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f).get("markets", {})


def _send_alert_webhook(message: str) -> None:
    webhook_url = os.environ.get("ALERT_WEBHOOK_URL", "").strip()
    if not webhook_url:
        return
    payload = json.dumps({"content": message, "text": message}).encode("utf-8")
    req = urllib.request.Request(webhook_url, data=payload, headers={"Content-Type": "application/json"}, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=10):
            pass
    except Exception:
        pass


def _process_candidate(cand, market, watchlist_map: Dict[str, dict], watchlist_by_lei: Optional[Dict[str, dict]] = None) -> dict:
    wl_entry = (watchlist_by_lei or {}).get((cand.lei or "").upper())
    ticker = wl_entry["ticker"] if wl_entry else _slug_ticker(cand.company_name, cand.lei)
    gleif = fetch_gleif_entity(cand.lei)
    entity_status = gleif.entity_status if gleif else "UNKNOWN"
    incorporation_date = gleif.incorporation_date if gleif else None

    periods = download_and_parse_candidate(cand, target_currency=market.currency)
    if not periods:
        raise ValueError("No IFRS facts extracted")

    fin_rows = []
    years_found: List[int] = []
    prior_exact: Optional[Dict[str, float]] = None
    gate_failures: List[str] = []

    for p in sorted(periods, key=lambda x: x.end_date):
        if "total_assets" not in p.facts:
            continue
        facts_exact = {k: round(v, 2) for k, v in p.facts.items()}
        facts_m = {
            k: (round(v, 2) if k == "eps" else round(v / 1_000_000.0, 2))
            for k, v in facts_exact.items()
        }
        declared_tol = Decimal(str(getattr(p, "rounding_unit", 0.01) or 0.01))
        gate = validate_filing_batch(
            facts_exact,
            filing_currency=market.currency,
            expected_currency=market.currency,
            prior_facts=prior_exact,
            intra_filing_conflicts=getattr(p, "conflicts", None),
            declared_rounding_unit=declared_tol,
        )
        if not gate.passed:
            keys_str = ",".join(sorted(p.facts.keys()))
            gate_failures.extend([f"{e} [{p.period_label} keys={keys_str}]" for e in gate.errors])
        else:
            prior_exact = facts_exact
            if p.end_date and len(p.end_date) >= 4:
                years_found.append(int(p.end_date[:4]))
            fin_rows.append({
                "country_code": market.code,
                "ticker": ticker,
                "period_label": p.period_label,
                "period_type": p.period_type,
                "end_date": p.end_date,
                "currency": market.currency,
                "facts_json": facts_m,
                "raw_facts_exact": facts_exact,
                "source_filing_id": cand.filing_id,
            })

    effective_failures = [] if fin_rows else gate_failures
    ipo_year = watchlist_map.get(ticker, {}).get("ipo_year")
    completeness = evaluate_history_completeness(ipo_year=ipo_year, collected_fiscal_years=years_found)
    publish_ready = evaluate_publish_readiness(entity_status, completeness.status, "VERIFIED" if not effective_failures else "QUARANTINED")
    return {
        "ticker": ticker,
        "cand": cand,
        "entity_status": entity_status,
        "incorporation_date": incorporation_date,
        "publish_ready": publish_ready,
        "fin_rows": fin_rows,
        "gate_failures": effective_failures,
        "completeness": completeness,
    }


def ingest_country_to_supabase(country_code: str, limit: int = 25, max_workers: int = 6, force: bool = False) -> Dict[str, int]:
    t0 = time.monotonic()
    market = PHASE1_MARKETS[country_code.upper()]
    sb = SupabaseClient()
    seen_ids = sb.get_ingested_filing_ids(market.code)
    candidates = fetch_filings_index(market.filings_xbrl_country, page_size=max(limit * 4, 100))

    wl_markets = _load_watchlist()
    wl_list = wl_markets.get(market.code, {}).get("tickers", [])
    wl_tickers = {item["ticker"]: item for item in wl_list}
    wl_by_lei = {item["lei"].upper(): item for item in wl_list if item.get("lei")}

    pending = []
    stats = {"checked": 0, "skipped": 0, "promoted": 0, "quarantined": 0, "incomplete_history": 0, "errors": 0}
    for cand in candidates:
        if len(pending) >= limit:
            break
        stats["checked"] += 1
        if wl_by_lei and (cand.lei or "").upper() not in wl_by_lei:
            stats["skipped"] += 1
            continue
        if not force and cand.filing_id in seen_ids:
            stats["skipped"] += 1
            continue
        pending.append(cand)

    with ThreadPoolExecutor(max_workers=max_workers) as pool:
        future_map = {pool.submit(_process_candidate, cand, market, wl_tickers, wl_by_lei): cand for cand in pending}
        for fut in as_completed(future_map):
            cand = future_map[fut]
            try:
                res = fut.result()
                if res["gate_failures"]:
                    stats["quarantined"] += 1
                    sb.upsert_rows("quarantine_queue", [{
                        "country_code": market.code,
                        "ticker": res["ticker"],
                        "filing_id": cand.filing_id,
                        "gate_name": "PHASE1_MATH_SCALE",
                        "reasons": res["gate_failures"],
                    }])
                    sb.upsert_rows("filings_log", [{
                        "filing_id": cand.filing_id,
                        "country_code": market.code,
                        "lei": cand.lei,
                        "company_name": cand.company_name,
                        "period_end": cand.period_end or "2025-12-31",
                        "source_url": cand.json_url or cand.package_url or "",
                        "status": "quarantined",
                        "notes": "; ".join(res["gate_failures"])[:300],
                    }], on_conflict="filing_id")
                    continue

                comp = res["completeness"]
                if comp.status in {"INCOMPLETE_BACKFILL", "GAP_DETECTED"}:
                    stats["incomplete_history"] += 1
                    sb.upsert_rows("backfill_queue", [{
                        "country_code": market.code,
                        "ticker": res["ticker"],
                        "missing_years": comp.missing_years or comp.gap_years,
                        "status": "pending",
                    }], on_conflict="country_code,ticker")

                sb.upsert_rows("companies", [{
                    "country_code": market.code,
                    "ticker": res["ticker"],
                    "lei": cand.lei,
                    "name": cand.company_name,
                    "currency": market.currency,
                    "incorporation_date": res["incorporation_date"],
                    "entity_status": res["entity_status"],
                    "history_status": comp.status,
                    "validation_status": "VERIFIED",
                    "publish_ready": res["publish_ready"],
                }], on_conflict="country_code,ticker")
                sb.upsert_rows("financials", res["fin_rows"], on_conflict="country_code,ticker,period_label")
                sb.upsert_rows("filings_log", [{
                    "filing_id": cand.filing_id,
                    "country_code": market.code,
                    "lei": cand.lei,
                    "company_name": cand.company_name,
                    "period_end": cand.period_end or "2025-12-31",
                    "source_url": cand.json_url or cand.package_url or "",
                    "status": "ingested",
                    "notes": comp.status,
                }], on_conflict="filing_id")
                stats["promoted"] += 1
            except Exception as exc:
                stats["errors"] += 1
                sb.upsert_rows("filings_log", [{
                    "filing_id": cand.filing_id,
                    "country_code": market.code,
                    "lei": cand.lei,
                    "company_name": cand.company_name,
                    "period_end": cand.period_end or "2025-12-31",
                    "source_url": cand.json_url or cand.package_url or "",
                    "status": "error",
                    "notes": str(exc)[:300],
                }], on_conflict="filing_id")

    duration_ms = int((time.monotonic() - t0) * 1000)
    sb.upsert_rows("ingestion_audit", [{
        "run_id": f"{market.code}_{uuid.uuid4().hex[:12]}",
        "country_code": market.code,
        "tickers_checked": stats["checked"],
        "tickers_promoted": stats["promoted"],
        "tickers_quarantined": stats["quarantined"],
        "tickers_incomplete_history": stats["incomplete_history"],
        "duration_ms": duration_ms,
        "notes": json.dumps(stats),
    }], on_conflict="run_id")

    if stats["quarantined"] > 0 or stats["errors"] > 0:
        _send_alert_webhook(
            f"[Equity Atlas] {market.code}: promoted={stats['promoted']}, quarantined={stats['quarantined']}, errors={stats['errors']}"
        )
    return stats


def _download_pdf_if_url(pdf_path_or_url: str, tmp_dir: str) -> str:
    if pdf_path_or_url.startswith(("http://", "https://")):
        dest = os.path.join(tmp_dir, os.path.basename(pdf_path_or_url.split("?")[0]) or "report.pdf")
        req = urllib.request.Request(pdf_path_or_url, headers={"User-Agent": "EquityAtlas/1.0"})
        with urllib.request.urlopen(req, timeout=60) as resp, open(dest, "wb") as out:
            out.write(resp.read())
        return dest
    return pdf_path_or_url


def ingest_pdf_backfill_to_supabase(pdf_path: str, country_code: str, ticker: str) -> Dict[str, int]:
    """Extract pre-2020 digital/OCR PDF statements, validate cent-exact math, and promote to Supabase."""
    market = PHASE1_MARKETS[country_code.upper()]
    sb = SupabaseClient()
    with tempfile.TemporaryDirectory() as tmp:
        local_pdf = _download_pdf_if_url(pdf_path, tmp)
        extracted = extract_financials_from_pdf(local_pdf, default_currency=market.currency, target_currency=market.currency)

        promoted = 0
        quarantined = 0
        prior_exact: Optional[Dict[str, float]] = None
        fin_rows = []
        source_tag = os.path.basename(local_pdf)
        for p in extracted:
            gate = validate_filing_batch(p.facts_exact, p.currency, market.currency, prior_facts=prior_exact)
            if not gate.passed:
                quarantined += 1
                sb.upsert_rows("quarantine_queue", [{
                    "country_code": market.code,
                    "ticker": ticker.upper(),
                    "filing_id": f"{p.extraction_method}_{source_tag}_{p.fiscal_year}",
                    "gate_name": f"PDF_BACKFILL_{p.extraction_method.upper()}",
                    "reasons": gate.errors,
                }])
                continue
            prior_exact = p.facts_exact
            fin_rows.append({
                "country_code": market.code,
                "ticker": ticker.upper(),
                "period_label": p.period_label,
                "period_type": "annual",
                "end_date": p.end_date,
                "currency": market.currency,
                "facts_json": p.facts_millions,
                "raw_facts_exact": p.facts_exact,
                "source_filing_id": f"{p.extraction_method}:{source_tag}",
            })
            promoted += 1

        if fin_rows:
            sb.upsert_rows("financials", fin_rows, on_conflict="country_code,ticker,period_label")
        return {"promoted": promoted, "quarantined": quarantined}


def run_self_test() -> None:
    # 1. Verify filings.xbrl.org JSON:API index parser
    mock_index = {
        "data": [{
            "id": "filing_pt_edp_2025",
            "attributes": {
                "period_end": "2025-12-31",
                "json_url": "/filings/123/report.json",
                "package_url": "/filings/123/package.zip",
            },
            "relationships": {"entity": {"data": {"type": "entity", "id": "ent_1"}}},
        }],
        "included": [{
            "type": "entity",
            "id": "ent_1",
            "attributes": {"identifier": "529900ABCDEF12345678", "name": "EDP - Energias de Portugal, S.A."},
        }],
    }
    cands = parse_filings_index_payload(mock_index, "PT")
    assert len(cands) == 1 and cands[0].company_name.startswith("EDP")

    # 2. Verify xBRL-JSON parser + BGN->EUR conversion
    mock_xbrl_json = {
        "facts": {
            "f1": {"value": 293000000.0, "dimensions": {"concept": "ifrs-full:Revenue", "period": "2025-01-01T00:00:00/2026-01-01T00:00:00", "unit": "iso4217:BGN"}},
            "f2": {"value": 49100000.0, "dimensions": {"concept": "ifrs-full:ProfitLoss", "period": "2025-01-01T00:00:00/2026-01-01T00:00:00", "unit": "iso4217:BGN"}},
            "f3": {"value": 270000000.0, "dimensions": {"concept": "ifrs-full:Assets", "period": "2025-12-31T00:00:00", "unit": "iso4217:BGN", "ifrs-full:ConsolidatedAndSeparateFinancialStatementsAxis": "ifrs-full:ConsolidatedMember"}},
            "f4": {"value": 219000000.0, "dimensions": {"concept": "ifrs-full:Equity", "period": "2025-12-31T00:00:00", "unit": "iso4217:BGN"}},
        }
    }
    periods = parse_xbrl_json(mock_xbrl_json, target_currency="EUR")
    assert len(periods) == 1
    assert abs(periods[0].facts["revenue"] / 1_000_000.0 - 149.81) < 0.05

    # 3. Verify Phase 0: Company Age & History Completeness
    young_ok = evaluate_history_completeness(ipo_year=2023, collected_fiscal_years=[2023, 2024, 2025], target_end_year=2025)
    assert young_ok.status == "COMPLETE_YOUNG"
    old_missing = evaluate_history_completeness(ipo_year=2013, collected_fiscal_years=[2021, 2022, 2023, 2024, 2025], target_end_year=2025)
    assert old_missing.status == "INCOMPLETE_BACKFILL" and len(old_missing.missing_years) == 5
    gap_bad = evaluate_history_completeness(ipo_year=2020, collected_fiscal_years=[2020, 2021, 2023, 2024, 2025], target_end_year=2025)
    assert gap_bad.status == "GAP_DETECTED" and gap_bad.gap_years == [2022]

    # 4. Verify Phase 1: Accounting Identity, Scale Anomaly, Currency Lock & Price Guard
    bad_cent = validate_filing_batch({"total_assets": 100.00, "equity": 60.00, "total_liabilities": 39.98, "revenue": 50.0}, "EUR", "EUR")
    assert not bad_cent.passed and "BALANCE_SHEET_MISMATCH" in bad_cent.errors[0]
    bad_conflict = validate_filing_batch({"total_assets": 100.0, "equity": 60.0, "revenue": 50.0}, "EUR", "EUR", existing_same_period={"revenue": 50.05})
    assert not bad_conflict.passed and "CONFLICT_CROSS_FILING" in bad_conflict.errors[0]
    assert not evaluate_publish_readiness("ACTIVE", "INCOMPLETE_BACKFILL", "VERIFIED")
    assert evaluate_publish_readiness("ACTIVE", "COMPLETE_YOUNG", "VERIFIED")
    bad_bs = validate_filing_batch({"total_assets": 100.0, "equity": 40.0, "total_liabilities": 30.0, "revenue": 50.0}, "EUR", "EUR")
    assert not bad_bs.passed and "BALANCE_SHEET_MISMATCH" in bad_bs.errors[0]
    bad_scale = validate_filing_batch(
        {"total_assets": 100000.0, "equity": 60000.0, "total_liabilities": 40000.0, "revenue": 50000.0},
        "EUR", "EUR", prior_facts={"total_assets": 100.0, "revenue": 50.0},
    )
    assert not bad_scale.passed and any("SCALE_ANOMALY" in e for e in bad_scale.errors)
    bad_fx = validate_filing_batch({"total_assets": 100.0, "equity": 60.0, "revenue": 50.0}, "RON", "EUR")
    assert not bad_fx.passed and "CURRENCY_MISMATCH" in bad_fx.errors[0]
    bad_px = validate_eod_price(close_price=2.0, prev_close=10.0, price_date=date(2025, 12, 12), reference_date=date(2025, 12, 12))
    assert not bad_px.passed and "PRICE_SPIKE_GUARD" in bad_px.errors[0]

    # 5. Verify Pre-2020 PDF Extractor + Phase 1 Gate
    with tempfile.TemporaryDirectory() as tmp:
        from reportlab.lib.pagesizes import letter
        from reportlab.platypus import Paragraph, SimpleDocTemplate, Table
        from reportlab.lib.styles import getSampleStyleSheet

        pdf_file = os.path.join(tmp, "sample_annual_report.pdf")
        doc = SimpleDocTemplate(pdf_file, pagesize=letter)
        styles = getSampleStyleSheet()
        story = [
            Paragraph("Consolidated Statement of Financial Position (in thousands of EUR)", styles["Normal"]),
            Table([
                ["Line Item", "2018", "2019"],
                ["Revenue", "120,000", "135,000"],
                ["Net Profit", "18,000", "21,000"],
                ["Total Assets", "250,000", "280,000"],
                ["Total Equity", "150,000", "170,000"],
                ["Total Liabilities", "100,000", "110,000"],
            ]),
        ]
        doc.build(story)

        pdf_periods = extract_financials_from_pdf(pdf_file, default_currency="EUR", target_currency="EUR")
        assert len(pdf_periods) == 2
        assert pdf_periods[0].fiscal_year == 2018 and pdf_periods[0].facts_millions["revenue"] == 120.0
        gate_ok = validate_filing_batch(pdf_periods[1].facts_millions, "EUR", "EUR", prior_facts=pdf_periods[0].facts_millions)
        assert gate_ok.passed
        assert pdf_periods[0].facts_exact["revenue"] == 120_000_000.0

        # 5b. Verify Scanned Image-Only PDF -> Tesseract OCR -> Cent-Exact Gatekeeper
        from PIL import Image, ImageDraw, ImageFont
        from reportlab.platypus import Image as RLImage
        img = Image.new("RGB", (1400, 700), "white")
        draw = ImageDraw.Draw(img)
        font = ImageFont.load_default(size=26) if hasattr(ImageFont, "load_default") else ImageFont.load_default()
        lines = [
            "Consolidated Statement of Financial Position (in thousands of EUR)",
            "Line Item                      2017        2018",
            "Revenue                     100,000     115,000",
            "Net Profit                   12,000      15,000",
            "Total Assets                200,000     220,000",
            "Total Equity                120,000     130,000",
            "Total Liabilities            80,000      90,000",
        ]
        for idx, line in enumerate(lines):
            draw.text((40, 40 + idx * 70), line, fill="black", font=font)
        scan_img_path = os.path.join(tmp, "scanned_page.png")
        img.save(scan_img_path)

        scanned_pdf = os.path.join(tmp, "scanned_annual_report.pdf")
        sdoc = SimpleDocTemplate(scanned_pdf, pagesize=letter)
        sdoc.build([RLImage(scan_img_path, width=500, height=250)])

        ocr_periods = extract_financials_from_pdf(scanned_pdf, default_currency="EUR", target_currency="EUR")
        assert len(ocr_periods) == 2 and ocr_periods[0].extraction_method == "ocr"
        assert ocr_periods[0].facts_exact["total_assets"] == 200_000_000.0
        ocr_gate = validate_filing_batch(ocr_periods[1].facts_exact, "EUR", "EUR", prior_facts=ocr_periods[0].facts_exact)
        assert ocr_gate.passed

        # 6. Verify SQLite + Ratios + JSON + Sitemap export
        db_path = os.path.join(tmp, "screener.db")
        conn = init_db(db_path)
        upsert_company(conn, "PT", "EDP", "EDP - Energias de Portugal", "EUR", 4184.0)
        facts_m = {k: round(v / 1_000_000.0, 2) for k, v in periods[0].facts.items()}
        assert not validate_accounting_identities(facts_m)
        periods[0].facts = facts_m
        upsert_periods(conn, "PT", "EDP", periods)
        ratios = compute_screener_ratios(facts_m, facts_m, price=3.80, shares_millions=4184.0, high_52w=4.20, low_52w=3.10)
        upsert_ratios(conn, "PT", "EDP", ratios)
        jpath = export_company_json(conn, "PT", "EDP", os.path.join(tmp, "api"))
        spath = generate_sitemap(conn, "https://equityatlas.example", os.path.join(tmp, "sitemap.xml"))
        assert os.path.exists(jpath) and os.path.exists(spath)
        conn.close()

    print("ALL TESTS PASSED")


def main() -> None:
    parser = argparse.ArgumentParser(description="Equity Atlas Data Engine")
    parser.add_argument("--mode", choices=["test", "ingest", "pdf-backfill"], default="test")
    parser.add_argument("--target", choices=["sqlite", "supabase"], default="supabase")
    parser.add_argument("--countries", default="PT,BE,HR,RO")
    parser.add_argument("--limit", type=int, default=25)
    parser.add_argument("--pdf-path", default="")
    parser.add_argument("--country", default="PT")
    parser.add_argument("--ticker", default="")
    parser.add_argument("--force", action="store_true")
    args = parser.parse_args()

    if args.mode == "test":
        run_self_test()
    elif args.mode == "ingest":
        for code in [c.strip().upper() for c in args.countries.split(",") if c.strip()]:
            if code not in PHASE1_MARKETS:
                print(f"Skipping unknown country: {code}", flush=True)
                continue
            try:
                print(f"[{code}] Starting ingestion (limit={args.limit})...", flush=True)
                stats = ingest_country_to_supabase(code, limit=args.limit, force=args.force)
                print(f"[{code}] {stats}", flush=True)
            except Exception as exc:
                print(f"[{code}] ERROR (continuing to next country): {exc}", flush=True)
    elif args.mode == "pdf-backfill":
        if not args.pdf_path or not args.ticker:
            raise ValueError("--pdf-path and --ticker are required for pdf-backfill")
        print(ingest_pdf_backfill_to_supabase(args.pdf_path, args.country, args.ticker))


if __name__ == "__main__":
    main()
