import unittest

from _load import load

sig = load("trader-alerts", "signals")
rep = load("trader-alerts", "report")


def day(prices, start=0):
    """15-minute bars from (open, high, low, close) rows."""
    return [[start + 900 * i] + list(p) for i, p in enumerate(prices)]


class Orb(unittest.TestCase):
    first = [(100, 101, 99, 100), (100, 101, 99, 100)]

    def test_target_is_twice_the_risk(self):
        s = day(self.first + [(100, 101.5, 100, 101.2)] + [(101, 106, 100.5, 105)] + [(105, 105, 104, 105)] * 20)
        self.assertAlmostEqual(sig.orb_trade(s)[1], 105 / 101 - 1 - sig.INTRA_COST)

    def test_stop_wins_when_one_bar_touches_both(self):
        s = day(self.first + [(100, 101.5, 100, 101.2)] + [(101, 106, 98, 105)] + [(105, 105, 104, 105)] * 20)
        self.assertAlmostEqual(sig.orb_trade(s)[1], 99 / 101 - 1 - sig.INTRA_COST)

    def test_no_break_no_trade(self):
        self.assertIsNone(sig.orb_trade(day(self.first + [(100, 100.5, 99.5, 100)] * 22)))


class Swing(unittest.TestCase):
    def rows(self, closes):
        return [[86400 * i, c, c + 1, c - 1, c] for i, c in enumerate(closes)]

    def asset(self, closes, rising):
        b = self.rows(closes)
        return {"bars": b, "ind": sig.indicators(b), "market": {k: rising for k in range(len(b))},
                "strength": {k: 0.9 for k in range(len(b))}, "top": [max(closes[:k + 1]) for k in range(len(b))]}

    def test_low_needs_a_falling_market_and_a_bounce_near_the_low(self):
        fall = [100.0] * 240 + [100 - k for k in range(30)] + [70.0]
        i = len(fall)
        for last, rising, want in ((73, False, True), (73, True, False), (69, False, False), (90, False, False)):
            x = self.asset(fall + [last], rising)
            self.assertEqual(sig.low_setup(x, i) is not None, want, (last, rising))
        crash = self.asset([100.0] * 260 + [70.0, 69.0, 71.5], False)
        self.assertIsNone(sig.low_setup(crash, 262))
        stop, target = sig.low_setup(self.asset(fall + [73], False), i)
        self.assertLess(stop, 69)
        self.assertAlmostEqual(target, 69 + 0.9 * (101 - 69))

    def test_strong_needs_a_rising_market_and_strength(self):
        closes = [100 + 0.5 * k for k in range(270)] + [231, 228, 225]
        x = self.asset(closes, True)
        i = len(closes) - 1
        self.assertAlmostEqual(sig.strong_setup(x, i)[1], 235.5 + 3 * x["ind"]["atr"][i])  # over the high of the last 60 days
        self.assertIsNone(sig.strong_setup(dict(x, strength={i: 0.5}), i))
        self.assertIsNone(sig.strong_setup(dict(x, market={i: False}), i))
        self.assertIsNone(sig.strong_setup(dict(x, top=[1000.0] * len(closes)), i))
        self.assertIsNone(sig.low_setup(x, i))

    def test_target_stop_gap_and_time_exits(self):
        def run(*days):
            b = self.rows([100] * 70)
            for k, d in enumerate(days):
                b[1 + k][1:] = d
            return sig.swing_trade(b, 0, 94.0, 104.0)
        flat = [100, 101, 99, 100]
        self.assertAlmostEqual(run(flat, [101, 105, 100, 104])[1], 0.04 - sig.SWING_COST)
        self.assertAlmostEqual(run(flat, [100, 105, 93, 100])[1], -0.06 - sig.SWING_COST)  # both: the stop
        self.assertAlmostEqual(run(flat, [80, 81, 79, 80])[1], -0.20 - sig.SWING_COST)  # gap under the stop
        self.assertEqual(run(flat)[0], sig.HOLD)
        self.assertIsNone(run([90, 91, 89, 90]))  # opens under the stop

    def test_odds_use_the_closest_ratios(self):
        past = [(k, 0.02, 1.0) for k in range(30)] + [(k, -0.04, 4.0) for k in range(30)]
        self.assertEqual(sig.odds(past, 1.0), (100.0, 2.0))
        self.assertEqual(sig.odds(past, 4.0), (0.0, -4.0))

    def test_home_index(self):
        self.assertEqual([sig.home_index(s) for s in ("DE", "T", "SAP.DE", "BP.L", "ALO.PA")],
                         ["^GSPC", "^GSPC", "^GDAXI", "^FTSE", "^GSPC"])

    def test_strength_ranks_the_watchlist(self):
        data = [{"bars": self.rows([100 * (1 + g / 1e4) ** k for k in range(260)])} for g in range(60)]
        sig.rank_strength(data)
        self.assertEqual(data[0]["strength"][259], 0.0)
        self.assertGreater(data[59]["strength"][259], 0.9)

    def test_running_day_is_dropped(self):
        b = self.rows([1, 2, 3])
        meta = {"gmtoffset": 0, "currentTradingPeriod": {"regular": {"end": 2 * 86400 + 60000}}}
        self.assertEqual(len(sig.finished(b, meta, 2 * 86400 + 50000)), 2)
        self.assertEqual(len(sig.finished(b, meta, 2 * 86400 + 70000)), 3)


class Stats(unittest.TestCase):
    def test_a_high_win_rate_that_loses_is_not_tradable(self):
        r = sig.stats([(i, 0.01 if i % 10 < 7 else -0.05) for i in range(200)])
        self.assertEqual(r["win_pct"], 70.0)
        self.assertFalse(r["tradable"])

    def test_both_halves_must_make_money(self):
        self.assertFalse(sig.stats([(i, 0.05 if i < 100 else -0.01) for i in range(200)])["tradable"])
        self.assertTrue(sig.stats([(i, 0.01) for i in range(200)])["tradable"])


class Euro(unittest.TestCase):
    def test_pence_and_missing_rates(self):
        old = sig.fetch
        try:
            def fake(symbol, span, interval):
                if symbol == "EURKRW=X":
                    raise RuntimeError("no data")
                return {"meta": {"regularMarketPrice": 0.85}, "timestamp": [82800], "indicators": {"quote": [{"close": [0.8]}]}}
            sig.fetch = fake
            r, past = sig.eur_rates(["GBp", "EUR", "KRW", None])
        finally:
            sig.fetch = old
        self.assertAlmostEqual(r["GBp"], 85.0)
        self.assertEqual(past["GBp"], [("1970-01-02", 80.0)])
        self.assertEqual(r["EUR"], 1.0)
        self.assertNotIn("KRW", r)


class Euros(unittest.TestCase):
    def test_past_closes_use_the_rate_of_their_day(self):
        past = [("2026-10-13", 1.1), ("2026-10-15", 1.25)]
        closes = [["2026-10-13", 110.0], ["2026-10-14", 220.0], ["2026-10-15", 125.0], ["2026-10-16", 100.0]]
        got = [c for _, c in sig.closes_in_eur(closes, 1.0, past)]
        self.assertEqual(got, [100.0, 200.0, 100.0, 100.0])

    def test_year_range_uses_the_rate_of_each_day(self):
        rows = [[0, 9, 11, 8, 10], [86400, 9, 12, 9, 10], [2 * 86400, 9, 10, 9, 10]]
        self.assertEqual(sig.year_range(rows), [8, 12])
        self.assertEqual(sig.year_range(rows, 1.0, [("1970-01-01", 1.0), ("1970-01-02", 2.0)]), [4.5, 11.0])


class German(unittest.TestCase):
    def test_a_match_must_have_the_right_price(self):
        old, page = sig.fetch, sig.onvista_page
        try:
            sig.onvista_page = lambda q: {}
            sig.fetch = lambda s, a, b: {"meta": {"currency": "EUR", "regularMarketPrice": 360.0}}
            self.assertEqual(sig.german_ticker("ALV.DE", "Allianz", 1.0), "ALV")
            self.assertEqual(sig.german_ticker("TSLA", "Tesla, Inc.", 355.0), "TL0")
            row = {"symbol": "TSLA", "name": "Tesla, Inc.", "price": 380.0, "entry": 380.0, "entry_eur": 358.0}
            sig.gettex(row)
            self.assertTrue(row["tradingview"].endswith("=GETTEX%3ATL0"))
        finally:
            sig.fetch, sig.onvista_page = old, page

    def quote(self, symbol="1RH", home="6098", ask=97.4):
        return {"instrument": {"symbol": symbol, "homeSymbol": home, "isin": "JP1"}, "quoteList": {"list": [
            {"market": {"name": "Xetra"}, "isoCurrency": "EUR"},
            {"market": {"name": "gettex"}, "isoCurrency": "EUR", "bid": 96.4, "ask": ask, "datetimeAsk": "1970-01-02T00:00:00.000+00:00"}]}}

    def test_onvista_must_be_the_same_company(self):
        old = sig.onvista_page
        try:
            sig.onvista_page = lambda q: self.quote()
            self.assertEqual(sig.onvista_quote("6098.T", "1RH", 96.7)["time"], 86400)
            self.assertEqual(sig.onvista_quote("6098.T", None, 96.7)["code"], "1RH")
            self.assertIsNone(sig.onvista_quote("AMZN", "AMZ", 96.7))
            self.assertIsNone(sig.onvista_quote("6098.T", "1RH", 60.0))
            sig.onvista_page = lambda q: {}
            self.assertIsNone(sig.onvista_quote("6098.T", "1RH", 96.7))
        finally:
            sig.onvista_page = old

    def test_the_newer_price_wins(self):
        s = {"rule": "low", "quote_age_min": 300, "entry_eur": 96.7, "limit_eur": 98.1, "stop_eur": 86.5, "expected_pct": 3.4, "chased": False}
        q = {"bid": 96.4, "ask": 97.4, "time": 86400}
        a, b, c = dict(s), dict(s, quote_age_min=1), dict(s)
        sig.use_gettex_price(a, dict(q), 86400 + 600)
        self.assertTrue(a["gettex"]["live"] and a["gettex"]["used"] and not a["chased"])
        self.assertAlmostEqual(a["expected_pct"], 2.36, 2)
        sig.use_gettex_price(b, dict(q), 86400 + 7200)
        self.assertFalse(b["gettex"]["live"] or b["gettex"]["used"])
        self.assertEqual(b["expected_pct"], 3.4)
        sig.use_gettex_price(c, dict(q, ask=99.0), 86400 + 600)
        self.assertTrue(c["chased"])


class Report(unittest.TestCase):
    def test_tradingview_names(self):
        for args, want in ((("ALV.DE",), "XETR:ALV"), (("0700.HK",), "HKEX:700"), (("BP.L",), "LSE:BP."),
                           (("BT-A.L",), "LSE:BT.A"), (("AAPL", "NMS"), "NASDAQ:AAPL"), (("BRK-B", "NYQ"), "NYSE:BRK.B"),
                           (("NOVO-B.CO",), "OMXCOP:NOVO_B"), (("GC=F",), "TVC:GOLD"), (("XYZ", "???"), "XYZ")):
            self.assertTrue(sig.tradingview(*args).endswith("=" + want.replace(":", "%3A")), args)

    def row(self, **more):
        return dict({"symbol": "A", "name": "<b>A & Co</b>", "currency": "USD", "win_pct": 60.0, "expected_pct": 0.3,
                     "rule": "low", "limit": 102.0, "tradable": True, "tradingview": "https://x/?a=1&b=2", "price": 100.0, "entry": 100.0,
                     "entry_eur": 80.0, "year": [50.0, 125.0], "target": 108.0, "stop": 88.0,
                     "closes": [["2026-01-0%d" % i, 95.0 + i] for i in range(1, 7)]}, **more)

    def test_table_and_page(self):
        r = {"swing": [self.row()], "intraday": [self.row(tradable=False, rule="orb30", limit=100.0, price=99.0)], "as_of_utc": "2026-01-07 10:00"}
        md, page = rep.markdown(r, "es"), rep.page(r, "es")
        self.assertIn("86,4 \u20ac (+8,0%)", md)
        self.assertIn("| 81,6 \u20ac |", md)  # the most to pay
        self.assertIn("| 40,0 / 100,0 \u20ac |", md)
        self.assertIn("40,0 / 100,0 \u20ac", page)
        self.assertIn("79,2 \u20ac", md)
        self.assertIn("No operar", md)
        self.assertIn("| Mercado en caída |", md)
        self.assertNotIn("$", md)
        self.assertEqual([rep.number(x, "es") for x in (1234.56, 9.876, 0.5)], ["1.234,6", "9,88", "0,50"])
        self.assertNotIn("<b>A & Co</b>", page)
        self.assertIn("sin datos, precio de Yahoo", md)
        gx = {"bid": 80.0, "ask": 81.0, "time": 1798710000, "live": True, "used": True}
        md = rep.markdown(dict(r, swing=[self.row(gettex=gx, chased=True)]), "es")
        self.assertIn("| 81,0 \u20ac | 81,0 / 80,0 \u20ac (10:40) |", md)
        self.assertIn("Fuera de precio", md)
        self.assertEqual(page.count("<svg"), 2)
        md = rep.markdown(dict(r, vix={"price": 17.69, "before": 16.8}), "es").split("\n")
        self.assertIn("| VIX |", md[0])
        self.assertIn("| 17,7 |", md[2])
        self.assertEqual({line.count("|") for line in md}, {md[1].count("|")})
        self.assertEqual(rep.markdown({"swing": [], "intraday": []}, "en"), "No setups now.")


if __name__ == "__main__":
    unittest.main()
