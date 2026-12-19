"""Live NSE stock-derivatives universe sourced from the daily FYERS symbol master."""
import asyncio
import csv
import io
import time
from urllib.request import Request, urlopen

from fastapi import APIRouter, HTTPException

router = APIRouter()
_CACHE = {"at": 0.0, "symbols": []}
_CACHE_TTL_SECONDS = 3600
_INDEX_UNDERLYINGS = {
    "NIFTY", "NIFTY50", "NIFTYBANK", "BANKNIFTY", "FINNIFTY",
    "MIDCPNIFTY", "NIFTYMIDSELECT", "NIFTYNXT50", "SENSEX",
    "BANKEX", "INDIAVIX",
}


def _load_nse_stock_fno():
    request = Request(
        "https://public.fyers.in/sym_details/NSE_FO.csv",
        headers={"User-Agent": "AITradingBot/1.0"},
    )
    with urlopen(request, timeout=20) as response:
        raw = response.read().decode("utf-8-sig", errors="replace")
    symbols = set()
    for row in csv.reader(io.StringIO(raw)):
        if len(row) < 17:
            continue
        ticker = row[9].strip().upper()
        underlying = row[13].strip().upper()
        option_type = row[16].strip().upper()
        # A stock future row confirms an underlying is in NSE stock F&O.
        if (ticker.startswith("NSE:") and ticker.endswith("FUT")
                and option_type == "XX" and underlying
                and underlying not in _INDEX_UNDERLYINGS):
            symbols.add(underlying)
    if not symbols:
        raise ValueError("FYERS NSE_FO symbol master returned no stock futures.")
    return sorted(symbols)


@router.get("/api/universe/nse-stock-fo")
async def nse_stock_fo_universe():
    now = time.time()
    if _CACHE["symbols"] and now - _CACHE["at"] < _CACHE_TTL_SECONDS:
        return {"exchange": "NSE", "segment": "Equity Derivatives",
                "count": len(_CACHE["symbols"]), "symbols": _CACHE["symbols"],
                "source": "FYERS daily NSE_FO symbol master", "cached": True}
    try:
        symbols = await asyncio.to_thread(_load_nse_stock_fno)
        _CACHE.update(at=now, symbols=symbols)
        return {"exchange": "NSE", "segment": "Equity Derivatives",
                "count": len(symbols), "symbols": symbols,
                "source": "FYERS daily NSE_FO symbol master", "cached": False}
    except Exception as exc:
        raise HTTPException(
            status_code=503,
            detail=f"Could not load the current NSE stock F&O universe from FYERS: {exc}",
        )
