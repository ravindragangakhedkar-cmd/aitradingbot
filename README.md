# AI Trading Bot

FastAPI + Jinja2 foundation for a persistent FYERS v3 trading application.

## Current foundation

- FastAPI application and Jinja2 dashboard.
- FYERS OAuth login URL and complete redirect-URL decipher endpoint.
- OAuth state is generated server-side, checked, time-limited (10 minutes), and one-time use.
- FYERS SDK client initialized once and shared by account API handlers.
- Market-data WebSocket start/subscribe endpoints with SDK reconnect enabled and symbol resubscription.
- Encrypted local persistence of the current daily access token, allowing same-day app restarts without another paste/login.
- Funds, positions and order-book read endpoints.
- Evaluation job persistence foundation.
- Approval-gated manual live-order endpoint is implemented; it remains disabled by default until `LIVE_ORDERS_ENABLED=true` is explicitly set by the operator.

## Important FYERS session limitation

FYERS documents that individual-app access tokens expire daily at **6:30 AM IST**. The current FYERS documentation does not provide a usable refresh-token flow for this individual-app login. Therefore, no application can keep the same access token valid indefinitely. This application keeps the authenticated client and WebSocket alive during the token's validity window, reconnects the data socket after transient network interruptions, and stores the token encrypted so a same-day process restart can restore it. A fresh FYERS OAuth login is still required after the broker's daily token expiry or revocation.

The data socket uses a single SDK instance, `reconnect=True`, and restores the configured symbol list. A network outage, broker maintenance, machine sleep, process crash, or internet failure can still interrupt streaming. The health endpoint exposes connection state and last tick time; consumers must reject stale quotes.

## Requirements

- Python 3.10+
- FYERS API v3 individual app and matching redirect URI configured in the FYERS developer portal.
- A persistent machine/VPS. Do not deploy the socket worker as a short-lived serverless function.
- FYERS market-data symbol subscription limits apply (Standard plan currently documents 100 symbols across data-socket connections).

## Windows PowerShell setup

Clone the repository and create a virtual environment:

```powershell
git clone https://github.com/ravindragangakhedkar-cmd/aitradingbot.git
cd aitradingbot
py -3 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
pip install -r requirements.txt
```

Set environment variables in the same PowerShell session (use your own values; never commit them):

```powershell
$env:FYERS_CLIENT_ID = "YOUR_APP_ID"
$env:FYERS_SECRET_KEY = "YOUR_APP_SECRET"
$env:FYERS_REDIRECT_URI = "THE_EXACT_REDIRECT_URI_REGISTERED_WITH_FYERS"
$env:APP_SECRET_KEY = "GENERATE_A_LONG_RANDOM_SECRET"
$env:LIVE_ORDERS_ENABLED = "false"
```

Generate a strong app encryption secret if needed:

```powershell
python -c "import secrets; print(secrets.token_urlsafe(48))"
```

Start the server:

```powershell
uvicorn app.main:app --host 127.0.0.1 --port 8000
```

Open http://127.0.0.1:8000. Click **Connect FYERS**, complete broker login, copy the full redirect URL, paste it into Auto-decipher, and authenticate. Then start the market stream using the API:

```powershell
Invoke-RestMethod -Method Post -Uri http://127.0.0.1:8000/api/fyers/stream/start -ContentType "application/json" -Body '{"symbols":["NSE:NIFTY50-INDEX","NSE:RELIANCE-EQ"]}'
```

Monitor:

- `GET /api/health`
- `GET /api/fyers/status`
- `GET /api/funds`
- `GET /api/positions`
- `GET /api/orders`

API docs: http://127.0.0.1:8000/docs

## Live order entry

The dashboard exposes a live order form and the API exposes:

- POST /api/orders/preview — validates and previews; never submits.
- POST /api/orders/execute — sends a single order through FyersModel.place_order.
- POST /api/orders/cancel/{order_id} — requests cancellation.
- GET /api/orders — inspect broker order book after submission.

To permit live requests, set LIVE_ORDERS_ENABLED=true and TRADING_API_KEY to a separate long random secret in the server environment, then restart the process. Supply that secret in the dashboard order form; API clients must send it in the X-Trade-Approval header. The configured FYERS trading app is **Algo trading app** and its verified static IP is `223.235.241.210`. Keep the live-order switch off until you have also configured the separate approval key and are ready to test with a small, manually reviewed order. Every submitted request also requires confirm_live_order=true and a unique idempotency_key. Reuse of a key is rejected; ambiguous network outcomes are marked UNKNOWN and must be checked in the FYERS order book before any retry.

Single-leg option SELL requests are blocked. A multi-leg option workflow with protective hedge validation is not implemented yet. The live order form is for manually reviewed single orders; it is not an automatic strategy runner.

FYERS API access alone is insufficient for live order entry. FYERS requires a Trading App (not a non-trading/data-only app) and a registered static IP. Orders can also be subject to exchange lot-size/tick-size checks and applicable retail-algo rules. The API acknowledgement is not proof of execution; verify order and trade status.

## Safety and development status

- Never commit `.env`, access tokens, app secrets, or OAuth redirect URLs.
- The token is encrypted at rest using `APP_SECRET_KEY`; protect and back up that secret. Losing it makes the stored token unreadable.
- `LIVE_ORDERS_ENABLED` defaults to `false`; the manual order route is implemented but stays locked until explicitly enabled in the server environment.
- No order may be sent without explicit per-order approval, independent risk checks, duplicate-order protection, and protective hedges for short options.
- Missing/stale data must be reported as unavailable, not treated as a pass.
- Do not produce options backtests using synthetic or assumed option prices.
- The autonomous strategy evaluator, hedge-aware multi-leg workflow, LLM explanation layer, and automated test suite remain future implementation stages. The current evaluation endpoint is a durable scaffold, not a functioning strategy verdict. The current evaluation endpoint is a durable scaffold, not a functioning strategy verdict.


## Trading-date and derivatives-expiry policy

The market calendar endpoint `GET /api/market/calendar?symbol=NSE:RELIANCE-EQ` and every condition-evaluation response apply these rules:

- Trading date is the current exchange session during market hours (09:15–15:30 IST). Before the open, it is the previous completed session. After the close, today's completed session remains the latest full session. Weekends and configured exchange holidays roll back to the preceding session.
- NIFTY weekly options use the NSE Tuesday cycle.
- SENSEX weekly options use the BSE Thursday cycle.
- Stock futures OI and price analysis uses the selected stock's forthcoming monthly futures expiry: NSE stocks use the monthly Tuesday cycle; BSE stocks use the monthly Thursday cycle.
- If a scheduled expiry is an exchange holiday, the calendar rolls it back to the preceding session.
- The selected stock symbol must include its exchange prefix (for example `NSE:RELIANCE-EQ` or `BSE:...`) so the stock-futures exchange calendar is unambiguous.

Configure exchange holidays in the process environment as comma-separated ISO dates; update these when each exchange publishes its annual holiday list:

```powershell
$env:NSE_HOLIDAYS = "2026-01-26,2026-03-03,2026-03-26"
$env:BSE_HOLIDAYS = "2026-01-26,2026-03-03,2026-03-26"
```

The lists above are format examples only, not a complete official holiday calendar. The API reports how many dates are configured. **Do not use a calculated calendar date as proof that a contract is listed:** before using an expiry for analysis or trading, the live FYERS contract master must confirm the exact symbol and expiry. The current calendar integration exposes the date policy and computed dates; contract-master reconciliation remains a required next integration.

## Indicator roadmap — Bollinger Bands and range-breakout probability

Bollinger Bands are a priority indicator for the market-analysis engine and dashboard. The planned default configuration is a 20-period moving average with bands at 2 standard deviations, with timeframe and settings configurable. The analysis should expose:

- Middle, upper and lower bands, current price position, and the live band range.
- Band width and width change, including squeeze/contraction and expansion states.
- Price containment: the proportion of recent completed candles that stayed inside the bands, plus current consecutive in-band/out-of-band status.
- Breakout direction and strength: confirmed close above the upper band or below the lower band, distinguishing intrabar touches from candle-close confirmation.
- A calibrated probability estimate for the selected forecast/holding horizon: (1) price remains within the current BB range, (2) breaks above the upper band, or (3) breaks below the lower band. Show all three probabilities and ensure they sum to 100% when a valid estimate is available.
- Supporting evidence such as band width/squeeze, trend strength, momentum, volume and recent volatility; display the factors behind the estimate.

The probability model must be calibrated and validated against genuine historical FYERS market data for the same instrument and timeframe. It must not treat a simple Bollinger Band touch as a confirmed breakout, and must display **INSUFFICIENT_DATA / UNAVAILABLE** rather than fabricated probabilities when the sample or data quality is inadequate. Dashboard presentation should include a band-range chart, price position, colour-coded probability bars and a clear stay-in-range / upside-breakout / downside-breakout interpretation.

This is a roadmap requirement, not a claim that the probability model or live indicator has already been implemented.

## Indicator roadmap — Options and Futures buildup analysis

Options buildup and Futures buildup are priority indicators for the market-analysis engine and dashboard. They must be calculated from genuine, timestamp-aligned FYERS price and open-interest data for the correct instrument, expiry and contract. The analysis should classify the four standard price/OI combinations:

- **Long buildup:** price rising and open interest rising.
- **Short buildup:** price falling and open interest rising.
- **Short covering:** price rising and open interest falling.
- **Long unwinding:** price falling and open interest falling.

### Options buildup

- Analyse CE and PE contracts separately by strike and expiry, including ATM and relevant OTM/ITM strikes.
- Show price change, OI change (absolute and percentage), volume, and available IV/Greeks alongside each buildup classification.
- Provide strike-wise buildup summaries and aggregate call-side / put-side positioning, with expiry clearly identified.
- Highlight concentration and material changes in OI, while distinguishing fresh buildup from unwinding and avoiding conclusions based on OI alone.

### Futures buildup

- Analyse the selected stock's forthcoming monthly futures contract, using the exchange-specific expiry policy already documented in this repository.
- Show futures price change, OI change (absolute and percentage), volume, and buildup classification.
- Display stock-wise buildup strength and changes over the selected intraday interval and completed-session comparisons where reliable data exists.
- Keep futures price/OI interpretation separate from options positioning, then combine them in the overall market-bias explanation with transparent supporting evidence.

### Dashboard and data-quality requirements

Use colour-coded long buildup, short buildup, short covering and long unwinding labels, plus strike-wise/options and stock-wise/futures visual summaries. Show the selected instrument, exchange, expiry, timeframe, data timestamp and whether the feed is live or historical. Reject stale, missing, mismatched-expiry or unsynchronised price/OI observations; report **INSUFFICIENT_DATA / UNAVAILABLE** rather than guessing. Validate classifications against genuine FYERS data before using them in strategy signals. These are roadmap requirements and are not yet claims of implemented live analytics.
