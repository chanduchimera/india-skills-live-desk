# India Trade Desk — phone, voice, share

## New dashboard (default home)

Opens with:
- **Live TradingView charts** — Nifty, Bank Nifty, Sensex + sector tabs
- **BUY board** — reason, trend, entry, stop, target, live exit, news
- **SELL / EXIT board** — separate list (target/stop hit, RSI trim, manual)
- **Entry notifications** — Windows toast + browser alert when LTP reaches entry
- Prompt / voice + Full brief / Scan / ORB (existing)

Refresh stock LTP: button **Refresh quotes** (Yahoo fallback) or ask Cursor **“refresh kite quotes”** for live Kite prices in market hours.

## What you get by default

All core skills are wired in one place:

| Skill | Role on the desk |
|-------|------------------|
| india-scanner | Find stocks (daily / ORB) |
| india-news | Impact news / announcements |
| india-entry | Entry trigger status |
| india-exit | Stop + target + flat-by |
| research-engine | Strategy / briefing |
| (+ risk, alerts, budget, broker) | Shown in catalog; used from Cursor when needed |

One prompt runs the flow:

**scan → reason → trend → entry → stop/target → live exit rule → news impact**

## On your phone

1. PC: double-click `start_phone_desk.bat` (leave open).
2. Phone (same Wi‑Fi): open **http://\<PC-IP\>:8502**
3. Tap **Full brief** or type/speak a prompt, then **Run prompt**.
4. Voice: tap **Speak prompt** → paste into the box → Run (phone Chrome/Safari mic).

### Example prompts

- `Full brief for tomorrow`
- `Scan and find stocks`
- `News impact on watchlist`
- `ORB scan now`
- `How to share with others`

## Send to others / use off your Wi‑Fi (no admin)

| Mode | How |
|------|-----|
| **Any network (mobile data)** | On PC double‑click `start_phone_desk_anywhere.bat`. Copy the `https://….trycloudflare.com` link from the black window → open on phone. **No admin install** (uses portable `tools\cloudflared.exe`). |
| Same Wi‑Fi only | `start_phone_desk.bat` → `http://192.168.x.x:8502` |
| WhatsApp | After Full brief → **Copy/share text** → paste |
| Cursor chat anywhere | Type prompts in Cursor on phone (PC agent runs skills) |

Notes for the Cloudflare link:
- Works on mobile data / other Wi‑Fi.
- Link is **temporary** and changes each restart.
- Anyone with the live link can open the desk — stop the bat when done.
- No Windows admin / MSI install required.

## Live exit (when it’s going wrong)

Each card includes:

- **Stop** and **Target**
- **Live exit** text: close below stop → exit; hit target → exit; flat by 15:00 for CAS; **also exit / stay out if high-impact news** (results, SEBI, rating)

During market hours, re-run **Entry status** / ask in Cursor: `live exit check ICICIBANK`.

## Cursor on phone (no browser)

Just message:

> full brief for tomorrow with entry target and news

The agent runs the same skills and replies in chat.

Not financial advice. Rule matches are not buy recommendations.
