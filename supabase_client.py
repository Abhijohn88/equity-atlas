"""Zero-dependency Supabase PostgREST client using standard library urllib."""

import json
import os
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Dict, List, Optional, Set


class SupabaseClient:
    def __init__(self, url: Optional[str] = None, service_key: Optional[str] = None):
        self.url = (url or os.environ.get("SUPABASE_URL", "")).strip().rstrip("/")
        self.key = (service_key or os.environ.get("SUPABASE_SERVICE_ROLE_KEY", "")).strip()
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
            "Accept": "application/json",
            "User-Agent": "EquityAtlas/1.0",
        }
        if prefer:
            headers["Prefer"] = prefer
        data = json.dumps(payload).encode("utf-8") if payload is not None else None
        req = urllib.request.Request(endpoint, data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                body = resp.read().decode("utf-8")
                return json.loads(body) if body else None
        except urllib.error.HTTPError as exc:
            err_body = exc.read().decode("utf-8", errors="replace")
            raise RuntimeError(f"Supabase {method} {table} -> HTTP {exc.code}: {err_body}") from exc

    def get_ingested_filing_ids(self, country_code: str) -> Set[str]:
        rows = self._request(
            "GET",
            "filings_log",
            params={"select": "filing_id", "country_code": f"eq.{country_code}", "status": "eq.ingested"},
        )
        return {str(r["filing_id"]) for r in (rows or [])}

    def upsert_rows(self, table: str, rows: List[Dict[str, Any]], on_conflict: Optional[str] = None) -> None:
        if not rows:
            return
        params = {"on_conflict": on_conflict} if on_conflict else None
        prefer = "resolution=merge-duplicates,return=minimal" if on_conflict else "return=minimal"
        self._request(
            "POST",
            table,
            params=params,
            payload=rows,
            prefer=prefer,
        )
