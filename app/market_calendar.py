"""Exchange-aware Indian equity derivatives calendar helpers.

Post-September-2025 standard expiry cycles:
NSE NIFTY weekly and NSE stock monthly derivatives: Tuesday.
BSE SENSEX weekly and BSE stock monthly derivatives: Thursday.
Supply exchange holidays as comma-separated ISO dates in NSE_HOLIDAYS
and BSE_HOLIDAYS. FYERS contract-master expiry must be validated before
a contract is actually selected or traded.
"""
from __future__ import annotations
from calendar import monthrange
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

IST = ZoneInfo("Asia/Kolkata")
MARKET_OPEN = time(9, 15)


def _parse_holidays(raw: str) -> set[date]:
    result: set[date] = set()
    for token in (raw or "").split(","):
        token = token.strip()
        if token:
            try:
                result.add(date.fromisoformat(token))
            except ValueError as exc:
                raise ValueError(f"Invalid exchange holiday date {token!r}; use YYYY-MM-DD.") from exc
    return result


def _is_session(day: date, holidays: set[date]) -> bool:
    return day.weekday() < 5 and day not in holidays


def _previous_session(day: date, holidays: set[date]) -> date:
    while not _is_session(day, holidays):
        day -= timedelta(days=1)
    return day


def trading_date(now: datetime | None = None, holidays: set[date] | None = None) -> date:
    holidays = holidays or set()
    local = (now or datetime.now(IST)).astimezone(IST)
    today = local.date()
    if not _is_session(today, holidays):
        return _previous_session(today - timedelta(days=1), holidays)
    if local.time() < MARKET_OPEN:
        return _previous_session(today - timedelta(days=1), holidays)
    # During market hours use today; after close today is the latest completed session.
    return today


def market_session_open(now: datetime | None = None, symbol: str | None = None,
                       nse_holidays_raw: str = "", bse_holidays_raw: str = "") -> bool:
    """True only during the selected Indian exchange's regular cash session."""
    local = (now or datetime.now(IST)).astimezone(IST)
    exchange = (symbol or "").strip().upper().split(":", 1)[0]
    holidays = _parse_holidays(bse_holidays_raw if exchange == "BSE" else nse_holidays_raw)
    return (_is_session(local.date(), holidays)
            and MARKET_OPEN <= local.time() <= time(15, 30))


def _adjust_expiry(day: date, holidays: set[date]) -> date:
    return _previous_session(day, holidays)


def next_weekly_expiry(reference: date, weekday: int, holidays: set[date]) -> date:
    candidate = _adjust_expiry(reference + timedelta(days=(weekday - reference.weekday()) % 7), holidays)
    if candidate < reference:
        candidate = _adjust_expiry(candidate + timedelta(days=7), holidays)
    return candidate


def _last_weekday(year: int, month: int, weekday: int) -> date:
    last = date(year, month, monthrange(year, month)[1])
    return last - timedelta(days=(last.weekday() - weekday) % 7)


def next_monthly_expiry(reference: date, weekday: int, holidays: set[date]) -> date:
    year, month = reference.year, reference.month
    while True:
        candidate = _adjust_expiry(_last_weekday(year, month, weekday), holidays)
        if candidate >= reference:
            return candidate
        if month == 12:
            year, month = year + 1, 1
        else:
            month += 1


def build_market_calendar(now: datetime | None, symbol: str | None,
                          nse_holidays_raw: str = "", bse_holidays_raw: str = "") -> dict:
    nse_holidays = _parse_holidays(nse_holidays_raw)
    bse_holidays = _parse_holidays(bse_holidays_raw)
    exchange = None
    if symbol:
        prefix = symbol.strip().upper().split(":", 1)[0] if ":" in symbol else ""
        if prefix in {"NSE", "BSE"}:
            exchange = prefix
    # Trading date follows the selected stock's exchange calendar.
    session_holidays = bse_holidays if exchange == "BSE" else nse_holidays
    session_date = trading_date(now, session_holidays)
    result = {
        "timezone": "Asia/Kolkata",
        "trading_date": session_date.isoformat(),
        "trading_date_policy": "Current session during market hours; otherwise most recent completed session.",
        "market_open_ist": "09:15",
        "market_close_ist": "15:30",
        "nifty_weekly_expiry": next_weekly_expiry(session_date, 1, nse_holidays).isoformat(),
        "sensex_weekly_expiry": next_weekly_expiry(session_date, 3, bse_holidays).isoformat(),
        "stock_futures_monthly_expiry": None,
        "stock_exchange": exchange,
        "holiday_calendar": {
            "nse_dates_configured": len(nse_holidays),
            "bse_dates_configured": len(bse_holidays),
            "complete": bool(nse_holidays and bse_holidays),
        },
        "expiry_source": "Exchange weekday calendar; must be cross-checked against the live FYERS contract master before contract selection.",
    }
    if exchange == "NSE":
        result["stock_futures_monthly_expiry"] = next_monthly_expiry(session_date, 1, nse_holidays).isoformat()
    elif exchange == "BSE":
        result["stock_futures_monthly_expiry"] = next_monthly_expiry(session_date, 3, bse_holidays).isoformat()
    elif symbol:
        result["stock_futures_monthly_expiry"] = "UNAVAILABLE: stock symbol must include NSE: or BSE: prefix"
    return result
