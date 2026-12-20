"""Financial ratio computation, TTM aggregation, DMA, and sanity validation."""

from typing import Dict, List, Optional


def validate_accounting_identities(facts: Dict[str, float]) -> List[str]:
    """Flag obvious extraction or sign anomalies before publishing."""
    warnings: List[str] = []
    rev = facts.get("revenue")
    net = facts.get("net_profit")
    assets = facts.get("total_assets")
    equity = facts.get("equity")

    if rev is not None and rev < 0:
        warnings.append(f"Negative revenue detected ({rev})")
    if assets is not None and assets <= 0:
        warnings.append(f"Non-positive total assets ({assets})")
    if equity is not None and assets is not None and equity > assets * 1.01:
        warnings.append(f"Equity ({equity}) exceeds Total Assets ({assets})")
    if rev is not None and net is not None and rev > 0 and abs(net) > rev * 5:
        warnings.append(f"Net profit ({net}) unusually large vs revenue ({rev})")
    return warnings


def compute_cagr(start_val: float, end_val: float, years: int) -> Optional[float]:
    if years <= 0 or start_val <= 0 or end_val <= 0:
        return None
    return ((end_val / start_val) ** (1.0 / years) - 1.0) * 100.0


def compute_dma(prices: List[float], window: int) -> Optional[float]:
    if len(prices) < window or window <= 0:
        return None
    return sum(prices[-window:]) / window


def compute_screener_ratios(
    latest_annual: Dict[str, float],
    ttm: Dict[str, float],
    price: float,
    shares_millions: float,
    high_52w: float,
    low_52w: float,
    dividend_per_share: float = 0.0,
    face_value: float = 0.0,
    sales_5y_ago: Optional[float] = None,
) -> Dict[str, object]:
    """Compute Screener.in core ratio card values (values in EUR millions except per-share)."""
    mcap = price * shares_millions
    ttm_rev = ttm.get("revenue") if ttm.get("revenue") is not None else latest_annual.get("revenue")
    ttm_ebit = ttm.get("operating_profit") if ttm.get("operating_profit") is not None else latest_annual.get("operating_profit")
    ttm_dep = ttm.get("depreciation") if ttm.get("depreciation") is not None else latest_annual.get("depreciation")
    ttm_net = ttm.get("net_profit") if ttm.get("net_profit") is not None else latest_annual.get("net_profit")
    ttm_eps = (ttm_net / shares_millions) if (ttm_net is not None and shares_millions) else latest_annual.get("eps")

    equity = latest_annual.get("equity")
    borrowings_raw = latest_annual.get("borrowings")
    if borrowings_raw is None:
        nc_b = latest_annual.get("noncurrent_borrowings")
        c_b = latest_annual.get("current_borrowings")
        if nc_b is not None and c_b is not None:
            borrowings_raw = float(nc_b) + float(c_b)
    borrowings = float(borrowings_raw) if borrowings_raw is not None else None
    cash_raw = latest_annual.get("cash")
    cash = float(cash_raw) if cash_raw is not None else None

    bv_per_share = (equity / shares_millions) if (equity is not None and shares_millions) else None
    pe = (price / ttm_eps) if (ttm_eps is not None and ttm_eps > 0) else None
    pb = (price / bv_per_share) if (bv_per_share is not None and bv_per_share > 0) else None
    ps = (mcap / ttm_rev) if (ttm_rev is not None and ttm_rev > 0) else None
    div_yield = (dividend_per_share / price * 100.0) if price > 0 else 0.0

    # Never default missing inputs to 0.0 in ratios.
    capital_employed = (equity + borrowings) if (equity is not None and borrowings is not None) else None
    roce = (ttm_ebit / capital_employed * 100.0) if (ttm_ebit is not None and capital_employed is not None and capital_employed > 0) else None
    roe = (ttm_net / equity * 100.0) if (ttm_net is not None and equity is not None and equity > 0) else None
    de = (borrowings / equity) if (borrowings is not None and equity is not None and equity > 0) else None

    ebitda = (ttm_ebit + ttm_dep) if (ttm_ebit is not None and ttm_dep is not None) else None
    ev = (mcap + borrowings - cash) if (borrowings is not None and cash is not None) else None
    ev_ebitda = (ev / ebitda) if (ev is not None and ebitda is not None and ebitda > 0) else None
    net_cash = (cash - borrowings) if (cash is not None and borrowings is not None) else None
    cagr_5y = compute_cagr(sales_5y_ago, ttm_rev, 5) if (sales_5y_ago is not None and ttm_rev is not None) else None

    return {
        "mcap": round(mcap, 1),
        "price": round(price, 2),
        "high_52w": round(high_52w, 2),
        "low_52w": round(low_52w, 2),
        "pe": round(pe, 1) if pe is not None else None,
        "bv": round(bv_per_share, 2) if bv_per_share is not None else None,
        "divyld": round(div_yield, 2),
        "roce": round(roce, 1) if roce is not None else None,
        "roe": round(roe, 1) if roe is not None else None,
        "faceval": round(face_value, 2),
        "evebitda": round(ev_ebitda, 1) if ev_ebitda is not None else None,
        "de": round(de, 2) if de is not None else None,
        "pb": round(pb, 2) if pb is not None else None,
        "ps": round(ps, 2) if ps is not None else None,
        "netcash": round(net_cash, 2) if net_cash is not None else None,
        "cagr5": round(cagr_5y, 1) if cagr_5y is not None else None,
        "opm_pct": round(ttm_ebit / ttm_rev * 100.0, 1) if (ttm_ebit is not None and ttm_rev is not None and ttm_rev > 0) else None,
        "npm_pct": round(ttm_net / ttm_rev * 100.0, 1) if (ttm_net is not None and ttm_rev is not None and ttm_rev > 0) else None,
    }
