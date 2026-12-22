# Equity Atlas — Data Sources & Redistribution Status

| Source | Role | Commercial Redistribution Status | Notes |
| --- | --- | --- | --- |
| Statutory ESEF / OAM filings (`CMVM`, Portugal) | Audited financial statements | Statutory public disclosures — **verify CMVM SDI reuse terms before commercial resale** | Attribute issuer & filing period; do not alter reported figures. |
| `filings.xbrl.org` (XBRL International) | Nonprofit ESEF discovery index | **No formal commercial SLA/license documented** | Use politely (low request rate); store source URL & SHA-256 hash. |
| `GLEIF` LEI API | Legal entity identity (`LEI`, status, incorporation) | **CC0 1.0 Public Domain** | Free for commercial and non-commercial use. |
| Yahoo Finance (`price_client.py`) | EOD market prices | **DISABLED (`ENABLE_YAHOO_QUOTES` off by default)** | Unlicensed for commercial redistribution. Price-dependent ratios stay `None` until replaced with a licensed feed. |
