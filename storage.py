"""SQLite persistence, Screener JSON export, and SEO sitemap generator."""

import json
import os
import sqlite3
from datetime import datetime, timezone
from typing import Any, Dict, List

from esef_parser import ParsedPeriod


SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS companies (
    ticker TEXT NOT NULL,
    country_code TEXT NOT NULL,
    isin TEXT,
    name TEXT NOT NULL,
    sector TEXT,
    currency TEXT NOT NULL,
    shares_millions REAL NOT NULL,
    PRIMARY KEY (country_code, ticker)
);

CREATE TABLE IF NOT EXISTS financials (
    country_code TEXT NOT NULL,
    ticker TEXT NOT NULL,
    period_label TEXT NOT NULL,
    period_type TEXT NOT NULL,
    end_date TEXT NOT NULL,
    currency TEXT NOT NULL,
    facts_json TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (country_code, ticker, period_label)
);

CREATE TABLE IF NOT EXISTS computed_ratios (
    country_code TEXT NOT NULL,
    ticker TEXT NOT NULL,
    ratios_json TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (country_code, ticker)
);
"""


def init_db(db_path: str) -> sqlite3.Connection:
    os.makedirs(os.path.dirname(db_path), exist_ok=True)
    conn = sqlite3.connect(db_path)
    conn.executescript(SCHEMA_SQL)
    conn.commit()
    return conn


def upsert_company(
    conn: sqlite3.Connection,
    country_code: str,
    ticker: str,
    name: str,
    currency: str,
    shares_millions: float,
    isin: str = "",
    sector: str = "",
) -> None:
    conn.execute(
        """
        INSERT INTO companies (ticker, country_code, isin, name, sector, currency, shares_millions)
        VALUES (?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(country_code, ticker) DO UPDATE SET
            isin=excluded.isin, name=excluded.name, sector=excluded.sector,
            currency=excluded.currency, shares_millions=excluded.shares_millions
        """,
        (ticker, country_code, isin, name, sector, currency, shares_millions),
    )
    conn.commit()


def upsert_periods(
    conn: sqlite3.Connection,
    country_code: str,
    ticker: str,
    periods: List[ParsedPeriod],
) -> None:
    now = datetime.now(timezone.utc).isoformat()
    for p in periods:
        conn.execute(
            """
            INSERT INTO financials (country_code, ticker, period_label, period_type, end_date, currency, facts_json, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(country_code, ticker, period_label) DO UPDATE SET
                end_date=excluded.end_date, facts_json=excluded.facts_json, updated_at=excluded.updated_at
            """,
            (country_code, ticker, p.period_label, p.period_type, p.end_date, p.currency, json.dumps(p.facts), now),
        )
    conn.commit()


def upsert_ratios(
    conn: sqlite3.Connection,
    country_code: str,
    ticker: str,
    ratios: Dict[str, Any],
) -> None:
    now = datetime.now(timezone.utc).isoformat()
    conn.execute(
        """
        INSERT INTO computed_ratios (country_code, ticker, ratios_json, updated_at)
        VALUES (?, ?, ?, ?)
        ON CONFLICT(country_code, ticker) DO UPDATE SET
            ratios_json=excluded.ratios_json, updated_at=excluded.updated_at
        """,
        (country_code, ticker, json.dumps(ratios), now),
    )
    conn.commit()


def export_company_json(conn: sqlite3.Connection, country_code: str, ticker: str, out_dir: str) -> str:
    """Export Screener-compatible JSON payload for static/ISR front-end pages."""
    os.makedirs(out_dir, exist_ok=True)
    comp = conn.execute(
        "SELECT ticker, country_code, isin, name, sector, currency, shares_millions FROM companies WHERE country_code=? AND ticker=?",
        (country_code, ticker),
    ).fetchone()
    if not comp:
        raise KeyError(f"Company {country_code}:{ticker} not found")

    rows = conn.execute(
        "SELECT period_label, period_type, end_date, currency, facts_json FROM financials WHERE country_code=? AND ticker=? ORDER BY end_date",
        (country_code, ticker),
    ).fetchall()
    ratio_row = conn.execute(
        "SELECT ratios_json FROM computed_ratios WHERE country_code=? AND ticker=?",
        (country_code, ticker),
    ).fetchone()

    payload = {
        "ticker": comp[0],
        "country": comp[1],
        "isin": comp[2],
        "name": comp[3],
        "sector": comp[4],
        "currency": comp[5],
        "shares_millions": comp[6],
        "ratios": json.loads(ratio_row[0]) if ratio_row else {},
        "annual": [
            {"period": r[0], "end_date": r[2], "facts": json.loads(r[4])}
            for r in rows if r[1] == "annual"
        ],
        "quarterly": [
            {"period": r[0], "end_date": r[2], "facts": json.loads(r[4])}
            for r in rows if r[1] == "quarterly"
        ],
    }
    out_path = os.path.join(out_dir, f"{country_code.lower()}_{ticker.lower()}.json")
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(payload, f, indent=2)
    return out_path


def generate_sitemap(conn: sqlite3.Connection, base_url: str, out_path: str) -> str:
    """Generate XML sitemap for fast Google & IndexNow discovery."""
    rows = conn.execute("SELECT country_code, ticker FROM companies ORDER BY country_code, ticker").fetchall()
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    urls = [
        f"  <url><loc>{base_url.rstrip('/')}/{c.lower()}/{t.lower()}</loc><lastmod>{today}</lastmod></url>"
        for c, t in rows
    ]
    xml = '<?xml version="1.0" encoding="UTF-8"?>\n<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n' + "\n".join(urls) + "\n</urlset>\n"
    os.makedirs(os.path.dirname(out_path), exist_ok=True)
    with open(out_path, "w", encoding="utf-8") as f:
        f.write(xml)
    return out_path
