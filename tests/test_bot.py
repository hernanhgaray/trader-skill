import datetime as dt
import json
import os
import sys
import tempfile
import unittest
from unittest import mock

from _load import ROOT, load

sys.path.insert(0, os.path.join(ROOT, "trader-alerts"))
bot = load("trader-alerts", "bot")
sc = bot.sc
NOON = dt.datetime(2026, 11, 23, 11, 0, tzinfo=sc.NY).timestamp()
MONEY = (10000, 0.5)


def order(**more):
    return dict({"side": 1, "kind": "now", "entry": 100.0, "target": 102.0, "stop": 99.0, "until": NOON + 3000}, **more)


class Base(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = os.path.join(folder.name, "state", "bot.json")

    def read(self):
        with open(self.path, encoding="utf-8") as fh:
            return json.load(fh)


class Scalping(Base):
    def go(self, states, price, minute, orders=(), ko=(20.0, 20.02)):
        found = {n: {"asset": n, "rule": sc.MARKETS[n][9], "why": "x"} for n in sc.WATCHED}
        found["NASDAQ"] = {"asset": "NASDAQ", "rule": "noise", "bid": price, "ask": price, "source": "onvista", "orders": list(orders)}
        quote = lambda name, side: {"isin": "X", "bid": ko[0], "ask": ko[1], "leverage": 5.0, "where": "gettex"}
        bot.one_pass(self.path, list(sc.WATCHED), found, states, {n: {} for n in sc.WATCHED}, NOON + 60 * minute, "es", MONEY, quote)

    def test_entry_and_exit_with_the_real_knock_out(self):
        states = {n: {} for n in sc.WATCHED}
        self.go(states, 100.0, 0, [order()])
        row, = self.read()["trades"]
        self.assertEqual((row["state"], row["full_eur"], row["ko"]["paid"]), ("open", 5000.0, 1000.0))
        states = {n: bot.unpack(s) for n, s in self.read()["states"].items()}  # as after a new start
        self.go(states, 101.0, 1)
        self.assertEqual(self.read()["trades"][0]["now"], 101.0)
        self.go(states, 102.5, 2, ko=(22.022, 22.04))
        b = self.read()
        row, = b["trades"]
        self.assertEqual((row["state"], row["ret_pct"], row["ko"]["ret_pct"], row["eur"]), ("target", 2.5, 10.0, 100.0))
        self.go(states, 100.0, 3, [order()])  # once a day
        self.assertEqual(len(self.read()["trades"]), 1)
        self.assertEqual(b["cover"]["2026-11-23"]["NASDAQ"], 3)
        self.assertEqual(b["cover"]["2026-11-23"]["NASDAQ-FAST"], 0)  # no price, not watched

    def test_no_entry_after_the_last_hour_but_the_open_trade_runs_on(self):
        bot.main(["until", "17:02", "--state", self.path])  # noon in the test is 17:00 in Madrid
        states = {n: {} for n in sc.WATCHED}
        self.go(states, 100.0, 1, [order()])
        with bot.book(self.path) as b:
            self.assertEqual((bot.late(b, NOON + 60), bot.late(b, NOON + 120), bot.finished(b, NOON + 120)), (False, True, False))
        self.go(states, 102.5, 3, [order()])
        b = self.read()
        self.assertEqual(([r["state"] for r in b["trades"]], b["cover"]["2026-11-23"]["NASDAQ"], bot.finished(b, NOON + 180)), (["target"], 1, True))
        self.go({n: {} for n in sc.WATCHED}, 100.0, 4, [order()])
        self.assertEqual(len(self.read()["trades"]), 1)
        self.assertEqual([bot.minutes_of(n, "20:00", "2027-01-04") for n in ("NASDAQ", "NASDAQ-FAST", "GOLD", "DAX-AM")], [240, 249, 10, 153])

    def test_the_bell_says_everything_once(self):
        self.go({n: {} for n in sc.WATCHED}, 100.0, 0, [order()])
        with mock.patch("builtins.print") as out:
            self.assertEqual(bot.bell(self.path, 1, "es"), 0)
            self.assertIn("ENTRAR AHORA", out.call_args[0][0])
            self.assertIn("isin=X", out.call_args[0][0])
            self.assertEqual(bot.bell(self.path, 0.001, "es", every=0.1), 0)
            self.assertEqual(out.call_count, 1)

    def test_a_pause_is_followed_on_bars(self):
        row = {"side": -1, "stop": 101.0, "target": 97.0, "until": NOON + 3600, "scale": 2.0}
        bar = lambda m, o, h, l, c: [NOON + 60 * m, o / 2, h / 2, l / 2, c / 2]
        calm = [bar(5 * k, 100, 100.5, 99.5, 99) for k in range(12)]
        now = NOON + 7200
        self.assertIsNone(bot.catch_up(row, calm, NOON, NOON + 1800))
        self.assertEqual(bot.catch_up(row, calm, NOON, now), ("time", 99.0, NOON + 3600))
        self.assertEqual(bot.catch_up(row, calm[:3] + [bar(15, 103, 104, 96, 100)], NOON, now)[:2], ("stopped", 103.0))  # a gap, and the loss first
        self.assertEqual(bot.catch_up(row, calm[:3] + [bar(15, 99, 100, 96, 97)], NOON, now)[:2], ("target", 97.0))
        self.assertEqual(bot.catch_up(row, calm[:3], NOON, now)[0], "void")
        with bot.book(self.path) as b:
            b["beat"] = NOON
            b["trades"] = [dict(row, rule="NASDAQ", state="open", opened=NOON, entry=100.0, full_eur=1000, id="a")]
            b["states"] = {"NASDAQ": {"trade": {"id": "a"}}}
            closed, = bot.resume(b, now, lambda s: calm)
        b = self.read()
        self.assertEqual((closed["eur"], closed["rebuilt"], b["states"]["NASDAQ"]["trade"]), (10.0, True, None))

    def test_knock_out_needs_a_fresh_price_and_its_leverage_moves(self):
        at = dt.datetime.fromtimestamp(NOON, dt.timezone.utc).isoformat()
        q = lambda name, ask: {"market": {"name": name}, "bid": ask - 0.01, "ask": ask, "datetimeBid": at}
        page = {"quoteList": {"list": [q("Goldman Sachs", 60.0), q("gettex", 120.68), q("Stuttgart", 1.0)]}}
        found = bot.knockout("DAX-AM", 1, NOON + 60, lambda isin: page)
        self.assertEqual((found["ask"], found["leverage"]), (120.68, 2.2))
        self.assertIsNone(bot.knockout("DAX", 1, NOON + 600, lambda isin: page))
        self.assertIsNone(bot.knockout("GOLD", 1, NOON, lambda isin: page))


class Swing(Base):
    def signal(self, **more):
        return dict({"symbol": "AAA", "name": "A & Co", "rule": "strong", "signal_day": "2026-11-20", "currency": "USD", "tradable": True, "open": True,
                     "provisional": False, "chased": False, "price": 110.0, "stop": 99.0, "target": 132.0, "entry_eur": 100.0, "stop_eur": 90.0, "target_eur": 120.0,
                     "limit_eur": 103.0, "win_pct": 46, "expected_pct": 2.0, "tradingview": "x", "gettex": {"ask": 101.0, "bid": 99.99, "live": True}}, **more)

    def run_(self, signals, now=NOON, bars=()):
        r = {"swing": signals, "backtest": {"strong": {"trades": 9, "win_pct": 46.0, "avg_pct": 2.1}}}
        return bot.swing(self.path, r, "es", now, lambda *a: list(bars) or [[NOON - 9000, 1, 1, 1, 1]], lambda c: ({"USD": 1.1}, {}))

    def test_enters_once_at_the_ask_and_not_over_the_limit(self):
        for s in (self.signal(open=False), self.signal(gettex={"ask": 101.0, "bid": 100.0, "live": False}), self.signal(chased=True), self.signal(tradable=False)):
            self.assertEqual(self.run_([s]), [])
        self.assertIn("no se entra", self.run_([self.signal(gettex={"ask": 104.0, "bid": 103.0, "live": True})])[0])
        self.assertIn("COMPRA SWING", self.run_([self.signal()])[0])
        self.assertEqual(self.run_([self.signal()], NOON + 60), [])
        self.assertEqual([t["entry"] for t in self.read()["trades"]], [101.0])

    def test_exits_on_home_bars_less_half_the_spread(self):
        self.run_([self.signal()])
        before, after = [NOON - 900, 110, 140, 90, 110], [NOON + 900, 111, 133.1, 110, 130]
        line, = self.run_([], NOON + 3600, [before, after])
        row, = self.read()["trades"]
        self.assertEqual(row["state"], "target")
        self.assertAlmostEqual(row["exit"], 120 * (1 - row["half_spread_pct"] / 100))
        self.assertEqual(self.run_([self.signal()], NOON + 7200), [])  # the same signal does not come back
        self.assertIn("COMPRA SWING", self.run_([self.signal(signal_day="2026-11-24")], NOON + 86400)[0])

    def test_gap_under_the_stop_split_and_sixty_sessions(self):
        self.run_([self.signal()])
        self.assertIn("división", self.run_([], NOON + 3600, [[NOON + 900, 55, 56, 54, 55]])[0])
        self.assertEqual(self.read()["trades"][0]["state"], "open")
        self.run_([], NOON + 90000, [[NOON + 86400, 88, 90, 87, 89]])
        self.assertLess(self.read()["trades"][0]["exit"], 80.01)
        self.run_([self.signal(symbol="BBB")])
        days = [[NOON + 86400 * k, 110, 111, 109, 110] for k in range(1, 70)]
        self.run_([], NOON + 86400 * 80, days)
        row = self.read()["trades"][1]
        self.assertEqual((row["state"], row["days"]), ("time", 60))


class Report(Base):
    def test_real_against_backtest(self):
        with bot.book(self.path) as b:
            b["started"] = "2026-11-20"
            b["trades"] = [
                {"id": "1", "rule": "NASDAQ", "asset": "NASDAQ", "side": 1, "opened": NOON, "closed": NOON + 60, "entry": 100.0, "exit": 101.0, "state": "target",
                 "ret_pct": 1.0, "eur": 50.0, "full_eur": 5000, "ko": {"ret_pct": 5.0}},
                {"id": "2", "rule": "NASDAQ", "asset": "NASDAQ", "side": -1, "opened": NOON - 86400 * 3, "closed": NOON - 86400 * 3, "entry": 100.0, "exit": 100.4,
                 "state": "stopped", "ret_pct": -0.4, "eur": -20.0, "full_eur": 5000},
                {"id": "3", "rule": "DAX", "asset": "DAX", "side": 1, "opened": NOON, "closed": NOON, "entry": 1.0, "state": "void"},
                {"id": "4", "rule": "low", "asset": "A", "name": "<b>A</b>", "side": 1, "opened": NOON - 86400 * 9, "entry": 10.0, "now": 11.0, "state": "open", "full_eur": 1000}]
            s = {x["rule"]: x for x in bot.summary(b, "2026-11-23")}
            md, page = bot.markdown(b, "2026-11-23", "es"), bot.page(b, "2026-11-23", "es")
            self.assertTrue(bot.page(dict(b, trades=[]), "2026-11-23", "en"))
        self.assertEqual((s["NASDAQ"]["closed"], s["NASDAQ"]["win"], s["NASDAQ"]["eur"], s["NASDAQ"]["eur_today"]), (2, 50.0, 30.0, 50.0))
        self.assertAlmostEqual(s["NASDAQ"]["avg"], 0.3)
        self.assertEqual((s["DAX"]["closed"], s["low"]["open"], s["low"]["watched"]), (0, 1, None))
        self.assertIn("50% / 56%", md)
        self.assertIn("+0,30% / +0,12%", md)
        self.assertIn("+100,0", md)  # the open swing
        self.assertNotIn("<b>A</b>", page)
        self.assertEqual({r.count("|") for r in md.split("\n") if "Nasdaq" in r and "Comprar" in r}, {11})


if __name__ == "__main__":
    unittest.main()
