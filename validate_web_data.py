"""Pre-deploy gatekeeper that audits exported web_data/ JSON before anything goes live."""

import argparse
import json
import math
import os
import sys
import xml.etree.ElementTree as ET
from typing import Any, Dict, List


def _has_bad_number(obj: Any) -> bool:
    if isinstance(obj, float):
        return math.isnan(obj) or math.isinf(obj)
    if isinstance(obj, dict):
        return any(_has_bad_number(v) for v in obj.values())
    if isinstance(obj, list):
        return any(_has_bad_number(v) for v in obj)
    return False


def validate_web_bundle(export_dir: str) -> Dict[str, Any]:
    errors: List[str] = []
    warnings: List[str] = []

    index_path = os.path.join(export_dir, "screener_index.json")
    sitemap_path = os.path.join(export_dir, "sitemap.xml")

    if not os.path.exists(index_path):
        return {"passed": False, "published_count": 0, "errors": [f"Missing {index_path}"], "warnings": []}

    with open(index_path, "r", encoding="utf-8") as f:
        index_doc = json.load(f)

    if _has_bad_number(index_doc):
        errors.append("NaN or Infinity detected in screener_index.json")

    companies = index_doc.get("companies") or []
    if not companies:
        errors.append("Empty website blocked: published_count is 0 (at least 1 publish_ready company required).")
    seen_keys = set()

    for entry in companies:
        cc = str(entry.get("country_code") or "").upper()
        tkr = str(entry.get("ticker") or "").upper()
        key = f"{cc}:{tkr}"
        if not cc or not tkr:
            errors.append(f"Invalid index entry missing country_code/ticker: {entry}")
            continue
        if key in seen_keys:
            errors.append(f"Duplicate ticker in screener_index.json: {key}")
        seen_keys.add(key)

        comp_file = os.path.join(export_dir, "companies", cc.lower(), f"{tkr}.json")
        if not os.path.exists(comp_file):
            errors.append(f"Missing company JSON for {key}: {comp_file}")
            continue

        with open(comp_file, "r", encoding="utf-8") as f:
            payload = json.load(f)

        if _has_bad_number(payload):
            errors.append(f"NaN or Infinity detected in {key} payload")

        comp = payload.get("company") or {}
        if not comp.get("publish_ready"):
            errors.append(f"{key} is in screener_index.json but publish_ready is False")
        if str(comp.get("entity_status") or "").upper() != "ACTIVE":
            errors.append(f"{key} entity_status is {comp.get('entity_status')}, expected ACTIVE")
        if comp.get("history_status") not in {"COMPLETE_FULL", "COMPLETE_YOUNG", "VERIFIED_AVAILABLE_2020_PLUS"}:
            errors.append(f"{key} history_status is {comp.get('history_status')}")

        tables = payload.get("tables") or {}
        if not (tables.get("profit_loss") and tables.get("balance_sheet")):
            errors.append(f"{key} missing profit_loss or balance_sheet rows")

        ratios = payload.get("ratios") or {}
        if not ratios.get("price") or float(ratios.get("price") or 0) <= 0:
            warnings.append(f"{key} missing live/delayed price")

    if os.path.exists(sitemap_path):
        try:
            tree = ET.parse(sitemap_path)
            root = tree.getroot()
            urls = [el.text for el in root.iter() if el.tag.endswith("loc") and el.text]
            expected_count = 1 + len(companies)
            if len(urls) != expected_count:
                errors.append(f"sitemap.xml URL count {len(urls)} != expected {expected_count}")
        except ET.ParseError as exc:
            errors.append(f"Invalid sitemap.xml: {exc}")
    else:
        errors.append(f"Missing {sitemap_path}")

    return {
        "passed": len(errors) == 0,
        "published_count": len(companies),
        "total_structured_count": index_doc.get("total_structured_count", 0),
        "errors": errors,
        "warnings": warnings,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Validate Equity Atlas website-ready JSON bundle")
    parser.add_argument("--export-dir", default="web_data")
    args = parser.parse_args()

    result = validate_web_bundle(args.export_dir)
    print(json.dumps(result, indent=2))
    if not result["passed"]:
        sys.exit(1)


if __name__ == "__main__":
    main()
