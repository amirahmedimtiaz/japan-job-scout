# Japan Job Scout

Automated, zero-dependency Python job scout for **English-only Data Engineer, Data Analyst/BI, and Backend Software Engineer** roles in Japan (¥7.5M+ floor, ¥10M+ priority tier).

## What It Queries
1. **Direct Public ATS APIs** (zero login walls, zero CAPTCHAs):
   - **Greenhouse (29 boards):** PayPay, PayPay Card, Coupang, Appier, New Relic, Braze, Asana, Fastly, Mixpanel, Stripe, Datadog, Databricks, Cloudflare, Airbnb, Wolt, Wise, Coinbase, MongoDB, Elastic, Figma, Anthropic, Agoda, Twilio, Okta, GitLab, Pinterest, Roblox, Dropbox, Lyft.
   - **Workable (2 boards):** Mercari / Merpay, SmartNews.
   - **Lever (5 boards):** Woven by Toyota, Spotify, Palantir, Binance, Crypto.com.
   - **Ashby (12 boards):** OpenAI, Notion, Linear, Cohere, Snowflake, Perplexity, ElevenLabs, Cursor, Modal, Supabase, PostHog, Airbyte.
   - **SmartRecruiters (2 boards):** Wise, ServiceNow.
2. **Curated English-Friendly Japan Tech Boards:** TokyoDev (`/jobs/no-japanese-required`) and Japan Dev (Data/Backend/Go/Python/Java/English categories), respecting `robots.txt` and reading structured `schema.org/JobPosting` JSON-LD.
3. **Optional Gmail Saved-Search Alerts (`scout/gmail_alerts.py`):** Ingests LinkedIn & Indeed alert emails via local `gog` CLI or GitHub Actions IMAP secrets (`GMAIL_USER` + `GMAIL_APP_PASSWORD`) without scraping behind login walls.

## Cloud Execution (Free Unlimited GitHub Actions on Public Repo)
- Runs daily at **08:30 JST** via `.github/workflows/daily-scout.yml` (or manually via **Actions → Run workflow**).
- Uses encrypted **Repository Secrets** for privacy:
  - `EXCLUDE_COMPANIES` (comma-separated employer names to silently exclude)
  - Optional: `GMAIL_USER` & `GMAIL_APP_PASSWORD` (for cloud LinkedIn/Indeed email-alert parsing)
- Persists deduplicated state in `data/jobs.db`, updates `reports/latest.md`, and opens a GitHub Issue whenever brand-new Tier A/B roles appear.

## Local Usage
```bash
python3 -m unittest discover -s tests -v
EXCLUDE_COMPANIES="ExampleCorp" python3 run_scout.py
```

Edit `config.json` anytime to adjust salary floors, YoE ceilings, skills, or ATS company slugs.
