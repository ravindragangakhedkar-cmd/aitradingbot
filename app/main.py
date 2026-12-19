import asyncio, secrets, uuid
from contextlib import asynccontextmanager
from fastapi import FastAPI, HTTPException, Request, WebSocket, WebSocketDisconnect, Header
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel, Field
from app.config import get_settings
from app.database import init_db, save_evaluation, load_evaluation, get_order_request, reserve_order_request, finish_order_request
from app.state import runtime, utcnow
from app.broker.fyers_service import fyers_service
from app.market_calendar import build_market_calendar
from app.token_store import load_token, delete_token
import re

oauth_states: dict[str, float] = {}

@asynccontextmanager
async def lifespan(app: FastAPI):
    await init_db()
    token = get_settings().fyers_access_token or load_token()
    if token and fyers_service.configured():
        try:
            fyers_service.set_access_token(token)
            await fyers_service.initialize(token)
        except Exception as exc:
            runtime.last_error = f"Startup authentication check failed: {exc}"
    yield
    await fyers_service.close()

app = FastAPI(title="AI Trading Bot", version="0.1.0", lifespan=lifespan)
templates = Jinja2Templates(directory="app/templates")

class RedirectPayload(BaseModel):
    redirect_url: str = Field(min_length=10)
class EvaluatePayload(BaseModel):
    symbol: str
    strategy: str = "IRON_CONDOR"
    market_data: dict = Field(default_factory=dict)
    allow_boundary_relaxation: bool = True
class StreamRequest(BaseModel):
    symbols: list[str] = Field(default_factory=list)

class OrderPreview(BaseModel):
    symbol: str = Field(min_length=3, max_length=64)
    qty: int = Field(gt=0, le=100000)
    side: str
    order_type: int = Field(default=2, ge=1, le=4)
    product_type: str = "INTRADAY"
    limit_price: float = Field(default=0, ge=0)
    stop_price: float = Field(default=0, ge=0)
    disclosed_qty: int = Field(default=0, ge=0)
    validity: str = "DAY"
    confirm_live_order: bool = False
    idempotency_key: str = Field(min_length=8, max_length=64)

@app.get("/", response_class=HTMLResponse)
async def dashboard(request: Request):
    return templates.TemplateResponse(request=request, name="dashboard.html",
                                      context={"request": request, "strategy_page": ""})


STRATEGY_PAGES = {
    "iron-condor": "IRON_CONDOR",
    "credit-put-bull-spread": "CREDIT_PUT_BULL_SPREAD",
    "credit-call-bear-spread": "CREDIT_CALL_BEAR_SPREAD",
}


@app.get("/strategies/{strategy_slug}", response_class=HTMLResponse)
async def strategy_dashboard_page(request: Request, strategy_slug: str):
    strategy = STRATEGY_PAGES.get(strategy_slug)
    if not strategy:
        raise HTTPException(404, "Unknown option strategy page.")
    return templates.TemplateResponse(
        request=request, name="dashboard.html",
        context={"request": request, "strategy_page": strategy}
    )

@app.get("/api/health")
async def health():
    return {"status":"ok","authenticated":runtime.authenticated,
            "websocket_connected":runtime.connected,"last_tick_at":runtime.last_tick_at,
            "last_error":runtime.last_error,"evaluation_count":len(runtime.evaluations)}

@app.get("/api/fyers/status")
async def fyers_status():
    return {"configured":fyers_service.configured(),"authenticated":runtime.authenticated,
            "market_data_connected":runtime.connected,"last_tick_at":runtime.last_tick_at,
            "subscribed_symbols":sorted(runtime.subscribed_symbols),"last_error":runtime.last_error}

@app.post("/api/fyers/disconnect")
async def fyers_disconnect():
    # Close the market-data socket and clear the in-memory broker session.
    task = getattr(app.state, "fyers_stream_task", None)
    oauth_states.clear()
    await fyers_service.disconnect()
    if task and not task.done():
        task.cancel()
    app.state.fyers_stream_task = None
    try:
        delete_token()
    except Exception as exc:
        runtime.last_error = f"Logged out in memory, but stored token cleanup failed: {exc}"
        raise HTTPException(500, runtime.last_error)
    runtime.last_error = None
    return {"authenticated": False, "market_data_connected": False,
            "message": "FYERS session disconnected and locally stored token removed."}

@app.get("/auth/fyers/login")
async def fyers_login():
    if not fyers_service.configured():
        raise HTTPException(400,"Set FYERS_CLIENT_ID and FYERS_SECRET_KEY in environment.")
    state = secrets.token_urlsafe(32)
    oauth_states[state] = asyncio.get_running_loop().time()
    return {"authorization_url":fyers_service.auth_url(state),"state":state}

@app.post("/api/fyers/decipher")
async def decipher(payload: RedirectPayload):
    # State is one-time and created by /auth/fyers/login. Do not accept arbitrary state.
    from urllib.parse import urlparse, parse_qs
    params = parse_qs(urlparse(payload.redirect_url.strip()).query)
    state = (params.get("state") or [None])[0]
    if not state or state not in oauth_states:
        raise HTTPException(400,"Unknown, expired, or already-used OAuth state. Start a new login.")
    issued = oauth_states.pop(state)
    if asyncio.get_running_loop().time() - issued > 600:
        raise HTTPException(400,"OAuth state expired. Start a new login.")
    try:
        code = fyers_service.decipher_redirect(payload.redirect_url, state)
        token = await asyncio.to_thread(fyers_service.exchange_code, code)
        fyers_service.set_access_token(token)
        await fyers_service.initialize(token)
        return {"authenticated":True,"message":"FYERS authentication verified. Token is not returned."}
    except Exception as exc:
        runtime.last_error = str(exc)
        raise HTTPException(400,f"FYERS authentication failed: {exc}")


@app.post("/api/fyers/stream/start")
async def start_market_stream(payload: StreamRequest):
    if not runtime.authenticated:
        raise HTTPException(401, "Authenticate with FYERS before starting the market stream.")
    if runtime.connected:
        if payload.symbols:
            await fyers_service.subscribe(payload.symbols)
        return {"started": True, "already_running": True,
                "subscribed_symbols": sorted(runtime.subscribed_symbols)}
    if payload.symbols:
        runtime.subscribed_symbols.update(payload.symbols)
    # Run the SDK's blocking socket loop outside the request handler.
    task = getattr(app.state, "fyers_stream_task", None)
    if task is None or task.done():
        app.state.fyers_stream_task = asyncio.create_task(
            fyers_service.start_data_socket(payload.symbols or None))
    return {"started": True, "status": "CONNECTING",
            "subscribed_symbols": sorted(runtime.subscribed_symbols)}

@app.post("/api/fyers/stream/subscribe")
async def subscribe_market_symbols(payload: StreamRequest):
    if not payload.symbols:
        raise HTTPException(422, "Provide at least one FYERS symbol.")
    try:
        await fyers_service.subscribe(payload.symbols)
        return {"subscribed": sorted(runtime.subscribed_symbols),
                "websocket_connected": runtime.connected}
    except Exception as exc:
        raise HTTPException(503, str(exc))

@app.get("/api/funds")
async def funds():
    try: return await fyers_service.funds()
    except Exception as exc: raise HTTPException(503,str(exc))
@app.get("/api/positions")
async def positions():
    try: return await fyers_service.positions()
    except Exception as exc: raise HTTPException(503,str(exc))

@app.get("/api/holdings")
async def holdings():
    try: return await fyers_service.holdings()
    except Exception as exc: raise HTTPException(503,str(exc))
@app.get("/api/orders")
async def orders():
    try: return await fyers_service.orderbook()
    except Exception as exc: raise HTTPException(503,str(exc))

@app.post("/api/orders/preview")
async def order_preview(order: OrderPreview):
    if order.side.upper() not in {"BUY","SELL"}:
        raise HTTPException(422,"side must be BUY or SELL")
    return {"preview":order.model_dump(exclude={"confirm_live_order"}),
            "live_orders_enabled":get_settings().live_orders_enabled,
            "execution":"Preview only. No broker request has been sent."}

@app.post("/api/orders/execute")
async def order_execute(order: OrderPreview, x_trade_approval: str = Header(default="")):
    cfg = get_settings()
    if not cfg.trading_api_key or not secrets.compare_digest(x_trade_approval, cfg.trading_api_key):
        raise HTTPException(401,"Missing or invalid X-Trade-Approval header.")
    if not cfg.live_orders_enabled:
        raise HTTPException(403,"Live orders are disabled. Set LIVE_ORDERS_ENABLED=true only after activating a FYERS trading app and whitelisting this server's static IP.")
    if not runtime.authenticated:
        raise HTTPException(401,"FYERS session is not authenticated.")
    if not order.confirm_live_order:
        raise HTTPException(400,"Explicit per-order confirmation is required.")
    side = order.side.upper()
    product = order.product_type.upper()
    if side not in {"BUY","SELL"}:
        raise HTTPException(422,"side must be BUY or SELL.")
    if product not in {"INTRADAY","CNC","MARGIN","MTF"}:
        raise HTTPException(422,"Unsupported FYERS product_type.")
    if order.validity.upper() not in {"DAY","IOC"}:
        raise HTTPException(422,"validity must be DAY or IOC.")
    if order.order_type in {1,4} and order.limit_price <= 0:
        raise HTTPException(422,"Limit price is required for limit/stop-limit orders.")
    if order.order_type in {3,4} and order.stop_price <= 0:
        raise HTTPException(422,"Stop price is required for stop/stop-limit orders.")
    # Never permit an unhedged single-leg short option order.
    opt_symbol = bool(re.search(r"(?:CE|PE)(?:-?\d+)?$", order.symbol.upper()))
    if opt_symbol and side == "SELL":
        raise HTTPException(403,"Single-leg option SELL is blocked. Use a validated multi-leg order with protective hedge legs; naked option selling is prohibited.")
    payload = {
        "symbol": order.symbol.upper(), "qty": order.qty,
        "type": order.order_type, "side": 1 if side == "BUY" else -1,
        "productType": product, "limitPrice": order.limit_price,
        "stopPrice": order.stop_price, "validity": order.validity.upper(),
        "disclosedQty": order.disclosed_qty, "offlineOrder": False,
        "orderTag": "AITB-" + order.idempotency_key[:10]
    }
    prior = await get_order_request(order.idempotency_key)
    if prior:
        raise HTTPException(409,{"message":"This idempotency key has already been used. Do not resubmit; inspect order book before retrying.","prior":prior})
    reserved = await reserve_order_request(order.idempotency_key,payload)
    if not reserved:
        raise HTTPException(409,"Duplicate order request blocked.")
    try:
        response = await fyers_service.place_order(payload)
        if not isinstance(response,dict):
            await finish_order_request(order.idempotency_key,"UNKNOWN",{"raw":str(response)})
            raise HTTPException(502,"Unrecognized FYERS response. Check order book; do not retry blindly.")
        success = response.get("s") == "ok" or bool(response.get("id"))
        await finish_order_request(order.idempotency_key,"ACKNOWLEDGED" if success else "REJECTED",response)
        if not success:
            raise HTTPException(502,{"message":"FYERS rejected the order.","broker_response":response})
        return {"submitted":True,"status":"ACKNOWLEDGED","broker_response":response,
                "note":"Acknowledgement is not proof of execution. Verify order/trade book."}
    except HTTPException:
        raise
    except Exception as exc:
        # Ambiguous network failures are deliberately not retried to avoid duplicate orders.
        await finish_order_request(order.idempotency_key,"UNKNOWN",{"error":str(exc)})
        raise HTTPException(502,"Order outcome is unknown. Check FYERS order book before any retry.")


@app.post("/api/orders/cancel/{order_id}")
async def cancel_order(order_id: str, x_trade_approval: str = Header(default="")):
    if not runtime.authenticated:
        raise HTTPException(401,"FYERS session is not authenticated.")
    cfg = get_settings()
    if not cfg.trading_api_key or not secrets.compare_digest(x_trade_approval, cfg.trading_api_key):
        raise HTTPException(401,"Missing or invalid X-Trade-Approval header.")
    if not cfg.live_orders_enabled:
        raise HTTPException(403,"Live order management is disabled.")
    try:
        return await fyers_service.cancel_order(order_id)
    except Exception as exc:
        raise HTTPException(502,f"FYERS cancellation request failed: {exc}")

@app.get("/api/algo/status")
async def algo_status():
    return {"live_order_api_enabled":get_settings().live_orders_enabled,
            "fyers_authenticated":runtime.authenticated,
            "strategy_auto_execution_enabled":False,
            "strategy_engine_ready":False,
            "reason":"The current condition endpoint is a scaffold and does not yet produce validated strategy signals. Automatic strategy execution remains locked until quantitative evaluation, hedge construction, risk limits and order monitoring are implemented."}

@app.get("/api/charts/ohlc")
async def chart_ohlc(symbol: str, days: int = 60):
    """Return one-hour candles plus previous-week pivots and a recent swing Fibonacci ladder."""
    from datetime import date, timedelta
    if not symbol or not (symbol.startswith("NSE:") or symbol.startswith("BSE:")):
        raise HTTPException(422, "Use a fully qualified NSE: or BSE: FYERS symbol.")
    if not runtime.authenticated:
        raise HTTPException(401, "Authenticate with FYERS to load chart candles.")
    days = max(10, min(int(days), 180))
    end = date.today()
    start = end - timedelta(days=days)
    payload = {"symbol": symbol, "resolution": "60", "date_format": "1",
               "range_from": start.isoformat(), "range_to": end.isoformat(),
               "cont_flag": "1"}
    try:
        response = await fyers_service.call("history", payload)
    except Exception as exc:
        raise HTTPException(503, f"FYERS one-hour history request failed: {exc}")
    if not isinstance(response, dict) or response.get("s") != "ok":
        raise HTTPException(503, f"FYERS did not return valid one-hour candles: {response}")
    raw = response.get("candles") or []
    if len(raw) < 10:
        raise HTTPException(503, "Insufficient one-hour candle history to calculate swing Fibonacci levels.")
    candles = [{"time": int(c[0]), "open": float(c[1]), "high": float(c[2]),
                "low": float(c[3]), "close": float(c[4]), "volume": float(c[5]) if len(c)>5 else 0}
               for c in raw if len(c) >= 5]
    # Derive prior completed calendar week from returned hourly candles.
    from datetime import datetime, timezone
    weekly = {}
    for c in candles:
        dt = datetime.fromtimestamp(c["time"], timezone.utc).date()
        key = dt.isocalendar()[:2]
        bucket = weekly.setdefault(key, {"high": c["high"], "low": c["low"], "close": c["close"]})
        bucket["high"] = max(bucket["high"], c["high"])
        bucket["low"] = min(bucket["low"], c["low"])
        bucket["close"] = c["close"]
    keys = sorted(weekly)
    if len(keys) < 2:
        raise HTTPException(503, "Insufficient completed weekly history for weekly pivot calculations.")
    prev = weekly[keys[-2]]
    pp = (prev["high"] + prev["low"] + prev["close"]) / 3
    pivots = {"PP": pp, "R1": 2*pp-prev["low"], "R2": pp+(prev["high"]-prev["low"]),
              "R3": prev["high"]+2*(pp-prev["low"]), "S1": 2*pp-prev["high"],
              "S2": pp-(prev["high"]-prev["low"]), "S3": prev["low"]-2*(prev["high"]-pp)}
    # Use the most recent five completed trading sessions' hourly range as the swing.
    recent = candles[-35:]
    hi = max(recent, key=lambda c:c["high"])
    lo = min(recent, key=lambda c:c["low"])
    up_swing = hi["time"] > lo["time"]
    low_price, high_price = sorted([lo["low"], hi["high"]])
    span = high_price-low_price
    fib_ratios = [0.0, 0.2, 0.38, 0.5, 0.786, 1.0]
    fib = {}
    for ratio in fib_ratios:
        value = low_price + span*ratio if up_swing else high_price-span*ratio
        fib[f"{ratio*100:g}%"] = value
    return {"symbol": symbol, "timeframe": "1h", "candles": candles,
            "weekly_pivots": pivots, "pivot_basis": "previous completed ISO week",
            "fib_levels": fib, "swing": {"direction": "low-to-high" if up_swing else "high-to-low",
            "low": low_price, "high": high_price, "method": "extreme hourly high/low in latest 35 candles"}}


@app.get("/api/market/calendar")
async def market_calendar(symbol: str | None = None):
    cfg = get_settings()
    try:
        return build_market_calendar(None, symbol, cfg.nse_holidays, cfg.bse_holidays)
    except ValueError as exc:
        raise HTTPException(422, str(exc))


@app.post("/api/conditions/evaluate")
async def evaluate(payload: EvaluatePayload):
    # Fail closed until timestamped FYERS data adapters and calculations are connected.
    evaluation_id = str(uuid.uuid4())
    strategy = payload.strategy.upper()
    if strategy == "CREDIT_PUT_BULL_SPREAD":
        rules = [
            ("NIFTY Supertrend (14,3,3)", "NIFTY Supertrend must be green / bullish."),
            ("Stock Supertrend (14,3,3)", "Selected stock Supertrend must be green / bullish."),
            ("EMA 20 vs EMA 50", "Stock EMA(20) must be greater than EMA(50)."),
            ("HV(10) vs HV(30)", "Stock HV(10) must be greater than HV(30)."),
            ("Implied volatility", "IV must be range-bound or declining slightly; quantify against recent aligned IV observations."),
            ("ATR(5) vs ATR(20)", "ATR(5) must exceed ATR(20) and be trending upward."),
            ("Resistance retracement", "Price must not be retracing heavily from the overhead resistance zone."),
            ("Cash-market volume", "Recent cash-market volume must support the upward price move versus comparable prior sessions."),
            ("Weekly and daily RSI(14)", "Both weekly and daily RSI(14) must be between 40 and 60 inclusive."),
            ("ADX(14)", "ADX(14) must be greater than 22 and confirm a directional trend."),
            ("Stock futures buildup", "Futures must show long buildup (price↑, OI↑) or short covering (price↑, OI↓)."),
            ("Support distance and price structure", "Price must be trading materially above support and moving upward."),
            ("Put credit spread strikes and hedge", "Suggest a short put and a lower-strike long put only after validated option-chain liquidity, bid/ask, expiry and risk data are available."),
            ("3-day stock PCR trend", "The selected stock's PCR must rise across the last three completed trading sessions using consistent, matched-expiry OI data.")
        ]
    elif strategy == "CREDIT_CALL_BEAR_SPREAD":
        rules = [
            ("NIFTY Supertrend (14,3,3)", "NIFTY Supertrend must be red / bearish."),
            ("Stock Supertrend (14,3,3)", "Selected stock Supertrend must be red / bearish."),
            ("EMA 20 vs EMA 50", "Stock EMA(20) must be less than EMA(50)."),
            ("HV(10) vs HV(30)", "Stock HV(10) must be greater than HV(30)."),
            ("Implied volatility", "IV must be range-bound or rising slightly; quantify against recent aligned IV observations."),
            ("ATR(5) vs ATR(20)", "ATR(5) must exceed ATR(20) and be trending upward."),
            ("Support bounce / reversal check", "Price must not be bouncing heavily from support; any bounce must not constitute a confirmed bullish reversal."),
            ("Cash-market volume", "Recent cash-market volume must support the downward price move versus comparable prior sessions."),
            ("Weekly and daily RSI(14)", "Both weekly and daily RSI(14) must be between 20 and 40 inclusive."),
            ("ADX(14)", "ADX(14) must be greater than 22 and confirm a directional trend."),
            ("Stock futures buildup", "Futures must show short buildup (price↓, OI↑) or long unwinding (price↓, OI↓)."),
            ("Resistance distance and price structure", "Price must be materially below resistance and moving downward."),
            ("Call credit spread strikes and hedge", "Suggest a short call and a higher-strike long call only after validated option-chain liquidity, bid/ask, expiry and risk data are available."),
            ("3-day stock PCR trend", "The selected stock's PCR must fall across the last three completed trading sessions using consistent, matched-expiry OI data.")
        ]
    else:
        rules = [
            (name, "Iron Condor condition requires validated, timestamp-aligned FYERS data.")
            for name in ["NIFTY range-bound regime", "Stock IV vs HV(10)", "HV(10) vs HV(30)",
                         "IV and HV trend", "ATR compression", "Cash-market volume",
                         "Call writing above ATM", "Put writing below ATM", "Options buildup",
                         "Futures buildup", "IV Rank", "IV Percentile", "ADX(14)", "RSI(14)"]
        ]
    soft_boundary_guidance = {
        "EMA 20 vs EMA 50": "Allow a gap of up to 0.3% on the wrong side only if the fast EMA is moving in the required direction and price structure confirms the trend.",
        "HV(10) vs HV(30)": "Allow HV10 up to 5% below HV30 only when volatility is expanding and other directional gates pass.",
        "ATR(5) vs ATR(20)": "Allow ATR5 up to 5% below ATR20 only when ATR5 is rising on consecutive observations.",
        "Weekly and daily RSI(14)": "Bull spread: allow 38–62. Bear spread: allow 18–42. Both timeframes must still confirm the intended directional bias.",
        "ADX(14)": "Allow ADX 20–22 only when ADX is rising and directional movement confirms the strategy bias.",
        "3-day stock PCR trend": "Allow one near-flat daily step (absolute change within 2%) only if the overall three-session PCR trend moves in the required direction and there is no material counter-move.",
        "Implied volatility": "Allow a very small move against the preferred IV direction (up to 2% relative over the comparison window) only if IV remains range-bound and liquidity is sound.",
        "Cash-market volume": "Allow volume up to 10% below the comparison average only if price/volume direction and futures buildup independently confirm the move.",
        "Resistance retracement": "Allow a shallow pullback within 1% of the recent swing high only if support holds and price resumes upward.",
        "Support bounce / reversal check": "Allow a shallow bounce within 1% of recent support only if bearish structure and resistance remain intact; a confirmed reversal is a hard fail.",
        "Support distance and price structure": "Allow a modest support-distance shortfall (up to 0.5% of price) only if support is intact and price is rising.",
        "Resistance distance and price structure": "Allow a modest resistance-distance shortfall (up to 0.5% of price) only if resistance holds and price is falling.",
        "Stock futures buildup": "No relaxation: futures price must move in the strategy direction and OI must confirm the specified buildup/unwinding category.",
        "NIFTY Supertrend (14,3,3)": "No relaxation: NIFTY Supertrend colour must confirm the strategy direction.",
        "Stock Supertrend (14,3,3)": "No relaxation: stock Supertrend colour must confirm the strategy direction.",
        "Put credit spread strikes and hedge": "No relaxation: a valid lower-strike protective put, matched expiry, executable quotes and defined max loss are mandatory.",
        "Call credit spread strikes and hedge": "No relaxation: a valid higher-strike protective call, matched expiry, executable quotes and defined max loss are mandatory."
    }
    conditions = [{
        "name": name, "current": None, "previous": None, "delta": None,
        "direction": "UNAVAILABLE", "rule": rule, "status": "UNAVAILABLE",
        "matched": None, "result": "NOT VERIFIED",
        "relaxation_allowed": bool(payload.allow_boundary_relaxation and name in soft_boundary_guidance),
        "relaxation_policy": soft_boundary_guidance.get(name, "No boundary relaxation. This condition is a hard gate or has no approved tolerance."),
        "relaxed": False, "relaxation_reason": None,
        "reason": "No validated FYERS data adapter/calculation is connected for this condition; missing data cannot be relaxed or counted as a pass."
    } for name, rule in rules]
    cfg = get_settings()
    market_calendar = build_market_calendar(None, payload.symbol, cfg.nse_holidays, cfg.bse_holidays)
    reference_price = None
    reference_price_error = None
    try:
        reference_price = await fyers_service.reference_price(payload.symbol)
    except Exception as exc:
        reference_price_error = str(exc)
    option_name = "Bull Put Credit Spread" if strategy == "CREDIT_PUT_BULL_SPREAD" else "Bear Call Credit Spread" if strategy == "CREDIT_CALL_BEAR_SPREAD" else None
    item = {
        "id": evaluation_id, "symbol": payload.symbol.upper(), "strategy": strategy,
        "status": "INSUFFICIENT_DATA", "market_calendar": market_calendar,
        "reference_price": reference_price, "reference_price_error": reference_price_error,
        "conditions": conditions,
        "support_resistance": {"support": "UNAVAILABLE", "resistance": "UNAVAILABLE"},
        "directional_bias": "UNAVAILABLE", "data_timestamp": None,
        "option_structure": {
            "strategy": option_name,
            "short_leg": "UNAVAILABLE", "protective_hedge": "UNAVAILABLE",
            "net_credit": "UNAVAILABLE", "max_profit": "UNAVAILABLE",
            "max_loss": "UNAVAILABLE",
            "reason": "Live, expiry-matched option-chain bid/ask and contract data are not connected. No strikes or prices will be guessed."
        } if option_name else None,
        "boundary_relaxation": {
            "enabled": payload.allow_boundary_relaxation,
            "policy": "Only explicitly listed soft numerical conditions may use narrow boundary tolerances. Every relaxed condition must be labelled RELAXED and named in relaxed_conditions.",
            "relaxed_conditions": [],
            "hard_gates": ["NIFTY and stock Supertrend direction", "valid timestamped data", "futures price/OI direction", "protective option hedge", "valid expiry and executable option quotes"]
        },
        "relaxed_conditions": [],
        "reason": "Evaluation is fail-closed. Validated FYERS observations and calculations are not connected. Every condition remains NOT VERIFIED until measured data is available; no boundary exception can be applied to missing data.",
        "order_authorized": False, "updated_at": utcnow()
    }
    runtime.evaluations[evaluation_id] = item
    await save_evaluation(item)
    return item

@app.get("/api/conditions/status/{evaluation_id}")
async def evaluation_status(evaluation_id: str):
    item = runtime.evaluations.get(evaluation_id) or await load_evaluation(evaluation_id)
    if not item: raise HTTPException(404,"Evaluation not found")
    return item

@app.websocket("/ws/engine")
async def engine_ws(ws: WebSocket):
    await ws.accept()
    runtime.clients.add(ws)
    try:
        await ws.send_json({"type":"status","data":{"authenticated":runtime.authenticated,"websocket_connected":runtime.connected}})
        while True: await ws.receive_text()
    except WebSocketDisconnect:
        runtime.clients.discard(ws)

from app.universe import router as universe_router
app.include_router(universe_router)
