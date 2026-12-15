"""Free GLEIF LEI API client for verifying company existence, legal status, and incorporation date."""

from dataclasses import dataclass
import json
import time
from typing import Optional
import urllib.error
import urllib.request


@dataclass
class GleifEntityRecord:
    lei: str
    legal_name: str
    entity_status: str          # ACTIVE | INACTIVE
    incorporation_date: Optional[str]  # YYYY-MM-DD
    country: Optional[str]


def fetch_gleif_entity(lei: str, timeout: int = 15, retries: int = 2) -> Optional[GleifEntityRecord]:
    """Query api.gleif.org/api/v1/lei-records/{lei} (free, no API key required)."""
    clean_lei = (lei or "").strip().upper()
    if len(clean_lei) != 20:
        return None

    url = f"https://api.gleif.org/api/v1/lei-records/{clean_lei}"
    for attempt in range(retries):
        req = urllib.request.Request(url, headers={"User-Agent": "EquityAtlasBot/1.0", "Accept": "application/vnd.api+json"})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                payload = json.loads(resp.read().decode("utf-8"))
            attrs = payload.get("data", {}).get("attributes", {})
            ent = attrs.get("entity", {})
            creation = ent.get("creationDate") or attrs.get("registration", {}).get("initialRegistrationDate")
            return GleifEntityRecord(
                lei=clean_lei,
                legal_name=str(ent.get("legalName", {}).get("name") or ""),
                entity_status=str(ent.get("status") or "UNKNOWN").upper(),
                incorporation_date=str(creation)[:10] if creation else None,
                country=str(ent.get("legalAddress", {}).get("country") or ""),
            )
        except (urllib.error.URLError, TimeoutError, OSError):
            if attempt < retries - 1:
                time.sleep(1.5)
    return None
