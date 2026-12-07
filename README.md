# India Skills Live Desk

Public website for the India day-trader skills (NSE/BSE). Visitors open the site, optionally connect **their own** Zerodha Kite **or Upstox** API key for live prices, and run all 11 skills in the browser.

- App code: `public-web/`
- Skills: `india-day-trader-skill/india-*`
- Orders: **paper only** in this MVP

## Local run

```bash
cd public-web
pip install -r requirements.txt
uvicorn app:app --host 0.0.0.0 --port 8080
```

Open http://127.0.0.1:8080

## Permanent cloud deploy (Render)

1. Push this repo to GitHub (`chanduchimera`).
2. On [Render](https://render.com): **New → Web Service → Connect this repo**.
3. Runtime: **Docker** (uses root `Dockerfile`).
4. After deploy, set env:
   - `PUBLIC_BASE_URL` = `https://YOUR-SERVICE.onrender.com`
5. Broker redirect URLs:
   - Kite: `https://YOUR-SERVICE.onrender.com/api/kite/callback` ([developers.kite.trade](https://developers.kite.trade))
   - Upstox: `https://YOUR-SERVICE.onrender.com/api/upstox/callback` ([Upstox apps](https://account.upstox.com/developer/apps))

Health check: `/api/health`

## Temporary share (laptop on)

```bat
public-web\start_public_anywhere.bat
```

## Disclaimer

Education / tooling only — not financial advice. Do not share your API secret publicly.
