"""Incremental live ESEF downloader for filings.xbrl.org (PT, BE, BG, RO, HR) with retries."""

import json
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from typing import Any, Dict, List, Optional

from config import FILINGS_XBRL_API
from esef_parser import ParsedPeriod, parse_esef_zip, parse_xbrl_json


@dataclass
class FilingCandidate:
    filing_id: str
    country_code: str
    lei: str
    company_name: str
    period_end: str
    json_url: Optional[str]
    package_url: Optional[str]
    report_url: Optional[str]


def _http_get_bytes(url: str, timeout: int = 45, retries: int = 3) -> bytes:
    last_err: Optional[Exception] = None
    for attempt in range(retries):
        req = urllib.request.Request(
            url,
            headers={"User-Agent": "EquityAtlasBot/1.0 (+https://equityatlas.local)"},
        )
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return resp.read()
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            last_err = exc
            if attempt < retries - 1:
                time.sleep(2 ** attempt)
    raise RuntimeError(f"HTTP GET failed after {retries} attempts for {url}: {last_err}") from last_err


def parse_filings_index_payload(payload: Dict[str, Any], country_code: str) -> List[FilingCandidate]:
    """Parse JSON:API payload from filings.xbrl.org including entity names."""
    entities: Dict[str, Dict[str, Any]] = {}
    for inc in payload.get("included", []):
        if inc.get("type") == "entity":
            entities[inc.get("id", "")] = inc.get("attributes", {})

    candidates: List[FilingCandidate] = []
    for item in payload.get("data", []):
        fid = str(item.get("id", ""))
        attrs = item.get("attributes", {})
        rel_entity = item.get("relationships", {}).get("entity", {}).get("data", {})
        ent_id = str(rel_entity.get("id", ""))
        ent_attrs = entities.get(ent_id, {})

        lei = str(ent_attrs.get("identifier") or ent_id or attrs.get("fxo_id") or fid)
        name = str(ent_attrs.get("name") or f"Issuer {lei[:10]}")
        period_end = str(attrs.get("period_end") or "")[:10]

        def _abs(path: Optional[str]) -> Optional[str]:
            if not path:
                return None
            if path.startswith("http"):
                return path
            return f"https://filings.xbrl.org{path}"

        candidates.append(
            FilingCandidate(
                filing_id=fid,
                country_code=country_code.upper(),
                lei=lei,
                company_name=name,
                period_end=period_end,
                json_url=_abs(attrs.get("json_url")),
                package_url=_abs(attrs.get("package_url")),
                report_url=_abs(attrs.get("report_url")),
            )
        )
    return candidates


def fetch_filings_index(country_code: str, page_size: int = 50) -> List[FilingCandidate]:
    """Query filings.xbrl.org with included entity metadata."""
    url = (
        f"{FILINGS_XBRL_API}"
        f"?filter[country]={country_code.upper()}"
        f"&include=entity"
        f"&page[size]={page_size}"
        f"&sort=-period_end"
    )
    raw = _http_get_bytes(url, timeout=45, retries=3)
    payload = json.loads(raw.decode("utf-8"))
    return parse_filings_index_payload(payload, country_code)

def fetch_filings_by_lei(lei: str, country_code: str, page_size: int = 20) -> List[FilingCandidate]:
    """Query ALL available ESEF filings for a single LEI on filings.xbrl.org (oldest through newest)."""
    url = (
        f"{FILINGS_XBRL_API}"
        f"?filter[entity.identifier]={lei.upper()}"
        f"&include=entity"
        f"&page[size]={page_size}"
        f"&sort=-period_end"
    )
    raw = _http_get_bytes(url, timeout=45, retries=3)
    payload = json.loads(raw.decode("utf-8"))
    return parse_filings_index_payload(payload, country_code)

def download_and_parse_candidate(candidate: FilingCandidate, target_currency: str = "EUR") -> List[ParsedPeriod]:
    """Prefer lightweight xBRL-JSON; fall back to ESEF .zip package if needed."""
    if candidate.json_url:
        raw_json = _http_get_bytes(candidate.json_url, timeout=45, retries=3)
        xbrl_json = json.loads(raw_json.decode("utf-8"))
        periods = parse_xbrl_json(xbrl_json, target_currency=target_currency)
        if periods:
            return periods

    if candidate.package_url:
        raw_zip = _http_get_bytes(candidate.package_url, timeout=60, retries=3)
        return parse_esef_zip(raw_zip, target_currency=target_currency)

    raise ValueError(f"Filing {candidate.filing_id} has neither json_url nor package_url.")
