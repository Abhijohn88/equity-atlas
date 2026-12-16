"""Pre-2020 historical financial statement PDF & OCR table extractor with unit-scale detection."""

from dataclasses import dataclass
import os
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
    facts_exact: Dict[str, float]
    scale_detected: str
    extraction_method: str = "digital_pdf"


# Canonical line-item label patterns (English + PT, NL/FR, HR, RO terms)
LINE_ITEM_PATTERNS: Dict[str, List[str]] = {
    "revenue": [
        r"\brevenue\b", r"\bturnover\b", r"\bsales\b", r"\breceitas?\b", r"\bvolume de negocios\b",
        r"\bomzet\b", r"chiffre d'affaires", r"venituri din vanzari", r"cifra de afaceri",
        r"prihodi od prodaje", r"poslovni prihodi",
    ],
    "operating_profit": [
        r"\boperating profit\b", r"\bebit\b", r"profit from operations", r"resultado operacional",
        r"bedrijfsresultaat", r"resultat d'exploitation", r"rezultat din exploatare", r"poslovna dobit",
    ],
    "pbt": [
        r"\bprofit before tax\b", r"\bearnings before tax\b", r"\bpbt\b",
        r"resultado antes de impostos", r"winst voor belasting", r"resultat avant impot",
        r"profit brut", r"dobit prije oporezivanja",
    ],
    "tax_expense": [
        r"\bincome tax(?: expense)?\b", r"\btax expense\b", r"\bimposto sobre o rendimento\b",
        r"\bbelastingen\b", r"impots? sur les benefices", r"cheltuieli cu impozitul", r"porez na dobit",
    ],
    "net_profit": [
        r"\bnet profit\b", r"\bprofit for the (?:year|period)\b", r"\bnet income\b", r"profitloss",
        r"resultado liquido", r"nettowinst", r"resultat net", r"profit net", r"neto dobit",
    ],
    "total_assets": [
        r"\btotal assets\b", r"\btotal do ativo\b", r"\btotaal activa\b", r"\btotal actif\b",
        r"\btotal active\b", r"\bukupna aktiva\b",
    ],
    "equity": [
        r"\btotal equity\b", r"\bshareholders'? equity\b", r"\bequity attributable\b",
        r"\btotal do capital proprio\b", r"\beigen vermogen\b", r"\bcapitaux propres\b",
        r"\bcapitaluri proprii\b", r"\bkapital i rezerve\b",
    ],
    "total_liabilities": [
        r"\btotal liabilities\b", r"\btotal do passivo\b", r"\btotaal passiva\b",
        r"\btotal passif\b", r"\btotal datorii\b", r"\bukupne obveze\b",
    ],
    "borrowings": [
        r"\bborrowings\b", r"\btotal debt\b", r"\bloans and borrowings\b", r"\bemprestimos\b",
        r"\bemprunts\b", r"\bimprumuturi\b", r"\bkrediti i zajmovi\b",
    ],
    "cash": [
        r"\bcash and cash equivalents\b", r"\bcash & cash equivalents\b",
        r"\bcaixa e equivalentes\b", r"\bgeldmiddelen\b", r"\btresorerie\b",
        r"\bnumerar si echivalente\b", r"\bnovac i novcani ekvivalenti\b",
    ],
    "cfo": [
        r"\bcash flows? from operating activities\b", r"\bnet cash from operating\b",
        r"atividades operacionais", r"operationele activiteiten", r"activites operationnelles",
        r"activitati de exploatare", r"poslovnih aktivnosti",
    ],
    "capex": [
        r"\bpurchase of property, plant\b", r"\bcapital expenditure\b", r"\bcapex\b",
    ],
}

FINANCIAL_PAGE_KEYWORDS = (
    "balance sheet", "statement of financial position", "income statement",
    "profit or loss", "statement of cash flows", "total assets", "total equity", "revenue",
    "balanco", "balanço", "demonstracao dos resultados", "ativo total", "capital proprio",
    "balans", "winst-en-verliesrekening", "totaal activa", "eigen vermogen",
    "bilan", "compte de resultat", "total actif", "capitaux propres",
    "bilanca", "racun dobiti i gubitka", "ukupna aktiva",
    "bilant", "contul de profit si pierdere", "total active", "capitaluri proprii",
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
    """Return (multiplier_to_units, label, currency)."""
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

    if re.search(r"(in\s+millions|eur\s*m|€\s*m|\bmio\b|\bmln\b|milhoes|milioane)", low):
        return 1_000_000.0, "millions", currency
    if re.search(r"(in\s+thousands|'000|000s|teu?r|k\s*eur|mii\s+ron|hilj|milhares|duizenden)", low):
        return 1_000.0, "thousands", currency
    return 1.0, "units", currency


def _match_canonical_key(label: str) -> Optional[str]:
    low = re.sub(r"\s+", " ", (label or "").lower()).strip()
    for key, patterns in LINE_ITEM_PATTERNS.items():
        for pat in patterns:
            if re.search(pat, low):
                return key
    return None


def _ocr_available() -> bool:
    try:
        import pypdfium2  # noqa: F401
        import pytesseract  # noqa: F401
        from PIL import Image  # noqa: F401
        return True
    except ImportError:
        return False


def _select_tesseract_langs() -> str:
    try:
        import pytesseract
        avail = set(pytesseract.get_languages(config=""))
        wanted = [l for l in ("eng", "por", "nld", "fra", "hrv", "ron") if l in avail]
        return "+".join(wanted) if wanted else "eng"
    except Exception:
        return "eng"


def _ocr_extract_page_words(pdf_path: str, page_index: int, dpi: int = 300) -> Tuple[str, List[dict]]:
    """Render a scanned PDF page at 300 DPI and run Tesseract OCR with bounding boxes."""
    import pypdfium2 as pdfium
    import pytesseract
    from PIL import ImageFilter, ImageOps

    doc = pdfium.PdfDocument(pdf_path)
    try:
        page = doc[page_index]
        scale = dpi / 72.0
        bitmap = page.render(scale=scale)
        img = bitmap.to_pil().convert("L")
        img = ImageOps.autocontrast(img)
        img = img.filter(ImageFilter.SHARPEN)
    finally:
        doc.close()

    lang = _select_tesseract_langs()
    data = pytesseract.image_to_data(img, lang=lang, config="--psm 6", output_type=pytesseract.Output.DICT)
    words: List[dict] = []
    full_tokens: List[str] = []
    n = len(data.get("text", []))
    for i in range(n):
        txt = (data["text"][i] or "").strip()
        if not txt:
            continue
        conf = float(data["conf"][i]) if str(data["conf"][i]).lstrip("-").isdigit() else -1.0
        if conf < 20:
            continue
        words.append({
            "text": txt,
            "left": int(data["left"][i]),
            "top": int(data["top"][i]),
            "width": int(data["width"][i]),
            "height": int(data["height"][i]),
        })
        full_tokens.append(txt)
    return " ".join(full_tokens), words


def _reconstruct_rows_from_ocr(words: List[dict], y_tolerance: int = 14) -> List[List[dict]]:
    """Group OCR word boxes into horizontal table rows sorted left-to-right."""
    if not words:
        return []
    sorted_words = sorted(words, key=lambda w: (w["top"], w["left"]))
    rows: List[List[dict]] = []
    current_row: List[dict] = [sorted_words[0]]
    anchor_y = sorted_words[0]["top"]
    for w in sorted_words[1:]:
        if abs(w["top"] - anchor_y) <= y_tolerance:
            current_row.append(w)
        else:
            rows.append(sorted(current_row, key=lambda x: x["left"]))
            current_row = [w]
            anchor_y = w["top"]
    if current_row:
        rows.append(sorted(current_row, key=lambda x: x["left"]))
    return rows


def _extract_from_ocr_words(words: List[dict]) -> Dict[int, Dict[str, float]]:
    """Parse year columns and canonical line items from OCR-reconstructed rows."""
    rows = _reconstruct_rows_from_ocr(words)
    year_cols: List[Tuple[int, int]] = []  # (x_center, fiscal_year)
    header_idx = -1
    for idx, row in enumerate(rows[:10]):
        found: List[Tuple[int, int]] = []
        for w in row:
            m = re.search(r"(?:^|[^0-9])(20\d{2})(?:[^0-9]|$)", w["text"])
            if m:
                found.append((w["left"] + w["width"] // 2, int(m.group(1))))
        if found:
            year_cols = sorted(found, key=lambda t: t[0])
            header_idx = idx
            break
    if not year_cols:
        return {}

    first_col_x = year_cols[0][0]
    extracted: Dict[int, Dict[str, float]] = {}
    for row in rows[header_idx + 1:]:
        label_tokens = [w["text"] for w in row if (w["left"] + w["width"] // 2) < first_col_x - 30]
        if not label_tokens:
            continue
        canon = _match_canonical_key(" ".join(label_tokens))
        if not canon:
            continue
        num_tokens = [w for w in row if (w["left"] + w["width"] // 2) >= first_col_x - 30]
        for w in num_tokens:
            val = parse_number(w["text"])
            if val is None:
                continue
            wx = w["left"] + w["width"] // 2
            _, nearest_fy = min(year_cols, key=lambda yc: abs(yc[0] - wx))
            extracted.setdefault(nearest_fy, {}).setdefault(canon, val)
    return extracted

def _extract_from_page_lines(page_text: str) -> Dict[int, Dict[str, float]]:
    """Fallback line-by-line parser for borderless digital PDF financial tables."""
    lines = [ln.strip() for ln in (page_text or "").splitlines() if ln.strip()]
    year_seq: List[int] = []
    start_idx = 0
    for idx, ln in enumerate(lines[:25]):
        yrs = [int(y) for y in re.findall(r"\b(20\d{2})\b", ln)]
        if len(yrs) >= 2:
            year_seq = yrs
            start_idx = idx + 1
            break
    if not year_seq:
        return {}

    extracted: Dict[int, Dict[str, float]] = {}
    for ln in lines[start_idx:]:
        m = re.match(r"^([A-Za-zÀ-ÿ\s\-\/,()'.&]+?)\s+([\d.,()\-\s]+)$", ln)
        if not m:
            continue
        label, nums_part = m.group(1), m.group(2)
        canon = _match_canonical_key(label)
        if not canon:
            continue
        tokens = re.findall(r"\(?-?\d[\d.,]*\)?", nums_part)
        if len(tokens) < len(year_seq):
            continue
        for fy, tok in zip(year_seq, tokens[-len(year_seq):]):
            num = parse_number(tok)
            if num is not None:
                extracted.setdefault(fy, {}).setdefault(canon, num)
    return extracted
    
def extract_financials_from_pdf(
    pdf_path: str,
    default_currency: str = "EUR",
    target_currency: str = "EUR",
    enable_ocr: bool = True,
) -> List[PdfExtractedPeriod]:
    """Extract multi-year IFRS/OAM tables from digital or scanned PDFs, returning exact & millions."""
    by_year_exact: Dict[int, Dict[str, float]] = {}
    scale_label = "unknown"
    text_pages = 0
    used_ocr = False

    with pdfplumber.open(pdf_path) as pdf:
        total_pages = len(pdf.pages)
        for p_idx, page in enumerate(pdf.pages):
            txt = page.extract_text() or ""
            if len(txt.strip()) >= 40:
                text_pages += 1
                low = txt.lower()
                if not any(kw in low for kw in FINANCIAL_PAGE_KEYWORDS):
                    continue

                unit_mult, scale_label, detected_ccy = detect_scale_and_currency(txt, default_currency=default_currency)
                fx_div = 1.0
                if detected_ccy != target_currency and target_currency == "EUR" and detected_ccy in FIXED_FX_TO_EUR:
                    fx_div = FIXED_FX_TO_EUR[detected_ccy]

                tables = (page.extract_tables() or []) + (page.extract_tables({"vertical_strategy": "text", "horizontal_strategy": "text"}) or [])
                for tbl in tables:
                    if not tbl or len(tbl) < 2:
                        continue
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
                            val_exact = round((num * unit_mult) / fx_div, 2)
                            by_year_exact.setdefault(fy, {}).setdefault(canon, val_exact)
                for fy, line_map in _extract_from_page_lines(txt).items():
                    for canon, num in line_map.items():
                        val_exact = round((num * unit_mult) / fx_div, 2)
                        by_year_exact.setdefault(fy, {}).setdefault(canon, val_exact)
        # Stage 2: OCR fallback for scanned/image-only PDFs (or pages with no text layer)
        if text_pages == 0 and enable_ocr:
            if not _ocr_available():
                raise ValueError("SCANNED_PDF_NO_TEXT: PDF has no text layer and OCR libraries are unavailable")
            used_ocr = True
            for p_idx in range(total_pages):
                ocr_txt, words = _ocr_extract_page_words(pdf_path, p_idx)
                low = ocr_txt.lower()
                if not any(kw in low for kw in FINANCIAL_PAGE_KEYWORDS):
                    continue
                unit_mult, scale_label, detected_ccy = detect_scale_and_currency(ocr_txt, default_currency=default_currency)
                fx_div = 1.0
                if detected_ccy != target_currency and target_currency == "EUR" and detected_ccy in FIXED_FX_TO_EUR:
                    fx_div = FIXED_FX_TO_EUR[detected_ccy]
                ocr_years = _extract_from_ocr_words(words)
                for fy, raw_map in ocr_years.items():
                    for canon, num in raw_map.items():
                        val_exact = round((num * unit_mult) / fx_div, 2)
                        by_year_exact.setdefault(fy, {}).setdefault(canon, val_exact)

    if text_pages == 0 and not used_ocr:
        raise ValueError("SCANNED_PDF_NO_TEXT: PDF contains no selectable text layer")

    results: List[PdfExtractedPeriod] = []
    for fy, exact_map in sorted(by_year_exact.items()):
        if not exact_map:
            continue
        millions_map = {
            k: (round(v, 2) if k == "eps" else round(v / 1_000_000.0, 2))
            for k, v in exact_map.items()
        }
        results.append(
            PdfExtractedPeriod(
                fiscal_year=fy,
                period_label=f"FY{fy}",
                end_date=f"{fy}-12-31",
                currency=target_currency,
                facts_millions=millions_map,
                facts_exact=exact_map,
                scale_detected=scale_label,
                extraction_method="ocr" if used_ocr else "digital_pdf",
            )
        )
    return results
