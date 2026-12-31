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

    def test_dip_needs_an_uptrend_and_a_fall(self):
        up = [100 + 0.5 * i for i in range(230)]
        for closes, want in ((up + [210, 206, 203], True), (up + [220], False), (up + [90], False), (up[:150], False)):
            b = self.rows(closes)
            self.assertEqual(sig.is_dip(b, sig.indicators(b), len(b) - 1), want)

    def test_target_stop_gap_and_time_exits(self):
        def run(*days):
            b = self.rows([100] * 30)
            for k, d in enumerate(days):
                b[1 + k][1:] = d
            return sig.swing_trade(b, 2.0, 0)
        flat = [100, 101, 99, 100]
        self.assertAlmostEqual(run(flat, [101, 105, 100, 104])[1], 0.04 - sig.SWING_COST)
        self.assertAlmostEqual(run(flat, [100, 105, 93, 100])[1], -0.06 - sig.SWING_COST)  # both: the stop
        self.assertAlmostEqual(run(flat, [80, 81, 79, 80])[1], -0.20 - sig.SWING_COST)  # gap under the stop
        self.assertEqual(run(flat)[0], sig.HOLD)

    def test_odds_scale_with_volatility(self):
        past = [(i, 0.02 - sig.SWING_COST, 0.01) for i in range(30)] + [(i, -0.04 - sig.SWING_COST, 0.04) for i in range(30)]
        calm, wild = sig.dip_odds(past, 0.01), sig.dip_odds(past, 0.04)
        self.assertEqual((calm[0], wild[0]), (100.0, 0.0))
        self.assertAlmostEqual(wild[1], 100 * (0.5 * 0.04 - sig.SWING_COST))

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


class German(unittest.TestCase):
    def test_a_match_must_have_the_right_price(self):
        old = sig.fetch
        try:
            sig.fetch = lambda s, a, b: {"meta": {"currency": "EUR", "regularMarketPrice": 360.0}}
            self.assertEqual(sig.german_ticker("ALV.DE", "Allianz", 1.0), "ALV")
            self.assertEqual(sig.german_ticker("TSLA", "Tesla, Inc.", 355.0), "TL0")
            row = {"symbol": "TSLA", "name": "Tesla, Inc.", "price": 380.0, "entry": 380.0, "entry_eur": 358.0}
            sig.gettex(row)
            self.assertTrue(row["tradingview"].endswith("=GETTEX%3ATL0"))
        finally:
            sig.fetch = old


class Report(unittest.TestCase):
    def test_tradingview_names(self):
        for args, want in ((("ALV.DE",), "XETR:ALV"), (("0700.HK",), "HKEX:700"), (("BP.L",), "LSE:BP."),
                           (("BT-A.L",), "LSE:BT.A"), (("AAPL", "NMS"), "NASDAQ:AAPL"), (("BRK-B", "NYQ"), "NYSE:BRK.B"),
                           (("NOVO-B.CO",), "OMXCOP:NOVO_B"), (("GC=F",), "TVC:GOLD"), (("XYZ", "???"), "XYZ")):
            self.assertTrue(sig.tradingview(*args).endswith("=" + want.replace(":", "%3A")), args)

    def row(self, **more):
        return dict({"symbol": "A", "name": "<b>A & Co</b>", "currency": "USD", "win_pct": 60.0, "expected_pct": 0.3,
                     "rule": "dip", "tradable": True, "tradingview": "https://x/?a=1&b=2", "price": 100.0, "entry": 100.0,
                     "entry_eur": 80.0, "target": 108.0, "stop": 88.0,
                     "closes": [["2026-01-0%d" % i, 95.0 + i] for i in range(1, 7)]}, **more)

    def test_table_and_page(self):
        r = {"swing": [self.row()], "intraday": [self.row(tradable=False, rule="orb30", price=99.0)], "as_of_utc": "2026-01-07 10:00"}
        md, page = rep.markdown(r, "es"), rep.page(r, "es")
        self.assertIn("86,4 \u20ac (+8,0%)", md)
        self.assertIn("| 81,6 \u20ac |", md)  # the most to pay
        self.assertIn("79,2 \u20ac", md)
        self.assertIn("No operar", md)
        self.assertNotIn("$", md)
        self.assertEqual([rep.number(x, "es") for x in (1234.56, 9.876, 0.5)], ["1.234,6", "9,88", "0,50"])
        self.assertNotIn("<b>A & Co</b>", page)
        self.assertEqual(page.count("<svg"), 2)
        self.assertEqual(rep.markdown({"swing": [], "intraday": []}, "en"), "No setups now.")


if __name__ == "__main__":
    unittest.main()
