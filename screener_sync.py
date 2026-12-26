"""Workflow 2: Data Structuring Engine — Verify publish_ready, compute Screener.in ratios, and export website-ready JSON."""

import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import date, datetime, timezone
import json
import math
import os
from typing import Any, Dict, List, Optional

from price_client import QuoteSnapshot, fetch_yahoo_quote, parse_yahoo_chart_payload
from ratio_engine import compute_cagr, compute_screener_ratios
from supabase_client import SupabaseClient
from validator import evaluate_history_completeness, evaluate_publish_readiness, validate_eod_price


def _load_watchlist(path: str = "watchlist.json") -> Dict[str, dict]:
    if not os.path.exists(path):
        return {}
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f).get("markets", {})


def _derive_shares_millions(latest_facts: Dict[str, Any], fallback_shares: float = 0.0) -> float:
    net_profit = latest_facts.get("net_profit")
    eps = latest_facts.get("eps")
    if net_profit and eps and abs(float(eps)) > 1e-6:
        shares = abs(float(net_profit) / float(eps))
        if shares > 0:
            return round(shares, 3)
    return float(fallback_shares or 0.0)


def _cagr_for_horizon(sorted_rows: List[dict], key: str, years: int) -> Optional[float]:
    if len(sorted_rows) <= years:
        return None
    start_val = (sorted_rows[-(years + 1)].get("facts_json") or {}).get(key)
    end_val = (sorted_rows[-1].get("facts_json") or {}).get(key)
    if start_val is None or end_val is None:
        return None
    val = compute_cagr(float(start_val), float(end_val), years)
    return round(val, 1) if val is not None else None


def _build_structured_tables(ordered_rows: List[dict]) -> Dict[str, List[Dict[str, Any]]]:
    """Structure raw financials into Screener.in P&L, Balance Sheet, and Cash Flow tables."""
    pnl: List[Dict[str, Any]] = []
    bs: List[Dict[str, Any]] = []
    cf: List[Dict[str, Any]] = []
    for row in ordered_rows:
        f = row.get("facts_json") or {}
        period = row.get("period_label")
        rev = f.get("revenue")
        ebit = f.get("operating_profit")
        opm = round((float(ebit) / float(rev)) * 100.0, 1) if rev and ebit and float(rev) > 0 else None
        pnl.append({
            "period": period,
            "end_date": row.get("end_date"),
            "revenue": rev,
            "operating_profit": ebit,
            "opm_pct": opm,
            "interest_expense": f.get("interest_expense"),
            "depreciation": f.get("depreciation"),
            "pbt": f.get("pbt"),
            "tax_expense": f.get("tax_expense"),
            "net_profit": f.get("net_profit"),
            "eps": f.get("eps"),
        })
        bs.append({
            "period": period,
            "end_date": row.get("end_date"),
            "equity": f.get("equity"),
            "borrowings": f.get("borrowings"),
            "total_liabilities": f.get("total_liabilities"),
            "total_assets": f.get("total_assets"),
            "cash": f.get("cash"),
        })
        cf.append({
            "period": period,
            "end_date": row.get("end_date"),
            "cfo": f.get("cfo"),
            "capex": f.get("capex"),
        })
    return {"profit_loss": pnl, "balance_sheet": bs, "cash_flow": cf}


def build_screener_record(
    country_code: str,
    ticker: str,
    yahoo_symbol: str,
    financial_rows: List[dict],
    quote: Optional[QuoteSnapshot],
    fallback_shares: float = 0.0,
) -> Optional[Dict[str, Any]]:
    """Compute Screener.in-standard ratios + multi-year CAGRs from verified financials & delayed quote."""
    if not financial_rows:
        return None
    ordered = sorted(financial_rows, key=lambda r: str(r.get("end_date", "")))
    latest = ordered[-1]
    latest_facts = dict(latest.get("facts_json") or {})
    shares_m = _derive_shares_millions(latest_facts, fallback_shares=fallback_shares)

    if quote is not None and (not math.isfinite(quote.price) or quote.price <= 0):
        quote = None
    price = quote.price if quote else 0.0
    high_52w = quote.high_52w if quote else 0.0
    low_52w = quote.low_52w if quote else 0.0

    sales_5y_ago = None
    if len(ordered) >= 6:
        sales_5y_ago = (ordered[-6].get("facts_json") or {}).get("revenue")

    ratios = compute_screener_ratios(
        latest_annual=latest_facts,
        ttm=latest_facts,
        price=price,
        shares_millions=shares_m,
        high_52w=high_52w,
        low_52w=low_52w,
        sales_5y_ago=float(sales_5y_ago) if sales_5y_ago is not None else None,
    )

    # The legacy ratio engine expects numeric inputs; never expose its zero sentinel.
    if quote is None:
        for key in ("price", "mcap", "pe", "pb", "ps", "evebitda", "divyld", "high_52w", "low_52w"):
            ratios[key] = None

    ebit_raw = latest_facts.get("operating_profit")
    int_exp_raw = latest_facts.get("interest_expense")
    ebit = float(ebit_raw) if ebit_raw is not None else None
    int_exp = abs(float(int_exp_raw)) if int_exp_raw is not None else None
    if quote is None or not price or price <= 0:
        for pk in ("price", "mcap", "pe", "pb", "ev", "ev_ebitda", "high_52w", "low_52w", "dma_50", "dma_200", "div_yield", "peg"):
            if pk in ratios:
                ratios[pk] = None
        ratios["price_available"] = False
    else:
        ratios["price_available"] = True
    ratios.update({
        "yahoo_symbol": yahoo_symbol,
        "currency": quote.currency if quote else latest.get("currency", "EUR"),
        "price_date": quote.price_date.isoformat() if quote else None,
        "dma_50": quote.dma_50 if quote else None,
        "dma_200": quote.dma_200 if quote else None,
        "shares_millions": round(shares_m, 3) if shares_m else None,
        "interest_coverage": round(ebit / int_exp, 2) if (ebit is not None and int_exp is not None and int_exp > 0) else None,
        "sales_cagr_3y": _cagr_for_horizon(ordered, "revenue", 3),
        "sales_cagr_5y": _cagr_for_horizon(ordered, "revenue", 5),
        "sales_cagr_10y": _cagr_for_horizon(ordered, "revenue", 10),
        "profit_cagr_3y": _cagr_for_horizon(ordered, "net_profit", 3),
        "profit_cagr_5y": _cagr_for_horizon(ordered, "net_profit", 5),
        "profit_cagr_10y": _cagr_for_horizon(ordered, "net_profit", 10),
        "years_available": [r.get("period_label") for r in ordered],
        "latest_period": latest.get("period_label"),
        "exact_cent_verified": all(r.get("raw_facts_exact") is not None for r in ordered),
    })

    return {
        "country_code": country_code.upper(),
        "ticker": ticker.upper(),
        "ratios_json": ratios,
    }


def build_website_company_payload(
    wl_item: dict,
    company_row: dict,
    financial_rows: List[dict],
    ratios_json: Dict[str, Any],
) -> Dict[str, Any]:
    """Assemble complete ready-to-render Screener.in JSON payload for a single company."""
    ordered = sorted(financial_rows, key=lambda r: str(r.get("end_date", "")))
    return {
        "company": {
            "country_code": company_row.get("country_code"),
            "ticker": company_row.get("ticker"),
            "name": company_row.get("name") or wl_item.get("name"),
            "lei": company_row.get("lei") or wl_item.get("lei"),
            "ipo_year": wl_item.get("ipo_year"),
            "currency": ratios_json.get("currency") or company_row.get("currency", "EUR"),
            "entity_status": company_row.get("entity_status", "UNKNOWN"),
            "history_status": company_row.get("history_status", "PENDING"),
            "data_source_note": "Statutory ESEF/OAM filings; price feed is decoupled and best-effort.",
            "validation_status": company_row.get("validation_status", "PENDING"),
            "publish_ready": bool(company_row.get("publish_ready", False)),
        },
        "ratios": ratios_json,
        "tables": _build_structured_tables(ordered),
    }


def export_website_bundle(
    export_dir: str,
    company_payloads: List[Dict[str, Any]],
    base_url: str = "",
) -> Dict[str, int]:
    """Write ready-to-website JSON files (screener_index.json, per-company JSON, sitemap.xml)."""
    os.makedirs(export_dir, exist_ok=True)
    # Remove stale company exports from previous runs without touching other files.
    from pathlib import Path
    for old in (Path(export_dir) / "companies").glob("*/*.json"):
        old.unlink()
    published_index: List[Dict[str, Any]] = []
    sitemap_urls: List[str] = [f"{base_url}/"]
    allowed_markets = {
        m.strip().upper()
        for m in os.environ.get("PUBLISH_MARKETS", "PT").split(",")
        if m.strip()
    }

    for payload in sorted(company_payloads, key=lambda p: (p["company"]["country_code"], p["company"]["ticker"])):
        comp = payload["company"]
        ratios = payload["ratios"]
        cc = comp["country_code"]
        if allowed_markets and str(cc or "").upper() not in allowed_markets:
            continue
        tkr = comp["ticker"]

        if comp.get("publish_ready") is not True:
            continue
        c_dir = os.path.join(export_dir, "companies", cc.lower())
        os.makedirs(c_dir, exist_ok=True)
        with open(os.path.join(c_dir, f"{tkr}.json"), "w", encoding="utf-8") as f:
            json.dump(payload, f, indent=2)

        if comp.get("publish_ready"):
            published_index.append({
                "country_code": cc,
                "ticker": tkr,
                "name": comp["name"],
                "currency": comp["currency"],
                "price": ratios.get("price"),
                "mcap": ratios.get("mcap"),
                "pe": ratios.get("pe"),
                "pb": ratios.get("pb"),
                "roe": ratios.get("roe"),
                "roce": ratios.get("roce"),
                "de": None,  # Held off export until stored borrowings are audited against filings
                "sales_cagr_3y": ratios.get("sales_cagr_3y"),
                "sales_cagr_5y": ratios.get("sales_cagr_5y"),
                "profit_cagr_3y": ratios.get("profit_cagr_3y"),
                "profit_cagr_5y": ratios.get("profit_cagr_5y"),
                "high_52w": ratios.get("high_52w"),
                "low_52w": ratios.get("low_52w"),
                "dma_50": ratios.get("dma_50"),
                "dma_200": ratios.get("dma_200"),
                "latest_period": ratios.get("latest_period"),
                "history_status": comp.get("history_status"),
                "exact_cent_verified": ratios.get("exact_cent_verified"),
            })
            sitemap_urls.append(f"{base_url}/{cc.lower()}/{tkr.lower()}/")

    index_doc = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "published_count": len(published_index),
        "total_structured_count": len(company_payloads),
        "companies": published_index,
    }
    with open(os.path.join(export_dir, "screener_index.json"), "w", encoding="utf-8") as f:
        json.dump(index_doc, f, indent=2)

    xml_items = "\n".join(f"  <url><loc>{u}</loc></url>" for u in sitemap_urls)
    with open(os.path.join(export_dir, "sitemap.xml"), "w", encoding="utf-8") as f:
        f.write(f'<?xml version="1.0" encoding="UTF-8"?>\n<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n{xml_items}\n</urlset>\n')

    return {"total_structured": len(company_payloads), "publish_ready": len(published_index)}


def sync_screener_ratios(countries: List[str], max_workers: int = 8, export_dir: str = "") -> Dict[str, int]:
    """Re-evaluate publish_ready, compute Screener-standard ratios + delayed prices, and export website bundle."""
    sb = SupabaseClient()
    wl = _load_watchlist()
    stats = {"checked": 0, "synced": 0, "publish_ready": 0, "price_failed": 0, "no_financials": 0}
    today = date.today()
    now_iso = datetime.now(timezone.utc).isoformat()

    tasks = []
    for code in countries:
        for item in wl.get(code, {}).get("tickers", []):
            tasks.append((code, item))

    def _process_one(code: str, item: dict) -> Dict[str, Any]:
        ticker = item["ticker"]
        yahoo_sym = item.get("yahoo_symbol", "")
        fin_rows = sb._request(
            "GET",
            "financials",
            params={
                "select": "period_label,end_date,currency,facts_json,raw_facts_exact",
                "country_code": f"eq.{code}",
                "ticker": f"eq.{ticker}",
                "order": "end_date.asc",
            },
        ) or []
        if not fin_rows:
            return {"status": "no_financials"}

        comp_rows = sb._request(
            "GET",
            "companies",
            params={
                "select": "country_code,ticker,lei,name,currency,entity_status,validation_status,shares_millions",
                "country_code": f"eq.{code}",
                "ticker": f"eq.{ticker}",
            },
        ) or []
        comp_row = comp_rows[0] if comp_rows else {
            "country_code": code,
            "ticker": ticker,
            "lei": item.get("lei"),
            "name": item.get("name"),
            "currency": wl.get(code, {}).get("currency", "EUR"),
            "entity_status": "UNKNOWN",
            "validation_status": "VERIFIED",
        }

        years_found = [int(str(r["end_date"])[:4]) for r in fin_rows if r.get("end_date")]
        comp_res = evaluate_history_completeness(ipo_year=item.get("ipo_year"), collected_fiscal_years=years_found, fye_month=int(item.get("fye_month") or 12))
        pub_ready = evaluate_publish_readiness(
            str(comp_row.get("entity_status") or "UNKNOWN"),
            comp_res.status,
            str(comp_row.get("validation_status") or "UNVERIFIED"),
        )

        quote = fetch_yahoo_quote(yahoo_sym) if (yahoo_sym and os.environ.get("ENABLE_YAHOO_QUOTES", "").lower() == "true") else None
        if quote:
            gate = validate_eod_price(quote.price, quote.prev_close, quote.price_date, today)
            if not gate.passed:
                quote = None

        record = build_screener_record(
            code,
            ticker,
            yahoo_sym,
            fin_rows,
            quote,
            fallback_shares=float(comp_row.get("shares_millions") or 0.0),
        )
        comp_row.update({
            "history_status": comp_res.status,
            "publish_ready": pub_ready,
            "shares_millions": record["ratios_json"].get("shares_millions") or comp_row.get("shares_millions") or 0.0,
            "last_verified_at": now_iso,
        })
        payload = build_website_company_payload(item, comp_row, fin_rows, record["ratios_json"])
        return {
            "status": "ok",
            "price_ok": quote is not None,
            "publish_ready": pub_ready,
            "company_update": comp_row,
            "record": record,
            "payload": payload,
        }

    ratios_to_upsert: List[Dict[str, Any]] = []
    companies_to_upsert: List[Dict[str, Any]] = []
    website_payloads: List[Dict[str, Any]] = []

    with ThreadPoolExecutor(max_workers=max_workers) as pool:
        futs = {pool.submit(_process_one, c, it): (c, it["ticker"]) for c, it in tasks}
        for fut in as_completed(futs):
            stats["checked"] += 1
            res = fut.result()
            if res.get("status") == "no_financials":
                stats["no_financials"] += 1
                continue
            if not res.get("price_ok"):
                stats["price_failed"] += 1
            if res.get("publish_ready"):
                stats["publish_ready"] += 1
            ratios_to_upsert.append(res["record"])
            companies_to_upsert.append(res["company_update"])
            website_payloads.append(res["payload"])
            stats["synced"] += 1

    if companies_to_upsert:
        sb.upsert_rows("companies", companies_to_upsert, on_conflict="country_code,ticker")
    if ratios_to_upsert:
        sb.upsert_rows("computed_ratios", ratios_to_upsert, on_conflict="country_code,ticker")
    if export_dir and website_payloads:
        export_website_bundle(export_dir, website_payloads)
    return stats


def run_self_test() -> None:
    import tempfile

    mock_chart = {
        "chart": {
            "result": [{
                "meta": {
                    "regularMarketPrice": 4.25,
                    "chartPreviousClose": 4.20,
                    "fiftyTwoWeekHigh": 4.80,
                    "fiftyTwoWeekLow": 3.10,
                    "currency": "EUR",
                    "regularMarketTime": 1765800000,
                },
                "indicators": {"quote": [{"close": [3.5 + i * 0.003 for i in range(210)]}]},
            }]
        }
    }
    quote = parse_yahoo_chart_payload(mock_chart, "EDP.LS")
    assert quote is not None and quote.price == 4.25
    assert quote.dma_50 is not None and quote.dma_200 is not None

    fin_rows = [
        {
            "period_label": f"FY{2020 + i}",
            "end_date": f"{2020 + i}-12-31",
            "currency": "EUR",
            "raw_facts_exact": {"revenue": 100.0},
            "facts_json": {
                "revenue": round(1000.0 * (1.10 ** i), 2),
                "operating_profit": round(200.0 * (1.10 ** i), 2),
                "net_profit": round(120.0 * (1.10 ** i), 2),
                "eps": round(0.40 * (1.10 ** i), 4),
                "equity": 800.0,
                "borrowings": 400.0,
                "cash": 150.0,
                "interest_expense": 20.0,
            },
        }
        for i in range(6)
    ]
    rec = build_screener_record("PT", "EDP", "EDP.LS", fin_rows, quote)
    assert rec is not None
    rj = rec["ratios_json"]
    assert rj["exact_cent_verified"] is True
    assert rj["shares_millions"] == 300.0
    assert rj["mcap"] == 1275.0
    assert abs(rj["sales_cagr_3y"] - 10.0) < 0.2
    assert abs(rj["sales_cagr_5y"] - 10.0) < 0.2
    assert rj["interest_coverage"] > 10.0

    payload = build_website_company_payload(
        {"ticker": "EDP", "name": "EDP", "ipo_year": 1997},
        {"country_code": "PT", "ticker": "EDP", "name": "EDP", "entity_status": "ACTIVE", "history_status": "COMPLETE_FULL", "validation_status": "VERIFIED", "publish_ready": True},
        fin_rows,
        rj,
    )
    assert len(payload["tables"]["profit_loss"]) == 6
    with tempfile.TemporaryDirectory() as tmp:
        summary = export_website_bundle(tmp, [payload])
        assert summary["publish_ready"] == 1
        assert os.path.exists(os.path.join(tmp, "screener_index.json"))
        assert os.path.exists(os.path.join(tmp, "companies", "pt", "EDP.json"))
        assert os.path.exists(os.path.join(tmp, "sitemap.xml"))
    missing = build_screener_record("PT", "EDP", "EDP.LS", fin_rows, None)["ratios_json"]
    assert all(missing[k] is None for k in ("price", "mcap", "pe", "pb", "ps", "evebitda", "divyld", "high_52w", "low_52w"))
    with tempfile.TemporaryDirectory() as tmp:
        export_website_bundle(tmp, [payload])
        payload["company"]["publish_ready"] = False
        assert export_website_bundle(tmp, [payload])["publish_ready"] == 0
        assert not os.path.exists(os.path.join(tmp, "companies", "pt", "EDP.json"))
    print("SCREENER SYNC TESTS PASSED")


def main() -> None:
    parser = argparse.ArgumentParser(description="Equity Atlas Data Structuring & Screener Sync")
    parser.add_argument("--mode", choices=["test", "sync"], default="test")
    parser.add_argument("--countries", default="PT,BE,HR,RO")
    parser.add_argument("--export-dir", default="web_data")
    args = parser.parse_args()

    if args.mode == "test":
        run_self_test()
    elif args.mode == "sync":
        codes = [c.strip().upper() for c in args.countries.split(",") if c.strip()]
        print(sync_screener_ratios(codes, export_dir=args.export_dir))


if __name__ == "__main__":
    main()
