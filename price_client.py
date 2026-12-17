"""15-minute delayed EU quote & 52W/DMA fetcher via Yahoo Finance Chart API."""

from dataclasses import dataclass
from datetime import date, datetime, timezone
import json
import time
from typing import List, Optional
import urllib.request

from ratio_engine import compute_dma


@dataclass
class QuoteSnapshot:
    yahoo_symbol: str
    price: float
    prev_close: Optional[float]
    high_52w: float
    low_52w: float
    dma_50: Optional[float]
    dma_200: Optional[float]
    currency: str
    price_date: date


def parse_yahoo_chart_payload(payload: dict, yahoo_symbol: str) -> Optional[QuoteSnapshot]:
    """Parse Yahoo Finance v8 chart JSON into QuoteSnapshot."""
    result_list = (payload.get("chart") or {}).get("result") or []
    if not result_list:
        return None
    res = result_list[0]
    meta = res.get("meta") or {}

    closes_raw = (((res.get("indicators") or {}).get("quote") or [{}])[0].get("close")) or []
    closes: List[float] = [float(c) for c in closes_raw if c is not None]

    price = meta.get("regularMarketPrice")
    if price is None and closes:
        price = closes[-1]
    if price is None or float(price) <= 0:
        return None
    price_f = float(price)

    # Use previous trading day's close (chartPreviousClose on range=1y is 1 year ago!).
    if len(closes) >= 2:
        prev_close = closes[-2]
    else:
        prev_close = meta.get("previousClose") or meta.get("regularMarketPreviousClose")
    prev_f = float(prev_close) if prev_close is not None else None

    high_52w = float(meta.get("fiftyTwoWeekHigh") or (max(closes) if closes else price_f))
    low_52w = float(meta.get("fiftyTwoWeekLow") or (min(closes) if closes else price_f))

    ts = meta.get("regularMarketTime")
    if ts:
        px_date = datetime.fromtimestamp(int(ts), tz=timezone.utc).date()
    else:
        px_date = datetime.now(tz=timezone.utc).date()

    return QuoteSnapshot(
        yahoo_symbol=yahoo_symbol,
        price=round(price_f, 4),
        prev_close=round(prev_f, 4) if prev_f is not None else None,
        high_52w=round(high_52w, 4),
        low_52w=round(low_52w, 4),
        dma_50=round(compute_dma(closes, 50), 4) if compute_dma(closes, 50) is not None else None,
        dma_200=round(compute_dma(closes, 200), 4) if compute_dma(closes, 200) is not None else None,
        currency=str(meta.get("currency") or "EUR").upper(),
        price_date=px_date,
    )


def fetch_yahoo_quote(yahoo_symbol: str, retries: int = 3) -> Optional[QuoteSnapshot]:
    """Fetch 15-min delayed quote + 1Y daily history for 52W & DMA with 3x retry."""
    url = f"https://query1.finance.yahoo.com/v8/finance/chart/{yahoo_symbol}?range=1y&interval=1d"
    headers = {"User-Agent": "Mozilla/5.0 (EquityAtlas/1.0)"}
    for attempt in range(retries):
        try:
            req = urllib.request.Request(url, headers=headers)
            with urllib.request.urlopen(req, timeout=15) as resp:
                payload = json.loads(resp.read().decode("utf-8"))
            return parse_yahoo_chart_payload(payload, yahoo_symbol)
        except Exception:
            if attempt == retries - 1:
                return None
            time.sleep(1.5 * (attempt + 1))
    return None
