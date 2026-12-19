"""Trading Sessions: the clock (daylight saving both sides of the world), the known rules, the
measured profile and "is it moving as usual", all on made-up bars, no broker and no database."""
import json
import sys
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "backend"))

import sessions_engine as E  # noqa: E402
import trading_sessions as ts  # noqa: E402

UTC = timezone.utc


def at(s):
    return datetime.fromisoformat(s).replace(tzinfo=UTC)


class Clock(unittest.TestCase):
    def test_london_opens_at_eight_london_time_all_year(self):
        self.assertNotIn("London", E.buckets_at(at("2026-01-14T07:10")))     # 07:10 GMT: shut
        self.assertIn("London", E.buckets_at(at("2026-07-15T07:10")))        # 08:10 BST: open

    def test_new_york_and_the_overlap_follow_new_york_time(self):
        self.assertIn("London-New York overlap", E.buckets_at(at("2026-01-14T13:30")))   # 08:30 EST
        self.assertNotIn("New York", E.buckets_at(at("2026-01-14T12:30")))               # 07:30 EST
        self.assertIn("New York", E.buckets_at(at("2026-07-15T12:30")))                  # 08:30 EDT
        self.assertEqual(E.headline(at("2026-01-14T14:00")), "London-New York overlap")

    def test_tokyo_london_handover(self):
        c = E.clock(at("2026-01-14T08:30"))
        self.assertEqual(c["session"], "Tokyo-London overlap")
        london = next(o for o in c["open"] if o["name"] == "London")
        self.assertEqual(london["phase"], "first hour")
        self.assertEqual(london["opened_minutes_ago"], 30)

    def test_the_weekend_is_crypto_only(self):
        c = E.clock(at("2026-12-19T12:00"))                                  # Saturday
        self.assertFalse(c["fx_open"])
        self.assertEqual(c["session"], "Weekend")
        self.assertIn("crypto", c["label"])
        self.assertEqual(c["next"][0]["name"], "Sydney")
        self.assertEqual(c["next"][0]["at"], "2026-12-20T22:00:00+00:00")   # Sunday 17:00 New York

    def test_sydney_monday_starts_when_the_fx_week_opens(self):
        self.assertEqual(E.buckets_at(at("2026-12-20T21:00")), ["Weekend"])  # 16:00 New York Sunday
        w = E.window("Sydney", at("2026-12-20T22:30"))                       # 09:30 Sydney Monday
        self.assertEqual(w[0], at("2026-12-20T22:00"))

    def test_friday_close(self):
        self.assertTrue(E.fx_open(at("2026-12-18T21:59")))                   # 16:59 New York
        self.assertFalse(E.fx_open(at("2026-12-18T22:00")))
        self.assertEqual(E.rollover(at("2026-12-18T20:00"))["what"], "the FX week closes")

    def test_session_words(self):
        for words, want in (("london", "London"), ("Asia", "Tokyo"), ("NY session", "New York"),
                            ("the overlap", "London-New York overlap"), ("tokyo london", "Tokyo-London overlap"),
                            ("", "now"), ("weekend", "Weekend"), ("all", "all"), ("mars", None)):
            self.assertEqual(E.parse_session(words), want, words)

    def test_tokyo_lunch_and_the_us_cash_open(self):
        self.assertEqual(E.exchange_state("TOKYO", at("2026-12-17T03:10"))["state"], "lunch")   # 12:10 JST
        ny = E.exchange_state("NYSE", at("2026-12-17T14:35"))                                  # 09:35 EST
        self.assertEqual((ny["state"], ny["opened_minutes_ago"]), ("open", 5))

    def test_the_schedule_holds_sessions_exchanges_and_releases(self):
        items = E.schedule(at("2026-12-16T00:00"), 24)                       # a Wednesday
        whats = [i["what"] for i in items]
        for w in ("London opens", "New York Stock Exchange opens", "EIA crude inventories",
                  "London-New York overlap begins", "London 4pm FX fix (WM/Reuters)"):
            self.assertIn(w, whats)
        self.assertEqual(items, sorted(items, key=lambda i: i["at"]))


class Known(unittest.TestCase):
    def test_every_class(self):
        self.assertIn("London-New York overlap", E.known("EURUSDm")["usually_busiest"])
        self.assertEqual(E.known("USDJPY")["home_sessions"], ["Tokyo", "New York"])
        self.assertEqual(E.known("AUDJPY")["home_sessions"], ["Sydney", "Tokyo"])
        us30 = E.known("US30m")
        self.assertEqual((us30["class"], us30["exchange"]), ("indices", "New York Stock Exchange"))
        self.assertTrue(us30["cash_session"].startswith("09:30 to 16:00"))
        self.assertEqual(E.known("XAUUSDm")["class"], "metals")
        self.assertIn("every hour of every day", E.known("BTCUSDm")["trades"])
        self.assertIn("London", E.known("UKOIL")["home_sessions"])
        self.assertIn("Thursday", E.known("XNGUSD")["scheduled"][0])
        self.assertIn("lunch", E.known("JP225")["usually_quiet"])
        self.assertIn("note", E.known("FOOBAR"))

    def test_classes(self):
        for sym, cls in (("EURUSD", "fx"), ("USDZARm", "fx"), ("XAGUSD", "metals"), ("XNGUSD", "energy"),
                         ("USOILm", "energy"), ("DE40m", "indices"), ("USDX", "indices"), ("SOLUSD", "crypto"),
                         ("AAPL", None)):
            self.assertEqual(E.classify(sym), cls, sym)
        self.assertEqual(E.classify("AAPL", "Stocks"), "stocks")

    def test_known_rows_for_the_page(self):
        rows = ts.known_rows(E.known("XAUUSD"))
        self.assertEqual(rows[0]["what"], "Trades")
        self.assertTrue(all(isinstance(r["detail"], str) for r in rows))


def bars(days=25, start="2026-11-16T00:00", big=3.0, quiet=1.0, price=100.0, today=None):
    """Hourly bars on weekdays: range `big` in the London-only hours (09-12 UTC in winter),
    `quiet` otherwise. Price stays put, so a session's range is its biggest bar."""
    out, t = [], at(start)
    end = t + timedelta(days=days)
    while t < end:
        if E.fx_open(t):
            tr = big if 9 <= t.hour < 13 else quiet
            out.append({"t": int(t.timestamp() * 1000), "o": price, "h": price + tr / 2, "l": price - tr / 2, "c": price})
        t += timedelta(hours=1)
    return out


class Proven(unittest.TestCase):
    def test_the_busy_session_is_found(self):
        p = E.profile(bars())
        self.assertEqual(p["busiest_session"], "London")
        self.assertGreater(p["sessions"]["London"]["activity"], 1.3)
        self.assertLess(p["sessions"]["Sydney"]["activity"], 1.0)
        self.assertEqual(p["sessions"]["London"]["usual_range_after_hours"][:3], [1.0, 3.0, 3.0])
        self.assertEqual(set(p["busiest_hours_utc"]), {9, 10, 11, 12})

    def test_too_little_history_says_nothing(self):
        self.assertIsNone(E.profile(bars(days=1)))

    def test_moving_more_than_usual_so_far(self):
        p = E.profile(bars())
        now = at("2026-12-16T11:30")
        today = [b for b in bars(days=1, start="2026-12-16T00:00", big=6.0) if b["t"] <= now.timestamp() * 1000]
        st = E.now_state(today, p, now)
        london = next(s for s in st["sessions_now"] if s["session"] == "London")
        self.assertAlmostEqual(london["so_far_vs_usual"], 2.0, places=1)
        self.assertEqual(london["verdict"], "much busier than usual")
        self.assertEqual(london["its_rank_among_sessions"], 1)

    def test_a_shut_market_is_not_called_quiet(self):
        p = E.profile(bars())
        st = E.now_state(bars(days=2, start="2026-12-01T00:00"), p, at("2026-12-16T11:30"))
        self.assertIn("not trading", st["market"])

    def test_the_broker_clock_offset_is_read_from_the_forming_hour(self):
        hour = int(time.time() // 3600) * 3600
        self.assertEqual(ts.detect_offset([{"t": hour * 1000}]), 0)
        self.assertEqual(ts.detect_offset([{"t": (hour + 2 * 3600) * 1000}]), 2)
        self.assertIsNone(ts.detect_offset([{"t": (hour - 30 * 3600) * 1000}]))


class Ahead(unittest.TestCase):
    """Chosen by the hours ahead, not the hours just gone: USDJPY was picked on a busy hour it
    was leaving."""

    def setUp(self):
        self.p = E.profile(bars())             # busy 09-12 UTC on weekdays, quiet otherwise

    def test_leaving_the_busy_hours_reads_quieter_than_heading_into_them(self):
        into = E.ahead(self.p, at("2026-12-16T07:30"), 4)
        leaving = E.ahead(self.p, at("2026-12-16T12:30"), 4)
        self.assertGreater(into["usual_ahead"], 1.5 * leaving["usual_ahead"])
        self.assertEqual(into["trend"], "picking up")
        self.assertEqual(leaving["trend"], "fading")

    def test_an_ordinary_busy_open_is_an_ordinary_day(self):
        now = at("2026-12-16T11:30")
        same = [b for b in bars(days=1, start="2026-12-16T00:00") if b["t"] <= now.timestamp() * 1000]
        self.assertAlmostEqual(E.pace(same, self.p, now)["vs_usual_same_hours"], 1.0, places=1)

    def test_today_running_hot_lifts_the_usual_halfway(self):
        now = at("2026-12-16T12:30")                  # its last three closed hours were all London
        hot = [b for b in bars(days=1, start="2026-12-16T00:00", big=6.0) if b["t"] <= now.timestamp() * 1000]
        today = E.pace(hot, self.p, now)
        self.assertAlmostEqual(today["vs_usual_same_hours"], 2.0, places=1)
        a = E.ahead(self.p, now, 4, today=today)
        self.assertAlmostEqual(a["expected_ahead"], round(a["usual_ahead"] * 1.5, 2), places=1)

    def test_shut_hours_bring_nothing_except_for_coins(self):
        fri = at("2026-12-18T20:00")                                         # FX shuts 22:00 UTC
        self.assertEqual(E.ahead(self.p, fri, 4)["shut_hours"], 2)
        self.assertEqual(E.ahead(self.p, fri, 4, always_open=True)["shut_hours"], 0)


class Ranking(unittest.TestCase):
    def setUp(self):
        for d in (ts._prof, ts._recent, ts._brief, ts._offset):
            d.clear()

    def fake_read(self, symbol, count, account=None):
        big = {"GBPUSD": 4.0, "EURUSD": 3.0}.get(symbol, 1.2)
        return symbol + "m", "123", bars(big=big)[-count:]

    def test_instruments_rank_by_their_usual_activity_in_the_session(self):
        with mock.patch.object(ts, "_read", side_effect=self.fake_read), \
                mock.patch.object(ts, "_db_get", return_value=None), mock.patch.object(ts, "_db_put"):
            got = ts.instruments(None, "EURUSD,BTCUSD,GBPUSD", "London", "123")
        self.assertEqual([r["symbol"] for r in got["rows"]], ["GBPUSDm", "EURUSDm", "BTCUSDm"])
        self.assertEqual(got["session"], "London")
        self.assertEqual(got["expected_movers"][:2], ["GBPUSDm", "EURUSDm"])

    def test_what_has_no_time_is_measured_behind_the_request(self):
        with mock.patch.object(ts, "_read", side_effect=self.fake_read), \
                mock.patch.object(ts, "_db_get", return_value=None), mock.patch.object(ts, "_db_put"), \
                mock.patch.object(ts, "_fill_later") as later:
            got = ts.instruments(None, "EURUSD,GBPUSD", "London", "123", budget=-1)
        self.assertEqual(got["still_measuring"], ["EURUSD", "GBPUSD"])
        later.assert_called_once()

    def test_a_desk_gets_a_compact_brief(self):
        with mock.patch.object(ts, "_read", side_effect=self.fake_read), \
                mock.patch.object(ts, "_db_get", return_value=None), mock.patch.object(ts, "_db_put"):
            b = ts.desk_brief(None, "123", ["EURUSD", "GBPUSD"])
        self.assertEqual(b["columns"][0], "symbol")
        self.assertEqual(len(b["rows"]), 2)
        self.assertIn("Trading Sessions", b["read"])
        self.assertEqual(b["hours_ahead"], 4)
        self.assertNotIn("most_ahead", b)
        self.assertIn("not which market is the better trade", b["read"])
        self.assertEqual(set(b["best_ahead_by_class"]), {"fx"})
        self.assertIn("expected_ahead", b["columns"])
        with mock.patch.object(ts, "_read", side_effect=self.fake_read), \
                mock.patch.object(ts, "_db_get", return_value=None), mock.patch.object(ts, "_db_put"):
            self.assertEqual(ts.desk_brief(None, "123", ["EURUSD"], hours=6)["hours_ahead"], 6)

    def test_an_unknown_session_is_refused_plainly(self):
        with self.assertRaises(ValueError):
            ts.instruments(None, "EURUSD", "mars")


class MarketNow(unittest.TestCase):
    """Owner, 19 Dec: the table "lacks markets closed detection, and opening in minutes"."""

    def first_open(self, sym, cls, now):
        import market_hours as mh
        t = now.replace(second=0, microsecond=0)
        while True:
            t += timedelta(minutes=1)
            if mh.is_open(sym, "crypto" if cls == "crypto" else None, t):
                return t

    def test_a_weekend_shuts_fx_and_says_when_it_opens_to_the_minute(self):
        now = datetime(2026, 12, 19, 7, 0, 30, tzinfo=timezone.utc)          # a Saturday
        m = ts.market("EURUSDm", "fx", now)
        self.assertEqual(m["market"], "closed")
        want = self.first_open("EURUSDm", "fx", now)
        self.assertEqual(m["opens_at"], want.isoformat(timespec="minutes"))
        self.assertEqual(m["opens_in_minutes"], int(-(-(want - now).total_seconds() // 60)))
        self.assertEqual(want.weekday(), 6)
        self.assertRegex(m["opens_in"], r"^1d \d+h \d\d min$")

    def test_crypto_is_open_at_the_weekend(self):
        now = datetime(2026, 12, 19, 7, 0, tzinfo=timezone.utc)
        self.assertEqual(ts.market("BTCUSDm", "crypto", now)["market"], "open")

    def test_the_daily_rollover_pause_is_minutes_away(self):
        import market_hours as mh
        day = datetime(2026, 12, 15, tzinfo=timezone.utc)                    # a Tuesday
        start = day.replace(hour=mh.rollover_hour_utc(day), minute=1)
        m = ts.market("XAUUSDm", "metals", start)
        self.assertEqual(m["market"], "closed")
        self.assertLess(m["opens_in_minutes"], 120)
        self.assertTrue(m["opens_in"].endswith("min"))

    def test_an_open_market_says_so(self):
        now = datetime(2026, 12, 16, 12, 0, tzinfo=timezone.utc)              # a Wednesday noon
        self.assertEqual(ts.market("EURUSDm", "fx", now),
                         {"market": "open", "opens_in_minutes": None, "opens_in": None, "opens_at": None})


class Wiring(unittest.TestCase):
    def test_the_guide_is_valid(self):
        import registry
        registry.validate_guide(json.loads((HERE.parent / "frontend" / "guide.json").read_text()))

    def test_it_registers_everything_others_ask_for(self):
        import importlib
        got = {}

        class Fake:
            def __getattr__(self, kind):
                return lambda *a, **k: got.setdefault(kind, []).append(a[0] if a else None)
        sys.path.insert(0, str(HERE.parent / "backend"))
        module = importlib.import_module("module")
        module.register(Fake(), "sessions")
        self.assertEqual(got["tool"], ["sessions"])
        self.assertEqual(got["provider"], ["sessions"])
        self.assertEqual(got["node"], ["sessions"])
        self.assertIn("system_note", got)
        self.assertIn("routes", got)
        out = module._tool({"view": "now"})
        self.assertIn("label", out)
        self.assertIn("error", module._tool({"view": "instruments", "session": "mars"}))
        self.assertEqual(module._tool({"view": "known", "symbol": "XAUUSD"})["class"], "metals")


if __name__ == "__main__":
    unittest.main()
