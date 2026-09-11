# Crypto Event Intelligence System

Event-driven, multi-model crypto news analyzer with API-key failover, dedup/event memory,
6-stage cheap→expensive pipeline, NVIDIA final layer, Telegram alerts and a measurable
prediction → observation → outcome → model-performance feedback loop.

## Setup
    python -m venv .venv && source .venv/bin/activate   # Windows: .venv\Scripts\activate
    pip install -r requirements.txt
    cp .env.example .env      # fill keys
    python main.py

## Key failover
Every provider (GEMINI / GROQ / NVIDIA) has a KeyPool. Requests always start at KEY_1;
on 429 the key cools down (30s → 60s → ... max 15m), on 401/403 it's disabled for 1h,
on 5xx/network it cools down briefly, and the next key is tried transparently.
Check health with /keys in the bot.

## Telegram
Start the bot, send /start to get your chat id, put it in TELEGRAM_ALERT_CHAT_ID
(or a channel id where the bot is admin).

## Funnel
Sources → Stage0 (hash → embedding → facts → state diff) → Stage1 (5 models, relevance)
→ Stage2 (market impact) → Stage3 (assets) → Stage4 (per-asset impact)
→ Stage5 (deep cross-check, only important) → Final NVIDIA (only critical) → Telegram
→ Observer records price at 15m/1h/3h/6h/24h → Outcome → ModelPerformance (/performance).

## Telegram product (NeuroPulse)

The Telegram subsystem is a full product, not just an alert sink:

- **User area** — `/start` opens a dashboard with live system status, latest and critical
  alerts, market overview, event search, watchlist, per-user settings (assets, event types,
  minimum priority, regions, language) and subscription state. Navigation is inline;
  no command typing required.
- **Admin area** — `/admin` (server-side allow-list via `TELEGRAM_ADMIN_IDS`) exposes users,
  paying customers and MRR, live system health, AI model status and latency, provider key
  availability, events, alert monitoring, system logs with pagination, and analytics.
- **Plans** — FREE / PRO / ELITE with configurable delay, daily cap, priority floor and
  feature flags (env defaults, DB overrides in `bot_plans`).
- **Delivery** — the pipeline flow is unchanged: `Event → Analysis → Alert Policy →
  AlertOutbox → Telegram`. Fan-out to subscribers is a second, durable stage
  (`bot_alert_deliveries`) with its own retry, so it can never break outbox retries.

Setup: copy what you need from `.env.telegram.example`, run
`python scripts/init_bot_schema.py` (optional, additive and idempotent), then `python main.py`.
See `TELEGRAM_REDESIGN_REPORT_fa.md` for the full report and `EXAMPLE_TELEGRAM_UI.txt` for
rendered samples of every screen.
