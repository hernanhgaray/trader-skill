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

    def test_setups(self):
        up = [100 + 0.5 * i for i in range(230)]
        for closes, want in ((up + [220], "breakout"), (up + [210, 206, 203], "pullback"),
                             (up + [90], None), (up[:150], None)):
            b = self.rows(closes)
            self.assertEqual(sig.setup(b, sig.indicators(b), len(b) - 1), want)

    def test_entry_is_the_next_open_and_a_gap_fills_at_the_open(self):
        b = self.rows([100] * 230 + [110] + [111] * 40)
        b[231][1:] = [112, 113, 111, 112]
        b[232][1:] = [70, 71, 69, 70]  # gaps far under the stop
        t, r = sig.swing_trades(b, sig.indicators(b), "breakout")[0]
        self.assertEqual(t, b[230][0])
        self.assertAlmostEqual(r, 70 / 112 - 1 - sig.SWING_COST)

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

    def test_small_samples_lean_on_the_whole_list(self):
        self.assertAlmostEqual(sig.win_for([(0, 1)] * 5, {"win_pct": 40.0}), 42.9)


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
