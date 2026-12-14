"""Zero-dependency Supabase PostgREST client using standard library urllib."""

import json
import os
import urllib.parse
import urllib.request
from typing import Any, Dict, List, Optional, Set


class SupabaseClient:
    def __init__(self, url: Optional[str] = None, service_key: Optional[str] = None):
        self.url = (url or os.environ.get("SUPABASE_URL", "")).rstrip("/")
        self.key = service_key or os.environ.get("SUPABASE_SERVICE_ROLE_KEY", "")
        if not self.url or not self.key:
            raise ValueError("Missing SUPABASE_URL or SUPABASE_SERVICE_ROLE_KEY environment variables.")

    def _request(
        self,
        method: str,
        table: str,
        params: Optional[Dict[str, str]] = None,
        payload: Any = None,
        prefer: Optional[str] = None,
    ) -> Any:
        qs = f"?{urllib.parse.urlencode(params)}" if params else ""
        endpoint = f"{self.url}/rest/v1/{table}{qs}"
        headers = {
            "apikey": self.key,
            "Authorization": f"Bearer {self.key}",
            "Content-Type": "application/json",
        }
        if prefer:
            headers["Prefer"] = prefer
        data = json.dumps(payload).encode("utf-8") if payload is not None else None
        req = urllib.request.Request(endpoint, data=data, headers=headers, method=method)
        with urllib.request.urlopen(req, timeout=30) as resp:
            body = resp.read().decode("utf-8")
            return json.loads(body) if body else None

    def get_ingested_filing_ids(self, country_code: str) -> Set[str]:
        rows = self._request(
            "GET",
            "filings_log",
            params={"select": "filing_id", "country_code": f"eq.{country_code}", "status": "eq.ingested"},
        )
        return {str(r["filing_id"]) for r in (rows or [])}

    def upsert_rows(self, table: str, rows: List[Dict[str, Any]], on_conflict: str) -> None:
        if not rows:
            return
        self._request(
            "POST",
            table,
            params={"on_conflict": on_conflict},
            payload=rows,
            prefer="resolution=merge-duplicates,return=minimal",
        )
