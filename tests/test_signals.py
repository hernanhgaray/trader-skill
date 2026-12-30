import unittest

from _load import load

sig = load("trader-alerts", "signals")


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
                return {"meta": {"regularMarketPrice": 0.85}}
            sig.fetch = fake
            r = sig.eur_rates(["GBp", "EUR", "KRW", None])
        finally:
            sig.fetch = old
        self.assertAlmostEqual(r["GBp"], 85.0)
        self.assertEqual(r["EUR"], 1.0)
        self.assertNotIn("KRW", r)


if __name__ == "__main__":
    unittest.main()
