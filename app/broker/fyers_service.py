import asyncio
import time
from collections import deque
from urllib.parse import urlparse, parse_qs
from app.config import get_settings
from app.state import runtime, utcnow
from app.token_store import save_token

class RateGate:
    """Conservative shared FYERS REST request gate (process-local)."""
    def __init__(self):
        cfg = get_settings()
        self.per_second = max(1, int(cfg.fyers_requests_per_second))
        self.per_minute = max(1, cfg.fyers_requests_per_minute)
        self.events = deque()
        self.lock = asyncio.Lock()

    async def wait(self):
        async with self.lock:
            while True:
                now = time.monotonic()
                while self.events and now - self.events[0] >= 60:
                    self.events.popleft()
                recent = [t for t in self.events if now - t < 1]
                second_count = len(recent)
                if second_count < self.per_second and len(self.events) < self.per_minute:
                    self.events.append(now)
                    return
                delays = []
                if second_count >= self.per_second:
                    delays.append(1 - (now - recent[-self.per_second]))
                if len(self.events) >= self.per_minute:
                    delays.append(60 - (now - self.events[0]))
                await asyncio.sleep(max(0.05, min(delays or [0.2])))

rate_gate = RateGate()

class FyersService:
    def __init__(self):
        self.cfg = get_settings()
        self.client = None
        self.socket = None
        self._reconnect_task = None
        self._closing = False

    def configured(self):
        return bool(self.cfg.fyers_client_id and self.cfg.fyers_secret_key)

    def auth_url(self, state: str) -> str:
        from fyers_apiv3 import fyersModel
        session = fyersModel.SessionModel(
            client_id=self.cfg.fyers_client_id,
            secret_key=self.cfg.fyers_secret_key,
            redirect_uri=self.cfg.fyers_redirect_uri,
            response_type="code", grant_type="authorization_code", state=state)
        return session.generate_authcode()

    def decipher_redirect(self, redirect_url: str, expected_state: str) -> str:
        parsed = urlparse(redirect_url.strip())
        params = parse_qs(parsed.query)
        auth_code = (params.get("auth_code") or [None])[0]
        returned_state = (params.get("state") or [None])[0]
        if not auth_code or not returned_state:
            raise ValueError("Redirect URL must contain auth_code and state.")
        if not expected_state or returned_state != expected_state:
            raise ValueError("OAuth state validation failed.")
        return auth_code

    def exchange_code(self, auth_code: str):
        from fyers_apiv3 import fyersModel
        session = fyersModel.SessionModel(
            client_id=self.cfg.fyers_client_id,
            secret_key=self.cfg.fyers_secret_key,
            redirect_uri=self.cfg.fyers_redirect_uri,
            response_type="code", grant_type="authorization_code")
        session.set_token(auth_code)
        response = session.generate_token()
        if not isinstance(response, dict) or not response.get("access_token"):
            raise RuntimeError(f"FYERS token exchange failed: {response}")
        return response["access_token"]

    async def initialize(self, token: str):
        from fyers_apiv3 import fyersModel
        async with runtime.lock:
            save_token(token)
        self.client = fyersModel.FyersModel(
                client_id=self.cfg.fyers_client_id, token=token,
                log_path="", is_async=False)
        runtime.fyers = self.client
        runtime.authenticated = True
        runtime.last_error = None
        # Verify credentials before reporting connected.
        await self.profile()
        return True

    async def call(self, method: str, payload=None):
        if not self.client:
            raise RuntimeError("FYERS is not authenticated.")
        await rate_gate.wait()
        fn = getattr(self.client, method)
        return await asyncio.to_thread(fn, payload) if payload is not None else await asyncio.to_thread(fn)

    async def reference_price(self, symbol: str, now=None):
        """Resolve the authoritative stock price: live LTP in session, latest daily close otherwise."""
        from datetime import datetime, timedelta
        from zoneinfo import ZoneInfo
        from app.market_calendar import market_session_open
        cfg = get_settings()
        local_now = now or datetime.now(ZoneInfo("Asia/Kolkata"))
        is_open = market_session_open(local_now, symbol, cfg.nse_holidays, cfg.bse_holidays)

        if is_open:
            quote = runtime.quotes.get(symbol) or {}
            ltp = quote.get("ltp", quote.get("lp"))
            if ltp is not None:
                try:
                    value = float(ltp)
                    if value > 0:
                        return {"symbol": symbol, "price": value, "basis": "LTP",
                                "market_open": True, "source": "FYERS WebSocket",
                                "timestamp": quote.get("received_at")}
                except (TypeError, ValueError):
                    pass
            response = await self.call("quotes", {"symbols": symbol})
            rows = response.get("d", []) if isinstance(response, dict) else []
            for row in rows:
                data = row.get("v", {}) if isinstance(row, dict) else {}
                if row.get("n") == symbol or data.get("symbol") == symbol:
                    value = data.get("lp", data.get("ltp"))
                    try:
                        value = float(value)
                    except (TypeError, ValueError):
                        value = 0
                    if value > 0:
                        return {"symbol": symbol, "price": value, "basis": "LTP",
                                "market_open": True, "source": "FYERS quotes",
                                "timestamp": local_now.isoformat()}
            raise RuntimeError("Market is open, but a valid current FYERS LTP is unavailable.")

        end = local_now.date()
        start = end - timedelta(days=14)
        response = await self.call("history", {
            "symbol": symbol, "resolution": "D", "date_format": "1",
            "range_from": start.isoformat(), "range_to": end.isoformat(),
            "cont_flag": "1"
        })
        rows = response.get("candles", []) if isinstance(response, dict) and response.get("s") == "ok" else []
        if not rows:
            raise RuntimeError("Market is closed and FYERS did not return a valid daily close.")
        last = max(rows, key=lambda candle: int(candle[0]))
        try:
            close = float(last[4])
        except (TypeError, ValueError, IndexError):
            close = 0
        if close <= 0:
            raise RuntimeError("Latest completed FYERS daily candle has no valid closing price.")
        return {"symbol": symbol, "price": close, "basis": "LAST_CLOSE",
                "market_open": False, "source": "FYERS daily candle close",
                "candle_timestamp": int(last[0])}

    async def profile(self):
        result = await self.call("get_profile")
        if not isinstance(result, dict) or result.get("s") == "error":
            runtime.authenticated = False
            raise RuntimeError(f"FYERS profile verification failed: {result}")
        return result

    async def funds(self):
        return await self.call("funds")

    async def positions(self):
        return await self.call("positions")

    async def holdings(self):
        return await self.call("holdings")

    async def orderbook(self):
        return await self.call("orderbook")

    async def place_order(self, order_data: dict):
        # Sync endpoint returns the exchange order reference where available.
        return await self.call("place_order", order_data)

    async def cancel_order(self, order_id: str):
        return await self.call("cancel_order", {"id": order_id})

    async def start_data_socket(self, symbols: list[str] | None = None):
        if not self.client:
            raise RuntimeError("Authenticate with FYERS first.")
        from fyers_apiv3.FyersWebsocket import data_ws
        token = self.cfg.fyers_access_token
        # If token came from OAuth paste, caller supplies it via set_access_token.
        token = getattr(self, "access_token", None) or token
        if not token:
            raise RuntimeError("No access token available for WebSocket.")
        self._closing = False
        loop = asyncio.get_running_loop()
        def on_message(message):
            runtime.last_tick_at = utcnow()
            if isinstance(message, dict):
                symbol = message.get("symbol")
                if symbol:
                    runtime.quotes[symbol] = {**message, "received_at": runtime.last_tick_at}
            if not loop.is_closed():
                loop.call_soon_threadsafe(asyncio.create_task, self.broadcast({"type":"tick","data":message}))
        def on_error(message):
            runtime.last_error = str(message)
            runtime.connected = False
        def on_close(message):
            runtime.connected = False
            runtime.last_error = str(message)
        def on_open():
            runtime.connected = True
            runtime.last_error = None
            wanted = list(runtime.subscribed_symbols)
            if wanted:
                self.socket.subscribe(symbols=wanted, data_type="SymbolUpdate")
            self.socket.keep_running()
        self.socket = data_ws.FyersDataSocket(
            access_token=f"{self.cfg.fyers_client_id}:{token}",
            log_path="", litemode=False, write_to_file=False,
            reconnect=True, reconnect_retry=10, on_connect=on_open, on_close=on_close,
            on_error=on_error, on_message=on_message)
        runtime.data_socket = self.socket
        if symbols:
            runtime.subscribed_symbols.update(symbols)
        await asyncio.to_thread(self.socket.connect)

    async def subscribe(self, symbols: list[str]):
        runtime.subscribed_symbols.update(symbols)
        if runtime.connected and self.socket:
            await asyncio.to_thread(self.socket.subscribe, symbols=symbols, data_type="SymbolUpdate")

    async def broadcast(self, message: dict):
        dead = []
        for ws in list(runtime.clients):
            try:
                await ws.send_json(message)
            except Exception:
                dead.append(ws)
        for ws in dead:
            runtime.clients.discard(ws)

    def set_access_token(self, token: str):
        self.access_token = token

    async def disconnect(self):
        """Close FYERS streaming and clear this process's authenticated session."""
        self._closing = True
        if self.socket:
            try:
                await asyncio.to_thread(self.socket.close_connection)
            except Exception as exc:
                runtime.last_error = f"WebSocket close warning: {exc}"
        self.socket = None
        self.client = None
        self.access_token = None
        runtime.data_socket = None
        runtime.fyers = None
        runtime.connected = False
        runtime.authenticated = False
        runtime.last_tick_at = None
        runtime.subscribed_symbols.clear()
        runtime.quotes.clear()
        return True

    async def close(self):
        await self.disconnect()

fyers_service = FyersService()
