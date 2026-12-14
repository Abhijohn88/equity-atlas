"""Pre-2020 historical financial statement PDF table extractor with unit-scale detection."""

from dataclasses import dataclass
import re
from typing import Dict, List, Optional, Tuple

import pdfplumber

from config import FIXED_FX_TO_EUR


@dataclass
class PdfExtractedPeriod:
    fiscal_year: int
    period_label: str
    end_date: str
    currency: str
    facts_millions: Dict[str, float]
    scale_detected: str


# Canonical line-item label patterns (English + common EU OAM terms)
LINE_ITEM_PATTERNS: Dict[str, List[str]] = {
    "revenue": [r"\brevenue\b", r"\bturnover\b", r"\bsales\b", r"chiffre d'affaires", r"venituri din vanzari", r"prihodi od prodaje", r"приходи от продажби"],
    "operating_profit": [r"\boperating profit\b", r"\bebit\b", r"profit from operations", r"resultat d'exploitation"],
    "pbt": [r"\bprofit before tax\b", r"\bearnings before tax\b", r"\bpbt\b"],
    "net_profit": [r"\bnet profit\b", r"\bprofit for the (?:year|period)\b", r"\bnet income\b", r"profitloss"],
    "total_assets": [r"\btotal assets\b", r"\btotal active\b", r"\bukupna aktiva\b", r"\bобщо активи\b"],
    "equity": [r"\btotal equity\b", r"\bshareholders'? equity\b", r"\bequity attributable\b", r"\bkapital i rezerve\b"],
    "total_liabilities": [r"\btotal liabilities\b", r"\bukupne obveze\b", r"\btotal datorii\b"],
    "borrowings": [r"\bborrowings\b", r"\btotal debt\b", r"\bloans and borrowings\b"],
    "cash": [r"\bcash and cash equivalents\b", r"\bcash & cash equivalents\b"],
    "cfo": [r"\bcash flows? from operating activities\b", r"\bnet cash from operating\b"],
    "capex": [r"\bpurchase of property, plant\b", r"\bcapital expenditure\b", r"\bcapex\b"],
}

FINANCIAL_PAGE_KEYWORDS = (
    "balance sheet",
    "statement of financial position",
    "income statement",
    "profit or loss",
    "statement of cash flows",
    "total assets",
    "total equity",
    "revenue",
)


def parse_number(raw: str) -> Optional[float]:
    """Parse Anglo (1,234.56), European (1.234,56), or parenthesized negative numbers."""
    if not raw:
        return None
    s = raw.strip().replace("\xa0", "").replace(" ", "")
    if not s or s in {"-", "—", "–", "n/a", "N/A"}:
        return None
    neg = False
    if s.startswith("(") and s.endswith(")"):
        neg = True
        s = s[1:-1]
    elif s.startswith("-"):
        neg = True
        s = s[1:]

    s = re.sub(r"[^0-9.,]", "", s)
    if not s:
        return None

    # Disambiguate thousand vs decimal separators
    if "," in s and "." in s:
        if s.rfind(",") > s.rfind("."):
            s = s.replace(".", "").replace(",", ".")
        else:
            s = s.replace(",", "")
    elif "," in s:
        parts = s.split(",")
        if len(parts[-1]) == 2:
            s = "".join(parts[:-1]) + "." + parts[-1]
        else:
            s = "".join(parts)
    elif "." in s:
        parts = s.split(".")
        if len(parts) > 2 or (len(parts) == 2 and len(parts[-1]) == 3 and len(parts[0]) <= 3):
            s = "".join(parts)

    try:
        val = float(s)
        return -val if neg else val
    except ValueError:
        return None


def detect_scale_and_currency(page_text: str, default_currency: str = "EUR") -> Tuple[float, str, str]:
    """Return (multiplier_to_millions, label, currency)."""
    low = (page_text or "").lower()
    currency = default_currency.upper()
    if "ron" in low or "lei" in low:
        currency = "RON"
    elif "bgn" in low or "лв" in low:
        currency = "BGN"
    elif "hrk" in low or "kuna" in low:
        currency = "HRK"
    elif "eur" in low or "€" in low:
        currency = "EUR"

    if re.search(r"(in\s+millions|eur\s*m|€\s*m|\bmio\b|mln)", low):
        return 1.0, "millions", currency
    if re.search(r"(in\s+thousands|'000|000s|teu?r|k\s*eur|mii\s+ron|hilj|хил)", low):
        return 0.001, "thousands", currency
    return 1e-6, "units", currency


def _match_canonical_key(label: str) -> Optional[str]:
    low = re.sub(r"\s+", " ", (label or "").lower()).strip()
    for key, patterns in LINE_ITEM_PATTERNS.items():
        for pat in patterns:
            if re.search(pat, low):
                return key
    return None


def extract_financials_from_pdf(
    pdf_path: str,
    default_currency: str = "EUR",
    target_currency: str = "EUR",
) -> List[PdfExtractedPeriod]:
    """Extract multi-year IFRS/OAM tables from a digital PDF, normalized to target_currency millions."""
    by_year: Dict[int, Dict[str, float]] = {}
    scale_label = "unknown"
    text_pages = 0

    with pdfplumber.open(pdf_path) as pdf:
        for page in pdf.pages:
            txt = page.extract_text() or ""
            if txt.strip():
                text_pages += 1
            low = txt.lower()
            if not any(kw in low for kw in FINANCIAL_PAGE_KEYWORDS):
                continue

            mult, scale_label, detected_ccy = detect_scale_and_currency(txt, default_currency=default_currency)
            fx_div = 1.0
            if detected_ccy != target_currency and target_currency == "EUR" and detected_ccy in FIXED_FX_TO_EUR:
                fx_div = FIXED_FX_TO_EUR[detected_ccy]

            tables = page.extract_tables() or page.extract_tables({"vertical_strategy": "text", "horizontal_strategy": "text"}) or []
            for tbl in tables:
                if not tbl or len(tbl) < 2:
                    continue
                # Find header row containing 4-digit fiscal years (e.g., 2018, 2019)
                year_cols: Dict[int, int] = {}
                header_idx = 0
                for r_idx, row in enumerate(tbl[:4]):
                    found = {}
                    for c_idx, cell in enumerate(row):
                        m = re.search(r"\b(20\d{2})\b", str(cell or ""))
                        if m:
                            found[c_idx] = int(m.group(1))
                    if found:
                        year_cols = found
                        header_idx = r_idx
                        break
                if not year_cols:
                    continue

                for row in tbl[header_idx + 1:]:
                    if not row:
                        continue
                    label = str(row[0] or "")
                    canon = _match_canonical_key(label)
                    if not canon:
                        continue
                    for c_idx, fy in year_cols.items():
                        if c_idx >= len(row):
                            continue
                        num = parse_number(str(row[c_idx] or ""))
                        if num is None:
                            continue
                        val_m = round((num * mult) / fx_div, 2)
                        by_year.setdefault(fy, {})
                        by_year[fy].setdefault(canon, val_m)

    if text_pages == 0:
        raise ValueError("SCANNED_PDF_NO_TEXT: PDF contains no selectable text layer")

    return [
        PdfExtractedPeriod(
            fiscal_year=fy,
            period_label=f"FY{fy}",
            end_date=f"{fy}-12-31",
            currency=target_currency,
            facts_millions=facts,
            scale_detected=scale_label,
        )
        for fy, facts in sorted(by_year.items())
        if facts
    ]
