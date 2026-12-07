# India Skills Public Web (Kite live data)

Simple public website for the India day-trader skills. Visitors open a URL, connect **their own** Zerodha Kite API key, login at Zerodha, then run Scan / Entry / Exit / News / Alerts on **live** data. Your laptop does not need to be on once this is deployed to the cloud.

**Orders: paper only** (no live place_order in this MVP).

## Local run

```bash
cd public-web
pip install -r requirements.txt
uvicorn app:app --host 0.0.0.0 --port 8080
```

Open http://127.0.0.1:8080

Windows: double-click `start_public_web.bat` from the repo root (or this folder).

## Kite Connect setup

1. Create an app at https://developers.kite.trade  
2. Set redirect URL exactly to:
   - Local: `http://127.0.0.1:8080/api/kite/callback`
   - Cloud: `https://YOUR-DOMAIN/api/kite/callback`
3. On the website: enter **API Key + API Secret** → Connect → complete Zerodha login  
4. Use **Live LTP** / Scan / Entry (live prices when connected)

Optional env:

```bash
set PUBLIC_BASE_URL=https://YOUR-DOMAIN
```

Needed on cloud so the callback URL shown/used matches your HTTPS host.

## Deploy (laptop off)

Build from **repo root** (needs `india-day-trader-skill` next to `public-web`):

```bash
docker build -f public-web/Dockerfile -t india-skills-web .
docker run -p 8080:8080 -e PUBLIC_BASE_URL=https://YOUR-DOMAIN india-skills-web
```

Or deploy this image to Railway / Render / Fly.io and set `PUBLIC_BASE_URL` to the public HTTPS URL. Whitelist that callback in Kite.

## Security notes

- Each visitor uses **their own** API key/secret (session cookie).  
- Secret is kept in server memory for the session — restart clears it.  
- Do not enable live orders until you add explicit confirmations and risk checks.  
- Not financial advice.

## API sketch

| Method | Path | Purpose |
|--------|------|---------|
| POST | `/api/kite/connect` | Save key/secret, return Zerodha login URL |
| GET | `/api/kite/callback` | Finish login, store access token |
| POST | `/api/ltp` | Live LTP for symbols |
| POST | `/api/skills/scan` | Nifty daily scan (+ live LTP if connected) |
| POST | `/api/skills/entry` | Entry check |
| POST | `/api/skills/exit` | Stop/target plan |
| POST | `/api/skills/news` | News |
| POST | `/api/skills/alerts/*` | Add / list / check alerts |
