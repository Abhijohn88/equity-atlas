"""Workflow 2: Structure verified Supabase financials + 15-min delayed prices to Screener.in standards."""

import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import date
import json
import os
from typing import Any, Dict, List, Optional
import urllib.parse

from price_client import QuoteSnapshot, fetch_yahoo_quote, parse_yahoo_chart_payload
from ratio_engine import compute_cagr, compute_screener_ratios
from supabase_client import SupabaseClient
from validator import validate_eod_price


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

    ebit = float(latest_facts.get("operating_profit") or 0.0)
    int_exp = abs(float(latest_facts.get("interest_expense") or 0.0))
    ratios.update({
        "yahoo_symbol": yahoo_symbol,
        "currency": quote.currency if quote else latest.get("currency", "EUR"),
        "price_date": quote.price_date.isoformat() if quote else None,
        "dma_50": quote.dma_50 if quote else None,
        "dma_200": quote.dma_200 if quote else None,
        "shares_millions": round(shares_m, 3) if shares_m else None,
        "interest_coverage": round(ebit / int_exp, 2) if int_exp > 0 and ebit else None,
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


def sync_screener_ratios(countries: List[str], max_workers: int = 8) -> Dict[str, int]:
    """Fetch verified financials + 15-min delayed prices and upsert Screener-standard ratios to Supabase."""
    sb = SupabaseClient()
    wl = _load_watchlist()
    stats = {"checked": 0, "synced": 0, "price_failed": 0, "no_financials": 0}
    today = date.today()

    tasks = []
    for code in countries:
        for item in wl.get(code, {}).get("tickers", []):
            tasks.append((code, item["ticker"], item.get("yahoo_symbol", "")))

    def _process_one(code: str, ticker: str, yahoo_sym: str) -> Optional[Dict[str, Any]]:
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

        quote = fetch_yahoo_quote(yahoo_sym) if yahoo_sym else None
        if quote:
            gate = validate_eod_price(quote.price, quote.prev_close, quote.price_date, today)
            if not gate.passed:
                quote = None
        if not quote:
            stats["price_failed"] += 1

        record = build_screener_record(code, ticker, yahoo_sym, fin_rows, quote)
        return {"status": "ok", "record": record}

    rows_to_upsert: List[Dict[str, Any]] = []
    with ThreadPoolExecutor(max_workers=max_workers) as pool:
        futs = {pool.submit(_process_one, c, t, y): (c, t) for c, t, y in tasks}
        for fut in as_completed(futs):
            stats["checked"] += 1
            res = fut.result()
            if not res or res.get("status") == "no_financials":
                stats["no_financials"] += 1
                continue
            if res.get("record"):
                rows_to_upsert.append(res["record"])
                stats["synced"] += 1

    if rows_to_upsert:
        sb.upsert_rows("computed_ratios", rows_to_upsert, on_conflict="country_code,ticker")
    return stats


def run_self_test() -> None:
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
    print("SCREENER SYNC TESTS PASSED")


def main() -> None:
    parser = argparse.ArgumentParser(description="Equity Atlas Screener Ratio & Price Sync")
    parser.add_argument("--mode", choices=["test", "sync"], default="test")
    parser.add_argument("--countries", default="PT,BE,HR,RO")
    args = parser.parse_args()

    if args.mode == "test":
        run_self_test()
    elif args.mode == "sync":
        codes = [c.strip().upper() for c in args.countries.split(",") if c.strip()]
        print(sync_screener_ratios(codes))


if __name__ == "__main__":
    main()
