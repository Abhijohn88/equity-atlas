"""Workflow 3: Static SEO-Ready HTML Generator — Builds complete HTML company pages with embedded financial tables."""

import argparse
from datetime import datetime, timezone
import html
import json
import os
from typing import Any, Dict, List


def _fmt_num(val: Any, decimals: int = 1, suffix: str = "") -> str:
    if val is None or val == "":
        return "—"
    try:
        num = float(val)
    except (TypeError, ValueError):
        return "—"
    return f"{num:,.{decimals}f}{suffix}"


def _esc(val: Any) -> str:
    return html.escape(str(val or ""))


def _history_badge(status: str) -> str:
    labels = {
        "COMPLETE_FULL": ("10Y Verified History", "#0f766e", "#ccfbf1"),
        "COMPLETE_YOUNG": ("Complete Since IPO", "#0369a1", "#e0f2fe"),
        "VERIFIED_AVAILABLE_2020_PLUS": ("Verified 2020+ (Backfill Running)", "#b45309", "#fef3c7"),
    }
    label, fg, bg = labels.get(status, (status or "Pending Verification", "#475569", "#f1f5f9"))
    return f'<span class="badge" style="color:{fg};background:{bg};">{_esc(label)}</span>'


def _render_table(rows: List[Dict[str, Any]], columns: List[tuple]) -> str:
    if not rows:
        return "<p class=\"muted\">No verified rows available for this statement yet.</p>"
    headers = "".join(f"<th>{_esc(label)}</th>" for _, label, _ in columns)
    body_rows = []
    for row in rows:
        cells = []
        for key, _, dec in columns:
            if dec == "text":
                cells.append(f"<td><strong>{_esc(row.get(key, '—'))}</strong></td>")
            elif dec == "pct":
                cells.append(f"<td class=\"num\">{_fmt_num(row.get(key), 1, '%')}</td>")
            else:
                cells.append(f"<td class=\"num\">{_fmt_num(row.get(key), dec)}</td>")
        body_rows.append("<tr>" + "".join(cells) + "</tr>")
    return f'<div class="table-wrap"><table><thead><tr>{headers}</tr></thead><tbody>{"".join(body_rows)}</tbody></table></div>'


def _base_css() -> str:
    return """
:root{--bg:#f8fafc;--card:#ffffff;--ink:#0f172a;--muted:#64748b;--line:#e2e8f0;--accent:#1d4ed8;}
*{box-sizing:border-box;}
body{margin:0;font-family:system-ui,-apple-system,Segoe UI,Roboto,sans-serif;background:var(--bg);color:var(--ink);line-height:1.5;}
.container{max-width:1100px;margin:0 auto;padding:24px 16px 64px;}
header{display:flex;justify-content:space-between;align-items:center;border-bottom:1px solid var(--line);padding-bottom:14px;margin-bottom:24px;flex-wrap:wrap;gap:12px;}
header a{color:var(--ink);text-decoration:none;font-weight:700;font-size:1.1rem;}
.card{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:20px;margin-bottom:20px;}
h1{margin:0 0 6px;font-size:1.75rem;}
h2{margin:0 0 12px;font-size:1.15rem;}
.muted{color:var(--muted);font-size:0.92rem;}
.badge{display:inline-block;padding:3px 10px;border-radius:999px;font-size:0.78rem;font-weight:600;margin-left:8px;vertical-align:middle;}
.kpi-grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(145px,1fr));gap:12px;margin-top:14px;}
.kpi{background:#f8fafc;border:1px solid var(--line);border-radius:8px;padding:12px;}
.kpi-label{font-size:0.78rem;color:var(--muted);text-transform:uppercase;letter-spacing:0.03em;}
.kpi-val{font-size:1.2rem;font-weight:700;margin-top:2px;}
.table-wrap{overflow-x:auto;}
table{width:100%;border-collapse:collapse;font-size:0.9rem;}
th,td{padding:9px 10px;border-bottom:1px solid var(--line);text-align:left;white-space:nowrap;}
th{background:#f1f5f9;font-weight:600;font-size:0.82rem;color:#334155;}
td.num,th.num{text-align:right;font-variant-numeric:tabular-nums;}
a.ticker-link{color:var(--accent);text-decoration:none;font-weight:600;}
a.ticker-link:hover{text-decoration:underline;}
footer{margin-top:32px;font-size:0.8rem;color:var(--muted);border-top:1px solid var(--line);padding-top:16px;}
"""


def render_company_html(payload: Dict[str, Any]) -> str:
    comp = payload["company"]
    ratios = payload.get("ratios") or {}
    tables = payload.get("tables") or {}
    cc = _esc(comp.get("country_code"))
    tkr = _esc(comp.get("ticker"))
    name = _esc(comp.get("name"))
    currency = _esc(comp.get("currency", "EUR"))
    badge = _history_badge(comp.get("history_status", ""))

    kpis = [
        ("Market Cap", _fmt_num(ratios.get("mcap"), 1, f"M {currency}")),
        ("Price", _fmt_num(ratios.get("price"), 2, f" {currency}")),
        ("P/E", _fmt_num(ratios.get("pe"), 1)),
        ("P/B", _fmt_num(ratios.get("pb"), 2)),
        ("ROE", _fmt_num(ratios.get("roe"), 1, "%")),
        ("ROCE", _fmt_num(ratios.get("roce"), 1, "%")),
        ("Debt / Equity", _fmt_num(ratios.get("de"), 2)),
        ("Sales 3Y CAGR", _fmt_num(ratios.get("sales_cagr_3y"), 1, "%")),
    ]
    kpi_html = "".join(
        f'<div class="kpi"><div class="kpi-label">{_esc(lbl)}</div><div class="kpi-val">{_esc(val)}</div></div>'
        for lbl, val in kpis
    )

    pnl_html = _render_table(
        tables.get("profit_loss") or [],
        [
            ("period", "Period", "text"),
            ("revenue", f"Revenue ({currency}M)", 2),
            ("operating_profit", "Operating Profit", 2),
            ("opm_pct", "OPM %", "pct"),
            ("pbt", "PBT", 2),
            ("tax_expense", "Tax", 2),
            ("net_profit", "Net Profit", 2),
            ("eps", "EPS", 2),
        ],
    )
    bs_html = _render_table(
        tables.get("balance_sheet") or [],
        [
            ("period", "Period", "text"),
            ("equity", "Equity", 2),
            ("borrowings", "Borrowings", 2),
            ("total_liabilities", "Total Liabilities", 2),
            ("total_assets", "Total Assets", 2),
            ("cash", "Cash", 2),
        ],
    )
    cf_html = _render_table(
        tables.get("cash_flow") or [],
        [
            ("period", "Period", "text"),
            ("cfo", "Operating Cash Flow", 2),
            ("capex", "CapEx", 2),
        ],
    )

    title = f"{name} ({tkr}) Financial Statements, Ratios & Analysis — Equity Atlas"
    desc = f"Verified statutory ESEF financial statements, P&L, Balance Sheet, Cash Flow, and key ratios for {name} ({tkr}, {cc})."
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width,initial-scale=1" />
  <title>{title}</title>
  <meta name="description" content="{desc}" />
  <style>{_base_css()}</style>
</head>
<body>
  <div class="container">
    <header>
      <a href="../../index.html">Equity Atlas</a>
      <span class="muted">{cc} &middot; LEI: {_esc(comp.get("lei", "—"))}</span>
    </header>
    <div class="card">
      <h1>{name} ({tkr}) {badge}</h1>
      <p class="muted">Currency: {currency} &middot; Latest Period: {_esc(ratios.get("latest_period", "—"))} &middot; Statutory source: Official EU ESEF/OAM filings.</p>
      <div class="kpi-grid">{kpi_html}</div>
    </div>
    <div class="card"><h2>Profit &amp; Loss Statement</h2>{pnl_html}</div>
    <div class="card"><h2>Balance Sheet</h2>{bs_html}</div>
    <div class="card"><h2>Cash Flow Statement</h2>{cf_html}</div>
    <footer>
      <p>Fundamentals sourced directly from verified EU regulatory ESEF/OAM filings. Market prices are decoupled and informational only. Generated {datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")}.</p>
    </footer>
  </div>
</body>
</html>
"""


def render_index_html(index_doc: Dict[str, Any]) -> str:
    companies = index_doc.get("companies") or []
    rows = []
    for c in companies:
        cc = str(c.get("country_code", "")).lower()
        tkr = str(c.get("ticker", "")).lower()
        rows.append(
            f"<tr>"
            f'<td><a class="ticker-link" href="{cc}/{tkr}/index.html">{_esc(c.get("name"))} ({_esc(c.get("ticker"))})</a></td>'
            f"<td>{_esc(c.get('country_code'))}</td>"
            f"<td class=\"num\">{_fmt_num(c.get('mcap'), 1)}</td>"
            f"<td class=\"num\">{_fmt_num(c.get('pe'), 1)}</td>"
            f"<td class=\"num\">{_fmt_num(c.get('pb'), 2)}</td>"
            f"<td class=\"num\">{_fmt_num(c.get('roe'), 1, '%')}</td>"
            f"<td class=\"num\">{_fmt_num(c.get('roce'), 1, '%')}</td>"
            f"<td class=\"num\">{_fmt_num(c.get('de'), 2)}</td>"
            f"<td class=\"num\">{_fmt_num(c.get('sales_cagr_3y'), 1, '%')}</td>"
            f"<td>{_history_badge(c.get('history_status', ''))}</td>"
            f"</tr>"
        )
    table_body = "".join(rows) if rows else '<tr><td colspan="10" class="muted">No published companies yet.</td></tr>'
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width,initial-scale=1" />
  <title>Equity Atlas — European Stock Screener &amp; Statutory Fundamentals</title>
  <meta name="description" content="Free European fundamental stock screener built on verified ESEF/OAM filings across Portugal, Belgium, Croatia, and Romania." />
  <style>{_base_css()}</style>
</head>
<body>
  <div class="container">
    <header>
      <a href="index.html">Equity Atlas</a>
      <span class="muted">{len(companies)} Published Companies &middot; PT, BE, HR, RO</span>
    </header>
    <div class="card">
      <h1>European Fundamental Screener</h1>
      <p class="muted">Pre-rendered static pages with verified financial tables sourced from statutory EU ESEF/OAM filings.</p>
      <div class="table-wrap">
        <table>
          <thead>
            <tr>
              <th>Company</th><th>Mkt</th><th class="num">MCap (M)</th><th class="num">P/E</th>
              <th class="num">P/B</th><th class="num">ROE</th><th class="num">ROCE</th>
              <th class="num">D/E</th><th class="num">Sales 3Y</th><th>History Status</th>
            </tr>
          </thead>
          <tbody>{table_body}</tbody>
        </table>
      </div>
    </div>
    <footer>
      <p>Equity Atlas &middot; Static SEO build generated {datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")}.</p>
    </footer>
  </div>
</body>
</html>
"""


def build_static_site(data_dir: str, out_dir: str) -> Dict[str, int]:
    index_path = os.path.join(data_dir, "screener_index.json")
    with open(index_path, "r", encoding="utf-8") as f:
        index_doc = json.load(f)

    os.makedirs(out_dir, exist_ok=True)
    with open(os.path.join(out_dir, "index.html"), "w", encoding="utf-8") as f:
        f.write(render_index_html(index_doc))

    pages_built = 0
    for entry in index_doc.get("companies") or []:
        cc = str(entry["country_code"]).lower()
        tkr_upper = str(entry["ticker"]).upper()
        tkr_lower = tkr_upper.lower()
        json_path = os.path.join(data_dir, "companies", cc, f"{tkr_upper}.json")
        if not os.path.exists(json_path):
            continue
        with open(json_path, "r", encoding="utf-8") as f:
            payload = json.load(f)
        page_dir = os.path.join(out_dir, cc, tkr_lower)
        os.makedirs(page_dir, exist_ok=True)
        with open(os.path.join(page_dir, "index.html"), "w", encoding="utf-8") as f:
            f.write(render_company_html(payload))
        pages_built += 1

    sitemap_src = os.path.join(data_dir, "sitemap.xml")
    if os.path.exists(sitemap_src):
        with open(sitemap_src, "r", encoding="utf-8") as src, open(os.path.join(out_dir, "sitemap.xml"), "w", encoding="utf-8") as dst:
            dst.write(src.read())

    return {"index_built": 1, "company_pages_built": pages_built}


def main() -> None:
    parser = argparse.ArgumentParser(description="Build SEO-ready static HTML pages for Cloudflare Pages")
    parser.add_argument("--data-dir", default="web_data")
    parser.add_argument("--out-dir", default="site_dist")
    args = parser.parse_args()
    print(json.dumps(build_static_site(args.data_dir, args.out_dir), indent=2))


if __name__ == "__main__":
    main()
