import unittest
from datetime import datetime
from zoneinfo import ZoneInfo
from app.market_calendar import build_market_calendar, trading_date

IST = ZoneInfo("Asia/Kolkata")


class MarketCalendarTests(unittest.TestCase):
    def test_weekend_uses_last_full_session(self):
        now = datetime(2026, 12, 19, 10, 0, tzinfo=IST)
        self.assertEqual(trading_date(now).isoformat(), "2026-12-18")

    def test_live_market_uses_today_and_nearest_weeklies(self):
        now = datetime(2026, 12, 22, 11, 0, tzinfo=IST)
        data = build_market_calendar(now, "NSE:RELIANCE-EQ")
        self.assertEqual(data["trading_date"], "2026-12-22")
        self.assertEqual(data["nifty_weekly_expiry"], "2026-12-22")
        self.assertEqual(data["sensex_weekly_expiry"], "2026-12-24")
        self.assertEqual(data["stock_futures_monthly_expiry"], "2026-12-29")

    def test_preopen_uses_previous_session_but_upcoming_expiry(self):
        now = datetime(2026, 12, 22, 8, 30, tzinfo=IST)
        data = build_market_calendar(now, "NSE:RELIANCE-EQ")
        self.assertEqual(data["trading_date"], "2026-12-21")
        self.assertEqual(data["nifty_weekly_expiry"], "2026-12-22")

    def test_bse_stock_uses_monthly_thursday_cycle(self):
        now = datetime(2026, 12, 19, 10, 0, tzinfo=IST)
        data = build_market_calendar(now, "BSE:500325")
        self.assertEqual(data["stock_futures_monthly_expiry"], "2026-12-31")

    def test_expiry_holiday_moves_to_previous_session(self):
        now = datetime(2026, 12, 28, 10, 0, tzinfo=IST)
        data = build_market_calendar(now, "NSE:RELIANCE-EQ", "2026-12-29", "")
        self.assertEqual(data["nifty_weekly_expiry"], "2026-12-28")
        self.assertEqual(data["stock_futures_monthly_expiry"], "2026-12-28")


if __name__ == "__main__":
    unittest.main()
