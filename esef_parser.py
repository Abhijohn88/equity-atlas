"""ESEF iXBRL (.xhtml / .zip / .xbri) and filings.xbrl.org JSON parser."""

import io
import json
import re
import urllib.request
import zipfile
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional
from lxml import etree"""ESEF iXBRL (.xhtml / .zip / .xbri) and filings.xbrl.org JSON parser."""

import io
import json
import re
import urllib.request
import zipfile
from dataclasses import dataclass, field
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

    reverse_map: Dict[str, tuple[str, int]] = {}
    for canonical, tags in IFRS_TAG_MAP.items():
        for rank, tag in enumerate(tags):
            reverse_map[tag] = (canonical, rank)
    period_ranks: Dict[str, Dict[str, int]] = {}

    for _fact_id, fact in facts_dict.items():
        dims = fact.get("dimensions", {})
        concept = dims.get("concept")
        if concept not in reverse_map:
            continue
        if _is_non_consolidated_dim(dims):
            continue

        period_str = dims.get("period", "")
        unit_str = str(dims.get("unit", "EUR"))
        raw_val = fact.get("value")
        if raw_val is None:
            continue
        try:
            val = float(raw_val)
        except (TypeError, ValueError):
            continue

        canonical, rank = reverse_map[concept]

        # Convert fixed-peg legacy currencies to EUR if requested
        src_curr = "EUR"
        for code in FIXED_FX_TO_EUR:
            if code in unit_str:
                src_curr = code
                break
        if target_currency == "EUR" and src_curr in FIXED_FX_TO_EUR:
            val = val / FIXED_FX_TO_EUR[src_curr]

        if "/" in period_str:
            start_dt, end_dt = period_str.split("/", 1)
            start_dt, end_dt = start_dt[:10], end_dt[:10]
        else:
            start_dt, end_dt = None, period_str[:10]

        year, norm_end_dt = _normalize_fiscal_year(start_dt, end_dt)
        label = f"FY{year}"
        if label not in by_period:
            by_period[label] = ParsedPeriod(
                period_label=label,
                period_type="annual",
                start_date=start_dt,
                end_date=norm_end_dt,
                currency=target_currency,
            )
        ranks = period_ranks.setdefault(label, {})
        prev_rank = ranks.get(canonical)
        if prev_rank is None or rank < prev_rank:
            ranks[canonical] = rank
            by_period[label].facts[canonical] = val
            by_period[label].conflicts.pop(canonical, None)
        elif rank == prev_rank:
            existing = by_period[label].facts.get(canonical)
            if existing is not None and abs(existing - val) > 0.01:
                by_period[label].conflicts.setdefault(canonical, [existing]).append(val)

    return sorted(by_period.values(), key=lambda p: p.end_date)


def parse_ixbrl_bytes(xhtml_bytes: bytes, target_currency: str = "EUR") -> List[ParsedPeriod]:
    """Extract canonical IFRS facts directly from an ESEF Inline XBRL (.xhtml) document."""
    parser = etree.XMLParser(recover=True, huge_tree=True)
    root = etree.fromstring(xhtml_bytes, parser=parser)

    # Extract contexts: context_id -> (start_date, end_date, has_dimensions)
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

    # Extract units: unit_id -> currency code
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
    period_ranks: Dict[str, Dict[str, int]] = {}

    by_period: Dict[str, ParsedPeriod] = {}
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

        scale = int(elem.get("scale", "0") or "0")
        sign = elem.get("sign")
        text_val = "".join(elem.itertext())
        val = _clean_number(text_val, scale=scale, sign=sign)
        if val is None:
            continue

        canonical, rank = reverse_map[name]
        unit_ref = elem.get("unitRef", "")
        src_curr = units.get(unit_ref, target_currency)
        if target_currency == "EUR" and src_curr in FIXED_FX_TO_EUR:
            val = val / FIXED_FX_TO_EUR[src_curr]

        year, norm_end_dt = _normalize_fiscal_year(start_dt, end_dt)
        label = f"FY{year}"
        if label not in by_period:
            by_period[label] = ParsedPeriod(
                period_label=label,
                period_type="annual",
                start_date=start_dt,
                end_date=norm_end_dt,
                currency=target_currency,
            )
        ranks = period_ranks.setdefault(label, {})
        prev_rank = ranks.get(canonical)
        if prev_rank is None or rank < prev_rank:
            ranks[canonical] = rank
            by_period[label].facts[canonical] = val
            by_period[label].conflicts.pop(canonical, None)
        elif rank == prev_rank:
            existing = by_period[label].facts.get(canonical)
            if existing is not None and abs(existing - val) > 0.01:
                by_period[label].conflicts.setdefault(canonical, [existing]).append(val)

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

    reverse_map: Dict[str, tuple[str, int]] = {}
    for canonical, tags in IFRS_TAG_MAP.items():
        for rank, tag in enumerate(tags):
            reverse_map[tag] = (canonical, rank)
    period_ranks: Dict[str, Dict[str, int]] = {}

    for _fact_id, fact in facts_dict.items():
        dims = fact.get("dimensions", {})
        concept = dims.get("concept")
        if concept not in reverse_map:
            continue
        if _is_non_consolidated_dim(dims):
            continue

        period_str = dims.get("period", "")
        unit_str = str(dims.get("unit", "EUR"))
        raw_val = fact.get("value")
        if raw_val is None:
            continue
        try:
            val = float(raw_val)
        except (TypeError, ValueError):
            continue

        canonical, rank = reverse_map[concept]

        # Convert fixed-peg legacy currencies to EUR if requested
        src_curr = "EUR"
        for code in FIXED_FX_TO_EUR:
            if code in unit_str:
                src_curr = code
                break
        if target_currency == "EUR" and src_curr in FIXED_FX_TO_EUR:
            val = val / FIXED_FX_TO_EUR[src_curr]

        if "/" in period_str:
            start_dt, end_dt = period_str.split("/", 1)
            start_dt, end_dt = start_dt[:10], end_dt[:10]
        else:
            start_dt, end_dt = None, period_str[:10]

        year, norm_end_dt = _normalize_fiscal_year(start_dt, end_dt)
        label = f"FY{year}"
        if label not in by_period:
            by_period[label] = ParsedPeriod(
                period_label=label,
                period_type="annual",
                start_date=start_dt,
                end_date=norm_end_dt,
                currency=target_currency,
            )
        ranks = period_ranks.setdefault(label, {})
        prev_rank = ranks.get(canonical)
        if prev_rank is None or rank < prev_rank:
            ranks[canonical] = rank
            by_period[label].facts[canonical] = val
            by_period[label].conflicts.pop(canonical, None)
        elif rank == prev_rank:
            existing = by_period[label].facts.get(canonical)
            if existing is not None and abs(existing - val) > 0.01:
                by_period[label].conflicts.setdefault(canonical, [existing]).append(val)

    return sorted(by_period.values(), key=lambda p: p.end_date)


def parse_ixbrl_bytes(xhtml_bytes: bytes, target_currency: str = "EUR") -> List[ParsedPeriod]:
    """Extract canonical IFRS facts directly from an ESEF Inline XBRL (.xhtml) document."""
    parser = etree.XMLParser(recover=True, huge_tree=True)
    root = etree.fromstring(xhtml_bytes, parser=parser)

    # Extract contexts: context_id -> (start_date, end_date, has_dimensions)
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

    # Extract units: unit_id -> currency code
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
    period_ranks: Dict[str, Dict[str, int]] = {}

    by_period: Dict[str, ParsedPeriod] = {}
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

        scale = int(elem.get("scale", "0") or "0")
        sign = elem.get("sign")
        text_val = "".join(elem.itertext())
        val = _clean_number(text_val, scale=scale, sign=sign)
        if val is None:
            continue

        canonical, rank = reverse_map[name]
        unit_ref = elem.get("unitRef", "")
        src_curr = units.get(unit_ref, target_currency)
        if target_currency == "EUR" and src_curr in FIXED_FX_TO_EUR:
            val = val / FIXED_FX_TO_EUR[src_curr]

        year, norm_end_dt = _normalize_fiscal_year(start_dt, end_dt)
        label = f"FY{year}"
        if label not in by_period:
            by_period[label] = ParsedPeriod(
                period_label=label,
                period_type="annual",
                start_date=start_dt,
                end_date=norm_end_dt,
                currency=target_currency,
            )
        ranks = period_ranks.setdefault(label, {})
        prev_rank = ranks.get(canonical)
        if prev_rank is None or rank < prev_rank:
            ranks[canonical] = rank
            by_period[label].facts[canonical] = val
            by_period[label].conflicts.pop(canonical, None)
        elif rank == prev_rank:
            existing = by_period[label].facts.get(canonical)
            if existing is not None and abs(existing - val) > 0.01:
                by_period[label].conflicts.setdefault(canonical, [existing]).append(val)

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
