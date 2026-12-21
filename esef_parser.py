"""ESEF iXBRL (.xhtml / .zip / .xbri) and filings.xbrl.org JSON parser.

Includes:
  - Annual duration guard (330..380 days) so Q1-Q4 / H1 / 9M facts never pollute FY totals.
  - Declared iXBRL `decimals` rounding precision tracking (e.g. -6 => 1M, -3 => 1K, 0 => 1).
  - Instant context preference (prefer exact year-end closing date over exclusive -01-01).
"""

import io
import json
import re
import urllib.request
import zipfile
from dataclasses import dataclass, field
from datetime import date
from typing import Any, Dict, List, Optional
from lxml import etree

from config import FILINGS_XBRL_API, FIXED_FX_TO_EUR, IFRS_TAG_MAP


@dataclass
class ParsedPeriod:
    period_label: str  # e.g. "FY2025", "Q3 2026"
    period_type: str   # "annual" | "quarterly"
    start_date: Optional[str]
    end_date: str
    currency: str
    facts: Dict[str, float] = field(default_factory=dict)
    conflicts: Dict[str, List[float]] = field(default_factory=dict)
    rounding_unit: float = 0.01  # Declared filing precision (e.g., 1000.0 for thousands, 1e6 for millions)


def _clean_number(raw_text: str, scale: int = 0, sign: Optional[str] = None) -> Optional[float]:
    if raw_text is None:
        return None
    cleaned = raw_text.strip().replace("\xa0", "").replace(" ", "").replace(",", "")
    if not cleaned or cleaned in {"-", "—", "–"}:
        return None
    if cleaned.startswith("(") and cleaned.endswith(")"):
        cleaned = "-" + cleaned[1:-1]
    match = re.search(r"-?\d+(?:\.\d+)?", cleaned)
    if not match:
        return None
    val = float(match.group(0)) * (10 ** scale)
    if sign == "-":
        val = -abs(val)
    return val


def _decimals_to_rounding_unit(decimals_val: Any, canonical: str) -> float:
    """Convert XBRL decimals attribute (-6, -3, 0, 2, 'INF') to allowable 1-unit rounding tolerance."""
    if canonical == "eps" or decimals_val is None:
        return 0.01
    s = str(decimals_val).strip().upper()
    if not s or s == "INF":
        return 0.01
    try:
        dec = int(s)
    except ValueError:
        return 0.01
    if dec <= 0:
        return float(10 ** (-dec))
    return max(0.01, float(10 ** (-dec)))


def _is_annual_duration(start_dt: Optional[str], end_dt: str) -> bool:
    """Return True for instant facts (start_dt is None) or full-year durations (330..380 days)."""
    if not start_dt:
        return True
    try:
        d0 = date.fromisoformat(start_dt[:10])
        d1 = date.fromisoformat(end_dt[:10])
        days = (d1 - d0).days
        return 330 <= days <= 380
    except ValueError:
        return True


def _normalize_fiscal_year(start_dt: Optional[str], end_dt: str) -> tuple[str, str]:
    """Handle OIM xBRL-JSON exclusive end dates (2024-01-01/2025-01-01 or 2025-01-01 instant) -> FY2024."""
    if end_dt.endswith("-01-01"):
        try:
            end_yr = int(end_dt[:4])
            if start_dt:
                start_yr = int(start_dt[:4])
                if end_yr == start_yr + 1:
                    return str(start_yr), f"{start_yr}-12-31"
            else:
                return str(end_yr - 1), f"{end_yr - 1}-12-31"
        except ValueError:
            pass
    return end_dt[:4], end_dt


def _is_non_consolidated_dim(dims: Dict[str, Any]) -> bool:
    """Allow core dims and ConsolidatedMember; skip segment/separate-entity breakdowns."""
    for k, v in dims.items():
        if k in {"concept", "entity", "period", "unit"}:
            continue
        if k == "ifrs-full:ConsolidatedAndSeparateFinancialStatementsAxis" and str(v) == "ifrs-full:ConsolidatedMember":
            continue
        return True
    return False


def _record_fact(
    by_period: Dict[str, ParsedPeriod],
    period_ranks: Dict[str, Dict[str, int]],
    period_is_exact_end: Dict[str, Dict[str, bool]],
    label: str,
    start_dt: Optional[str],
    norm_end_dt: str,
    raw_end_dt: str,
    target_currency: str,
    canonical: str,
    rank: int,
    val: float,
    unit_tol: float,
) -> None:
    if label not in by_period:
        by_period[label] = ParsedPeriod(
            period_label=label,
            period_type="annual",
            start_date=start_dt,
            end_date=norm_end_dt,
            currency=target_currency,
            rounding_unit=0.01,
        )
    period = by_period[label]
    if canonical != "eps" and unit_tol > period.rounding_unit:
        period.rounding_unit = unit_tol

    ranks = period_ranks.setdefault(label, {})
    exact_flags = period_is_exact_end.setdefault(label, {})
    prev_rank = ranks.get(canonical)
    is_exact_end = not raw_end_dt.endswith("-01-01")
    prev_exact = exact_flags.get(canonical, False)

    if prev_rank is None or rank < prev_rank:
        ranks[canonical] = rank
        exact_flags[canonical] = is_exact_end
        period.facts[canonical] = val
        period.conflicts.pop(canonical, None)
    elif rank == prev_rank:
        if is_exact_end and not prev_exact:
            exact_flags[canonical] = True
            period.facts[canonical] = val
            period.conflicts.pop(canonical, None)
            return
        if not is_exact_end and prev_exact:
            return
        existing = period.facts.get(canonical)
        tol = max(0.01, period.rounding_unit if canonical != "eps" else 0.01)
        if existing is not None and abs(existing - val) > tol:
            period.conflicts.setdefault(canonical, [existing]).append(val)


def fetch_filings_xbrl_index(country_code: str, page_size: int = 25) -> List[Dict[str, Any]]:
    """Fetch public ESEF filing index from filings.xbrl.org JSON:API."""
    url = f"{FILINGS_XBRL_API}?filter[country]={country_code}&page[size]={page_size}&sort=-period_end"
    req = urllib.request.Request(url, headers={"User-Agent": "EuroScreenerBot/1.0"})
    with urllib.request.urlopen(req, timeout=20) as resp:
        payload = json.loads(resp.read().decode("utf-8"))
    return payload.get("data", [])


def parse_xbrl_json(xbrl_json: Dict[str, Any], target_currency: str = "EUR") -> List[ParsedPeriod]:
    """Parse xBRL-JSON (filings.xbrl.org / NBB JSON format) into canonical ParsedPeriod records."""
    facts_dict = xbrl_json.get("facts", {})
    by_period: Dict[str, ParsedPeriod] = {}
    period_ranks: Dict[str, Dict[str, int]] = {}
    period_is_exact_end: Dict[str, Dict[str, bool]] = {}

    reverse_map: Dict[str, tuple[str, int]] = {}
    for canonical, tags in IFRS_TAG_MAP.items():
        for rank, tag in enumerate(tags):
            reverse_map[tag] = (canonical, rank)

    for _fact_id, fact in facts_dict.items():
        dims = fact.get("dimensions", {})
        concept = dims.get("concept")
        if concept not in reverse_map:
            continue
        if _is_non_consolidated_dim(dims):
            continue

        period_str = dims.get("period", "")
        if "/" in period_str:
            start_dt, end_dt = period_str.split("/", 1)
            start_dt, end_dt = start_dt[:10], end_dt[:10]
        else:
            start_dt, end_dt = None, period_str[:10]

        if not _is_annual_duration(start_dt, end_dt):
            continue

        unit_str = str(dims.get("unit", "EUR"))
        raw_val = fact.get("value")
        if raw_val is None:
            continue
        try:
            val = float(raw_val)
        except (TypeError, ValueError):
            continue

        canonical, rank = reverse_map[concept]
        unit_tol = _decimals_to_rounding_unit(fact.get("decimals"), canonical)

        src_curr = "EUR"
        for code in FIXED_FX_TO_EUR:
            if code in unit_str:
                src_curr = code
                break
        if target_currency == "EUR" and src_curr in FIXED_FX_TO_EUR:
            val = val / FIXED_FX_TO_EUR[src_curr]

        year, norm_end_dt = _normalize_fiscal_year(start_dt, end_dt)
        label = f"FY{year}"
        _record_fact(
            by_period, period_ranks, period_is_exact_end,
            label, start_dt, norm_end_dt, end_dt, target_currency,
            canonical, rank, val, unit_tol,
        )
    for period in by_period.values():
        f = period.facts
        if "net_profit" not in f and "net_profit_owners" in f and "noncontrolling_profit" in f:
            f["net_profit"] = f["net_profit_owners"] + f["noncontrolling_profit"]
        if "equity" not in f and "equity_owners" in f and "noncontrolling_equity" in f:
            f["equity"] = f["equity_owners"] + f["noncontrolling_equity"]
    return sorted(by_period.values(), key=lambda p: p.end_date)


def parse_ixbrl_bytes(xhtml_bytes: bytes, target_currency: str = "EUR") -> List[ParsedPeriod]:
    """Extract canonical IFRS facts directly from an ESEF Inline XBRL (.xhtml) document."""
    parser = etree.XMLParser(recover=True, huge_tree=True)
    root = etree.fromstring(xhtml_bytes, parser=parser)

    contexts: Dict[str, tuple] = {}
    for ctx in root.xpath(".//*[local-name()='context']"):
        cid = ctx.get("id")
        if not cid:
            continue
        has_dims = bool(ctx.xpath(".//*[local-name()='explicitMember' or local-name()='typedMember']"))
        instant = ctx.xpath(".//*[local-name()='instant']/text()")
        start = ctx.xpath(".//*[local-name()='startDate']/text()")
        end = ctx.xpath(".//*[local-name()='endDate']/text()")
        if instant:
            contexts[cid] = (None, instant[0].strip()[:10], has_dims)
        elif start and end:
            contexts[cid] = (start[0].strip()[:10], end[0].strip()[:10], has_dims)

    units: Dict[str, str] = {}
    for unit in root.xpath(".//*[local-name()='unit']"):
        uid = unit.get("id")
        measures = unit.xpath(".//*[local-name()='measure']/text()")
        if uid and measures:
            m = measures[0].strip()
            units[uid] = m.split(":")[-1]

    reverse_map: Dict[str, tuple[str, int]] = {}
    for canonical, tags in IFRS_TAG_MAP.items():
        for rank, tag in enumerate(tags):
            reverse_map[tag] = (canonical, rank)

    by_period: Dict[str, ParsedPeriod] = {}
    period_ranks: Dict[str, Dict[str, int]] = {}
    period_is_exact_end: Dict[str, Dict[str, bool]] = {}

    for elem in root.xpath(".//*[local-name()='nonFraction']"):
        name = elem.get("name", "")
        if name not in reverse_map:
            continue
        ctx_ref = elem.get("contextRef", "")
        if ctx_ref not in contexts:
            continue
        start_dt, end_dt, has_dims = contexts[ctx_ref]
        if has_dims:
            continue
        if not _is_annual_duration(start_dt, end_dt):
            continue

        scale = int(elem.get("scale", "0") or "0")
        sign = elem.get("sign")
        text_val = "".join(elem.itertext())
        val = _clean_number(text_val, scale=scale, sign=sign)
        if val is None:
            continue

        canonical, rank = reverse_map[name]
        unit_tol = _decimals_to_rounding_unit(elem.get("decimals"), canonical)
        unit_ref = elem.get("unitRef", "")
        src_curr = units.get(unit_ref, target_currency)
        if target_currency == "EUR" and src_curr in FIXED_FX_TO_EUR:
            val = val / FIXED_FX_TO_EUR[src_curr]

        year, norm_end_dt = _normalize_fiscal_year(start_dt, end_dt)
        label = f"FY{year}"
        _record_fact(
            by_period, period_ranks, period_is_exact_end,
            label, start_dt, norm_end_dt, end_dt, target_currency,
            canonical, rank, val, unit_tol,
        )

    return sorted(by_period.values(), key=lambda p: p.end_date)


def parse_esef_zip(zip_path_or_bytes: Any, target_currency: str = "EUR") -> List[ParsedPeriod]:
    """Read an ESEF .zip / .xbri package and parse its primary .xhtml report."""
    zf = zipfile.ZipFile(io.BytesIO(zip_path_or_bytes)) if isinstance(zip_path_or_bytes, (bytes, bytearray)) else zipfile.ZipFile(zip_path_or_bytes)
    with zf:
        xhtml_candidates = [n for n in zf.namelist() if n.lower().endswith((".xhtml", ".html")) and "reports/" in n.lower()]
        if not xhtml_candidates:
            xhtml_candidates = [n for n in zf.namelist() if n.lower().endswith((".xhtml", ".html"))]
        if not xhtml_candidates:
            raise ValueError("No .xhtml report found inside ESEF archive.")
        raw = zf.read(xhtml_candidates[0])
    return parse_ixbrl_bytes(raw, target_currency=target_currency)
