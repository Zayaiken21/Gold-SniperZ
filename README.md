# Gold-SniperZ — NeuroTrader 369

A trading intelligence platform for MetaTrader 5 with a neural-network command centre.

- **Frontend** (`docs/`): a static site for GitHub Pages. Vanilla ES modules and Three.js; no build step.
- **Backend** (`backend/`): FastAPI service that talks to a running MT5 terminal through the official `MetaTrader5` package. Runs on the Windows machine or VPS where MT5 is installed.

> **Default behaviour: ANALYSIS ONLY.** Nothing can place an order until you deliberately switch to PAPER, and LIVE needs two separate operator actions plus a typed authorization. See [Safety model](#safety-model).

---

## Status at a glance

| Area | State |
|---|---|
| Safety gates (modes, live authorization, emergency stop, idempotency) | Implemented and tested |
| 18-check neural trade verification | Implemented and tested; enforced by the backend |
| Risk engine (sizing from broker tick specs, limits, R:R, exposure) | Implemented and tested |
| Strategy engine (BOS, FVG, premium/discount, previous-day H/L, sessions, MTF) | Implemented and tested |
| Strategy engine (MSS, order blocks, liquidity sweeps) | **Not implemented.** Enabling them blocks signals |
| Paper trading (real quotes, simulated fills, labelled PAPER) | Implemented and tested |
| Live execution to MT5 | Implemented against the documented MT5 API. **Not yet validated on a real terminal**; see [Before going live](#before-going-live) |
| Neural globe (3D, three orbits, 3/6/9 anchors, event-driven effects) | Implemented; rendered and checked in headless Chrome |
| Dashboard (watchlist, account, ticket, verification, activity, history) | Implemented; exercised end to end in headless Chrome |
| Other dashboard pages (Market Intelligence, Strategy Lab, Risk Management, Performance Analytics as UI pages) | **Not implemented as pages.** Their data is available through the API |
| React / TypeScript frontend | **Not used.** Plain modules keep GitHub Pages deployable without a build |
| Audit log and export | Implemented (SQLite, JSON export) |
| Position modification, pending-order management | **Not implemented** |
| Economic news filter | **Not implemented** (optional in the spec) |
| Emergency policy for existing positions | Only `HOLD` (positions are never closed automatically) |
| PostgreSQL | **Not implemented.** SQLite only |

---

## Repository layout

```
docs/                     GitHub Pages frontend (serve this folder)
  index.html              Layout and dialogs
  styles.css              Visual identity
  app.js                  Dashboard controller (REST + WebSocket)
  globe.js                Three.js neural globe
backend/
  neurotrader/
    config.py             Settings from environment variables
    app.py                FastAPI routes, auth, rate limiting, WebSocket
    engine.py             Modes, live authorization, emergency stop, execution gate
    verification.py       The 18 pre-trade checks (pure functions)
    risk.py               Limits, lot sizing from broker specs, R:R
    strategy.py           Market-structure conditions from real candles
    mt5_adapter.py        Wrapper around the official MetaTrader5 package
    audit.py              SQLite audit log, idempotency store, paper trades
  tests/                  47 tests; fakes exist only in the test suite
  requirements.txt        Cross-platform dependencies
  requirements-mt5.txt    Adds the MetaTrader5 package (Windows only)
  .env.example            Every environment variable, with placeholders
```

---

## Safety model

These rules are enforced in the backend. The browser cannot bypass them.

1. **Startup mode** is `ANALYSIS_ONLY` (or `PAPER`). `LIVE` cannot be the startup mode and is never restored after a restart.
2. **Operator switch.** `NT369_ALLOW_LIVE_TRADING` must be `true` before LIVE can be authorized. It defaults to `false`.
3. **Live authorization.** You must type `I AUTHORIZE LIVE TRADING` and choose a window of up to `NT369_AUTH_MINUTES_MAX` minutes (default 60). When the window expires, the mode falls back to `ANALYSIS_ONLY`.
4. **Verification gate.** Every execute re-runs all 18 checks on the server. Any `FAILED` check blocks the order and each failure is reported with its reason. `WARNING` does not block.
5. **Emergency stop.** Blocks new entries and revokes live authorization. Existing positions are **not** closed automatically (policy `HOLD`). Clearing it requires typing `RESUME ENTRIES`.
6. **Paper mode never contacts the broker.** It fills at the live quote and labels every trade `PAPER`. Without a real quote it refuses to act.
7. **Confirmed means confirmed.** A position is reported as open only after the broker's position list shows it. A close is reported only after the position is gone. If the broker's answer is unknown after a network failure, the request is recorded as `UNKNOWN_RECONCILE_REQUIRED` and is never resent automatically.
8. **Idempotency.** Execute and close require an `Idempotency-Key` header. A repeated key returns the stored result and places no second order.
9. **Secrets.** The API token and MT5 credentials come only from environment variables. They are never returned by any endpoint or written to the audit log. Account logins are stored as a truncated SHA-256 hash.

---

## Running the backend

### Linux or macOS (development, analysis and paper mode without a terminal)

```bash
cd backend
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env            # then edit: set NT369_API_TOKEN
set -a && source .env && set +a
uvicorn neurotrader.app:get_app --factory --host 127.0.0.1 --port 8000
```

Without the MetaTrader5 package the status reports `ERROR` with the reason, and every market and account endpoint returns "unavailable". Nothing is simulated.

### Windows with MetaTrader 5 (the real bridge)

1. Install the MT5 terminal and log in to the **demo** account first.
2. In the terminal, enable *Tools → Options → Expert Advisors → Allow algorithmic trading*.
3. Create a Python 3.11 virtual environment and install the Windows requirements:

   ```powershell
   cd backend
   py -3.11 -m venv .venv
   .venv\Scripts\Activate.ps1
   pip install -r requirements-mt5.txt
   ```

4. Create `backend\.env` from `.env.example`. Set `NT369_API_TOKEN`, `NT369_ALLOWED_LOGINS` (your demo login), and `MT5_PATH` if the terminal is not in the default location.
5. Start the server:

   ```powershell
   uvicorn neurotrader.app:get_app --factory --host 127.0.0.1 --port 8000
   ```

6. Put an HTTPS reverse proxy in front of it (Caddy or nginx). **The GitHub Pages site is served over HTTPS and browsers block plain `http://` and `ws://` calls from it**, so the public address must be `https://` and `wss://`.

### Tests

```bash
cd backend
pytest -q
```

The suite covers risk sizing, strategy conditions, all 18 checks, every live and paper gate, idempotency, unknown broker outcomes, the emergency stop, and the HTTP surface. Test doubles live in `backend/tests/fakes.py` and are never used by the server.

---

## Deploying the frontend (GitHub Pages)

1. In the repository settings, choose **Pages → Deploy from a branch → `main` → `/docs`**.
2. Open the site, go to **Settings** (top right), and enter:
   - **Backend address**: your HTTPS backend, for example `https://trade.example.com`
   - **API token**: the value of `NT369_API_TOKEN`. It is kept for the browser session only.
3. Add the site origin to `NT369_CORS_ORIGINS` on the backend, for example `https://zayaiken21.github.io`.

The token never goes into the repository. The frontend holds it in `sessionStorage`, which is cleared when the browser session ends.

---

## API summary

All routes except `/api/health` require `Authorization: Bearer <token>`. Write routes are rate-limited to 30 per minute per client. Execute and close require `Idempotency-Key`.

| Method | Path | Purpose |
|---|---|---|
| GET | `/api/health` | Liveness (public) |
| GET | `/api/status` | Connection, latency, mode, live authorization, emergency state, account |
| GET | `/api/account` | Account figures from the broker |
| GET | `/api/market/watchlist` | Broker bid/ask for the watchlist |
| GET | `/api/market/{symbol}?timeframe=M15&count=200` | Candles and quote |
| POST | `/api/agent/analyze` | Run strategy analysis (no orders) |
| GET | `/api/agent/checklist` | Last verification result |
| GET | `/api/agent/activity?since=N` | Event stream |
| POST | `/api/agent/mode` | `ANALYSIS_ONLY`, `PAPER`, or `LIVE` (LIVE needs authorization) |
| POST | `/api/agent/authorize` | Typed live authorization with a time window |
| POST | `/api/trades/preview` | Sizing and all 18 checks, no order |
| POST | `/api/trades/execute` | Verified order (`Idempotency-Key` required) |
| POST | `/api/trades/close` | Close a position (`Idempotency-Key` required) |
| POST | `/api/emergency-stop` | Activate or clear (clearing needs `RESUME ENTRIES`) |
| GET | `/api/positions` | Live and paper open positions |
| GET | `/api/orders` | Pending orders |
| GET | `/api/history?days=30` | Broker deals and paper trades |
| GET | `/api/performance` | Win rate, average win/loss, profit factor, expectancy, drawdown, streaks (live and paper separately) |
| GET/PUT | `/api/risk/limits` | Read or change limits (validated, out-of-range values refused) |
| GET/PUT | `/api/strategy` | Enabled strategy conditions |
| GET | `/api/audit/export` | Full audit log as JSON |
| WS | `/ws` | Send `{"token": "..."}` first; then receive `status` and `event` messages |

Example:

```bash
curl -X POST https://trade.example.com/api/trades/preview \
  -H "Authorization: Bearer $NT369_API_TOKEN" -H "Content-Type: application/json" \
  -d '{"symbol":"XAUUSD","side":"BUY","stop_loss":1993.7,"take_profit":2013.5}'
```

---

## Strategy conditions

Each condition reports `MET`, `NOT MET`, or `NOT EVALUATED`. A setup is produced only when a direction exists and every enabled condition is `MET`.

- **MARKET_STRUCTURE**: confirmed swing highs and lows on the primary timeframe.
- **BOS**: the most recent close beyond a previously confirmed swing within 30 bars. The check uses only information available at that bar, so it does not look ahead.
- **FVG**: a three-candle gap in the direction of the break, within 20 bars.
- **PREMIUM_DISCOUNT**: longs need price below the equilibrium of the impulse leg that broke structure; shorts need price above it.
- **PREV_DAY_HL**: price beyond the previous completed daily candle's high (long) or low (short).
- **SESSION**: an allowed session is active. Session windows are in UTC: Asia 00:00–09:00, London 07:00–16:00, New York 12:00–21:00.
- **MTF_CONFIRMATION**: the higher timeframe (default H4) shows a break in the same direction.
- **MSS, ORDER_BLOCK, LIQUIDITY_SWEEP**: not implemented. Enabling one blocks all signals.

The ticket suggests a stop-loss just beyond the last confirmed swing (a 0.05% buffer), and a take-profit at 2× the stop distance. These are suggestions: the backend re-checks the sides, the minimum reward-to-risk, the broker's minimum stop distance, and re-derives the lot size.

---

## Lot sizing

Lot size comes from the broker's own specification for each symbol:

```
loss per lot  = (stop distance / tick size) × tick value (profit currency)
lot           = floor(min(risk money / loss per lot, max lot, broker max) / volume step) × volume step
```

If the profit currency differs from the account currency, the order is **blocked** rather than guessed, because currency conversion is not implemented. If the risk budget is below the broker minimum, the order is blocked.

---

## Globe ↔ backend mapping

The globe does not decide on its own that something happened. Every effect follows a backend event:

| Backend event | Globe |
|---|---|
| MT5 `CONNECTED` / any other state | Lit / subdued disconnected state |
| Analysis started (`SCANNING`) | Nodes illuminate progressively |
| Market data received (`ANALYZING`) | Connections brighten |
| Valid strategy signal (`SETUP_DETECTED`) | Cyan pulse across the sphere |
| Verification run | Violet scanning ring |
| Order submitted (`EXECUTING`) | Energy pulse travels across the globe |
| Trade confirmed by the broker or paper fill | Confirmation ring; monitoring indicator appears |
| Position open (positions poll) | Persistent orbital indicator |
| Position closed (broker-confirmed) | Indicator removed |
| Emergency stop | Red tint |

---

## Before going live

Do these in order. Do not skip steps.

1. **Validate the MT5 bridge on a demo account.** Run analysis and paper trades for at least a week. Confirm the broker's answers match the code's expectations, in particular:
   - The `type_filling` mode accepted by your broker (`ORDER_FILLING_IOC` is used; some brokers require `FOK` or `RETURN`).
   - Position identification after a market order (`find_opened_position` matches by ticket and magic number).
   - Closing a position by ticket, and whether your broker supports partial closes.
   - Daily P/L: the code uses midnight UTC. If your broker's day boundary differs, adjust `_daily_pnl_pct`.
2. **Set `NT369_ALLOWED_LOGINS`** to the exact account you intend to trade. Without it, any account the terminal is logged into is accepted.
3. **Tune the risk limits** through `PUT /api/risk/limits`. Defaults are 0.5% per trade, 2% daily loss, 10% drawdown, 3 positions, 1.0 lots total.
4. **Keep `NT369_ALLOW_LIVE_TRADING=false`** until steps 1–3 are complete. Enable it only when you intend to authorize live trading.
5. Have someone else review the verification and execution code before real money is used.

---

## Implementation report

### Completed

- Backend: safety gates, 18-check verification, risk engine, strategy engine for the listed conditions, MT5 adapter, paper trading, performance statistics, audit log with export, WebSocket feed, rate limiting, input validation, health monitoring with reconnect.
- Frontend: neural globe with three orbits, 3/6/9 anchors, particles, atmospheric glow, zoom and rotation, responsive sizing, event-driven effects; dashboard with top bar, watchlist, globe centre, strategy analysis, account, trade ticket, open positions, verification checklist, activity feed, history, notifications, settings, mode and live authorization dialogs, emergency stop.
- Tests: 47 backend tests, all passing.
- Verified in headless Chrome: connected paper session with a full analysis → preview → paper execute flow, and the disconnected state. The MT5 terminal itself was **not** available in this environment.

### Not completed

- The UI pages for Market Intelligence, Strategy Laboratory, Risk Management, Performance Analytics, and Trade History as separate pages. Their data is available from the API; the dashboard shows history and positions.
- MSS, order-block, and liquidity-sweep conditions; previous-session high and low; a configurable timeframe selector in the UI (the API and engine support the primary and higher timeframes).
- Position modification, pending-order management, economic-news restrictions, and a non-`HOLD` emergency policy.
- Currency conversion for accounts whose currency differs from the symbol's profit currency (orders are blocked in that case).
- PostgreSQL, per-user accounts, token rotation, and CI.
- Validation against a live MT5 terminal (see above).

### Needs your credentials or authorization

- `NT369_API_TOKEN`: generate and store it yourself. Never commit it.
- `MT5_LOGIN`, `MT5_PASSWORD`, `MT5_SERVER` (optional if the terminal is already logged in), and `NT369_ALLOWED_LOGINS`.
- An HTTPS host and domain for the backend, and the CORS origin for your GitHub Pages site.
- Setting `NT369_ALLOW_LIVE_TRADING=true` and typing the live authorization phrase. Both are your decisions and should follow the steps in [Before going live](#before-going-live).
- Choosing the GitHub Pages source folder (`/docs`) in the repository settings.

---

## Disclaimer

This software can place real orders with real money when configured for LIVE trading. Trading leveraged instruments can lose more than you deposit. Run it on a demo account until you have verified its behaviour with your broker. Nothing here is financial advice.
