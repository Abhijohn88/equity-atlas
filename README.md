# Equity Atlas — GitHub Actions + Supabase Data Engine (₹0/mo Pilot)

Automated EU ESEF financial filing ingestion, IFRS normalization, ratio computation, and Supabase storage.

## 5-Minute Cloud Setup (No Passwords Shared in Chat)

### 1. Set up Supabase (Free 500 MB Postgres)
1. Create a free project at **supabase.com**.
2. Open **SQL Editor → New query**, paste the contents of `supabase_schema.sql`, and click **Run**.
3. Go to **Project Settings → API** and copy:
   - `Project URL` (`SUPABASE_URL`)
   - `service_role` secret key (`SUPABASE_SERVICE_ROLE_KEY`)

### 2. Set up Private GitHub Repo (Free 2,000 Actions mins/mo)
1. Create a **private** repository on GitHub (e.g., `equity-atlas-engine`) and upload all files from this folder (including `.github/workflows/daily_ingest.yml`).
2. In your GitHub repo, go to **Settings → Secrets and variables → Actions → New repository secret** and add:
   - `SUPABASE_URL`
   - `SUPABASE_SERVICE_ROLE_KEY`

### 3. Run Live Portugal Test (`PT`)
1. Open the **Actions** tab in GitHub → **Daily EU ESEF Ingest** → **Run workflow**.
2. Keep `countries = PT` and `limit = 15`, then click **Run workflow**.
3. Within ~30 seconds, check **Table Editor** in Supabase (`companies`, `financials`, `filings_log`) to inspect your live extracted Portuguese company data.

## Local Test (Optional)
```bash
pip install lxml
python3 pipeline.py --mode test
```
