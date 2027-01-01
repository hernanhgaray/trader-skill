import datetime as dt
import os
import sys
import unittest
from unittest import mock

from _load import ROOT, load

sys.path.insert(0, os.path.join(ROOT, "trader-alerts"))  # scalp imports signals
sc = load("trader-alerts", "scalp")

NY = sc.NY


def flat_days(days=6, price=100.0):
    """Five-minute sessions 9:30 to 16:00 New York that swing one point around a price."""
    rows = []
    for d in range(days):
        start = dt.datetime(2026, 11, 2 + d, 9, 30, tzinfo=NY).timestamp() if d < 5 else dt.datetime(2026, 11, 9, 9, 30, tzinfo=NY).timestamp()
        for k in range(78):
            rows.append([start + 300 * k, price, price + 0.5, price - 0.5, price])
    return rows


def features(rows):
    return sc.features(rows, NY, 570, 960)


class Rules(unittest.TestCase):
    def test_session_levels_and_the_day_before(self):
        rows = flat_days()
        rows[10][2], rows[20][3] = 103.0, 97.0
        x = features(rows)
        self.assertIsNone(x["high"][5])
        self.assertEqual((x["high"][80], x["low"][80], x["k"][80]), (103.0, 97.0, 2))
        self.assertEqual(sc.orders(rows, x, "yesterday", 80, 77, 100.0), [(1, "stop", 103.0), (-1, "stop", 97.0)])
        self.assertEqual(sc.orders(rows, x, "yesterday", 80, 77, 104.0), [(-1, "stop", 97.0)])

    def test_range_waits_for_thirty_minutes_plus_the_delay(self):
        rows = flat_days()
        x = features(rows)
        self.assertEqual(sc.orders(rows, x, "range30", 84, 83, 100.0), [])
        self.assertEqual(sc.orders(rows, x, "range30", 85, 84, 100.0), [(1, "stop", 100.5), (-1, "stop", 99.5)])
        self.assertEqual(sc.orders(rows, x, "range30", 78 + 36, 78 + 35, 100.0), [])

    def test_ema_needs_the_three_averages_in_order(self):
        x = {"atr": [1.0], "e20": [103.0], "e50": [102.0], "e200": [101.0]}
        self.assertEqual(sc.orders([], x, "ema20", 0, 0, 104.0), [(1, "limit", 103.0)])
        self.assertEqual(sc.orders([], x, "ema20", 0, 0, 102.0), [])
        x["e50"] = [104.0]
        self.assertEqual(sc.orders([], x, "ema20", 0, 0, 104.0), [])

    def test_trade_long_short_gap_and_doubt(self):
        rows = flat_days()
        x = features(rows)
        i, exits = 220, (1, 1, 24)
        rows[i + 1][1:] = [100.5, 102.2, 100.4, 102]  # fills at 101, target 102 confirmed by the close
        self.assertEqual(sc.trade(rows, x, i, [(1, "stop", 101.0)], 1.0, exits, 0.0)[0], i + 1)
        self.assertAlmostEqual(sc.trade(rows, x, i, [(1, "stop", 101.0)], 1.0, exits, 0.0)[1], 102 / 101 - 1)
        self.assertAlmostEqual(sc.trade(rows, x, i, [(-1, "limit", 101.0)], 1.0, exits, 0.0)[1], -(102 / 101 - 1))
        rows[i + 1][1:] = [100, 103.2, 99.9, 101.5]  # target touched, close below it: not counted yet
        rows[i + 2][1:] = [98, 98.5, 97, 98]  # opens beyond the stop at 100: leaves at the open
        self.assertAlmostEqual(sc.trade(rows, x, i, [(1, "stop", 101.0)], 2.0, exits, 0.001)[1], 98 / 101 - 1 - 0.001)
        self.assertIsNone(sc.trade(rows, x, i, [(1, "stop", 150.0)], 1.0, exits, 0.0))

    def test_both_parts_must_win(self):
        days = list(range(10))
        good = [(d, 0.002) for d in days for _ in range(4)]
        self.assertTrue(sc.judge(good, days)["tradable"])
        self.assertFalse(sc.judge([(d, r if d < 6 else -r / 9) for d, r in good], days)["tradable"])
        self.assertFalse(sc.judge(good[:20], days)["tradable"])
        self.assertEqual(sc.judge([], days)["trades"], 0)


class Noise(unittest.TestCase):
    """Fifteen days from open 100 to close 101 with a range of 2, then today."""

    def rows(self, today):
        out, d = [], dt.datetime(2026, 11, 2, 9, 30, tzinfo=NY)
        for n in range(21):
            day = d + dt.timedelta(n)
            if day.weekday() < 5:
                out += [[day.timestamp() + 300 * k, 100.0, 101.5, 99.5, 101.0 if k else 100.0] for k in range(78)]
        self.day = dt.datetime(2026, 11, 23, 9, 30, tzinfo=NY).timestamp()
        return out + [[self.day + 300 * k, 101.0, max(101.0, c), min(101.0, c), c] for k, c in enumerate(today)]

    def plan(self, today, minutes):
        rows = self.rows(today)
        return sc.noise_plan(rows, NY, 570, 960, self.day + 60 * minutes)

    def test_levels_of_the_next_check_in_madrid_time(self):
        why, plan = self.plan([101.0] * 3, 16)
        self.assertIsNone(why)
        self.assertEqual([(o["side"], o["at"]) for o in plan], [(1, "16:00"), (-1, "16:00")])
        self.assertAlmostEqual(plan[0]["level"], 101 * 1.015)
        self.assertAlmostEqual(plan[1]["level"], 101 * 0.985)
        self.assertEqual(plan[0]["stop"], 101.0)
        self.assertAlmostEqual(plan[0]["reach"], 0.75 * 0.02 * 101)

    def test_breakout_is_a_signal_for_ten_minutes_only(self):
        why, plan = self.plan([101.0] * 5 + [98.0], 31)
        self.assertEqual((why, [(o["side"], o["level"]) for o in plan]), (None, [(-1, None)]))
        self.assertEqual(self.plan([101.0] * 5 + [98.0] * 4, 45), ("signal passed", []))

    def test_no_plan_without_data_or_movement(self):
        self.assertEqual(self.plan([], 10), ("bars too old", []))
        self.assertEqual(self.plan([101.0] * 5, 31), ("bars too old", []))
        rows = [[a, b, 100.4, 99.9, 100.0] for a, b, *_ in self.rows([100.0] * 3)]
        self.assertEqual(sc.noise_plan(rows, NY, 570, 960, self.day + 960), ("calm market", []))


class Gap(unittest.TestCase):
    """Twenty-one days that close at 100 with a range of 2%, then an open."""

    def plan(self, opens, minutes=6):
        first, series = dt.datetime(2026, 11, 2, 9, 30, tzinfo=NY), []
        today = first + dt.timedelta(29)
        for price in opens:
            days = [d for d in (first + dt.timedelta(n) for n in range(29)) if d.weekday() < 5]
            rows = [[d.timestamp() + 300 * k, 100.0, 101.0, 99.0, 100.0] for d in days for k in range(78)]
            rows.append([today.timestamp() - 300, 90.0, 90.0, 90.0, 90.0])  # before the open: not a session price
            series.append(rows + [[today.timestamp(), price, price, price, price]])
        return sc.gap_plan(series, NY, 570, 960, today.timestamp() + 60 * minutes)

    def test_short_after_a_gap_wider_than_a_usual_day(self):
        why, (order,) = self.plan([97.0])
        self.assertEqual((why, order["side"]), (None, -1))
        self.assertAlmostEqual(order["risk"], 1.5 * 0.02 * 97)
        self.assertAlmostEqual(order["reach"], 1.5 * 0.02 * 97)

    def test_no_signal_on_small_up_or_lonely_gaps_or_late(self):
        self.assertEqual(self.plan([98.5]), ("no gap", []))
        self.assertEqual(self.plan([103.0]), ("no gap", []))
        self.assertEqual(self.plan([97.0, 99.0]), ("no gap", []))  # silver without gold
        self.assertIsNone(self.plan([97.0, 97.0])[0])
        self.assertEqual(self.plan([97.0], 20), ("signal passed", []))

    def test_trade_lasts_until_the_close(self):
        s, now = {}, dt.datetime(2026, 12, 1, 9, 36, tzinfo=NY).timestamp()
        found = {"rule": "gap", "bid": 97.0, "ask": 97.1, "source": "onvista",
                 "orders": [{"side": -1, "kind": "now", "entry": 97.0, "stop": 100.0, "target": 94.0}]}
        self.assertEqual([e for e, _ in sc.step(s, found, now)], ["enter"])
        self.assertEqual(sc.step(s, dict(found, orders=[]), now + 5 * 3600), [])
        self.assertEqual([e for e, _ in sc.step(s, dict(found, orders=[]), now + 6.4 * 3600)], ["time"])
        self.assertEqual(sc.step(s, found, now + 6.41 * 3600), [])


class Strong(unittest.TestCase):
    """Sixty weekdays whose 15:35 price swings 1% up and down around 100, then today."""

    def plan(self, price, minutes=0):
        day, closes, rows = dt.datetime(2026, 12, 1, 15, 35, tzinfo=sc.DE), 0, []
        back = [day - dt.timedelta(n) for n in range(1, 90)]
        for d in reversed([b for b in back if b.weekday() < 5][:60]):
            closes += 1
            c = 100.0 + closes % 2
            rows += [[d.timestamp() - 600, 50, 50, 50, 50.0], [d.timestamp() - 300, c, c, c, c], [d.timestamp(), 70, 70, 70, 70.0]]
        return sc.strong_plan(rows, sc.DE, day.timestamp() + 60 * minutes, price)

    def test_level_before_the_check_and_entry_at_it(self):
        why, (order,) = self.plan(100.0, -30)
        self.assertEqual((why, order["side"], order["at"]), (None, 1, "15:35"))
        self.assertAlmostEqual(order["level"], 100 * (1 + order["risk"]))
        self.assertAlmostEqual(order["risk"], 0.0102, 3)
        self.assertIsNone(self.plan(102.0, 1)[1][0]["level"])

    def test_no_entry_on_a_normal_day_or_late(self):
        self.assertEqual(self.plan(100.5, 1), ("not strong", []))
        self.assertEqual(self.plan(95.0, 1), ("not strong", []))
        self.assertEqual(self.plan(102.0, 25), ("signal passed", []))
        self.assertEqual(self.plan(100.5, 25), ("not strong", []))

    def test_says_how_the_day_before_went_and_filters_nothing(self):
        now = dt.datetime(2026, 12, 8, 15, 35, tzinfo=sc.DE)
        bar = lambda day, hour, o, c: [dt.datetime(2026, 12, day, hour, 0, tzinfo=sc.DE).timestamp(), o, 0, 0, c]
        old, today = [bar(3, 9, 9, 9), bar(3, 17, 9, 5)], [bar(8, 9, 50, 1)]
        ask = lambda rows: sc.rose_before(rows, sc.DE, 540, 1050, now.timestamp())
        self.assertIs(ask(old + [bar(4, 8, 99, 99), bar(4, 9, 10, 9), bar(4, 17, 9, 11), bar(4, 18, 1, 1)] + today), True)
        self.assertIs(ask(old + today), False)
        self.assertIsNone(ask(today))
        order = {"side": 1, "kind": "now", "entry": 101.0, "stop": 100.0, "target": 102.0}
        found = {"asset": "DAX", "rule": "strong", "bid": 100.9, "ask": 101.0, "quote_age_s": 2, "source": "onvista", "orders": [order]}
        for rose, text in ((True, "ayer subió"), (False, "ayer bajó")):
            one = dict(found, rose_before=rose)
            self.assertIn(text, sc.table([one], "es"))
            self.assertIn(text, sc.say("DAX", one, "enter", order, "es"))
        self.assertNotIn("ayer", sc.table([found], "es") + sc.say("DAX", found, "enter", order, "es"))

    def test_needs_fifty_days(self):
        day = dt.datetime(2026, 12, 1, 15, 35, tzinfo=sc.DE).timestamp()
        rows = [[day - 86400 * n - 300, 1, 1, 1, 1.0] for n in range(40, 0, -1)]
        self.assertEqual(sc.strong_plan(rows, sc.DE, day, 2.0), ("bars too old", []))

    def test_trade_ends_at_its_own_hour(self):
        now = dt.datetime(2026, 12, 1, 15, 36, tzinfo=sc.DE).timestamp()
        order = {"side": 1, "kind": "now", "entry": 101.0, "stop": 100.0, "target": 102.0, "until": now + 114 * 60}
        found, s = {"rule": "strong", "bid": 100.9, "ask": 101.0, "source": "onvista", "orders": [order]}, {}
        self.assertEqual([e for e, _ in sc.step(s, found, now)], ["enter"])
        self.assertEqual(sc.step(s, found, now + 113 * 60), [])
        self.assertEqual([e for e, _ in sc.step(s, found, now + 114 * 60)], ["time"])
        self.assertEqual(sc.step(s, found, now + 115 * 60), [])


class Morning(unittest.TestCase):
    """Quiet year with a wide last month; every day opens at 100 and is 1% away all morning."""
    DAY = dt.datetime(2026, 12, 1, 9, 0, tzinfo=sc.DE)

    def plan(self, price, minutes, today=(100.0,), wide=3.0, evening=100.0, hour=22):
        rows, daily = [], []
        for n in range(500, 0, -1):
            d = self.DAY - dt.timedelta(n)
            if d.weekday() < 5:
                daily.append([d.timestamp(), 100.0, 100.0 + (wide if n < 30 else 1.0), 100.0, 100.0])
                if n < 40:
                    rows += [[d.timestamp() + 300 * k, 100.0, 101, 99, 101.0] for k in range(102)]
        rows += [[self.DAY.timestamp() + 300 * k, 100.0, c, c, c] for k, c in enumerate(today)]
        at = dt.datetime(2026, 11, 30, hour - 1, 59, 59, tzinfo=sc.DE).isoformat()
        page = {"quoteList": {"list": [{"previousLast": 90, "datetimePreviousLast": "2026-11-30T16:50:00+00:00"},
                                       {"previousLast": evening, "datetimePreviousLast": at}]}}
        return sc.morning_plan(rows, daily, page, sc.DE, 540, self.DAY.timestamp() + 60 * minutes, price)

    def test_levels_before_the_first_check(self):
        why, (up, down) = self.plan(100.0, 25, evening=100.4)
        self.assertEqual((why, up["at"], up["side"], down["side"]), (None, "09:30", 1, -1))
        self.assertAlmostEqual(up["level"], 100.4 * 1.015)
        self.assertAlmostEqual(down["level"], 100 * 0.985)
        self.assertAlmostEqual(up["risk"], 3.0)
        self.assertAlmostEqual(up["reach"], 9.0)

    def test_enters_at_the_check_with_the_live_price(self):
        self.assertEqual([(o["side"], o["level"]) for o in self.plan(102.0, 31)[1]], [(1, None)])
        self.assertEqual([(o["side"], o["level"]) for o in self.plan(98.0, 61)[1]], [(-1, None)])
        self.assertEqual({o["at"] for o in self.plan(100.0, 31)[1]}, {"10:00"})

    def test_a_check_gone_is_read_from_the_bars(self):
        self.assertEqual(self.plan(103.0, 50, [100.0] * 5 + [102.0]), ("signal passed", []))
        self.assertEqual(self.plan(103.0, 40)[1][0]["at"], "10:00")  # its bar is not here yet

    def test_reasons_to_stay_out(self):
        self.assertEqual(self.plan(102.0, 31, wide=0.9), ("calm market", []))
        self.assertEqual(self.plan(102.0, 31, hour=18), ("no evening price", []))
        self.assertEqual(self.plan(102.0, 31, today=()), ("bars too old", []))
        self.assertEqual(self.plan(100.0, 200, [100.0] * 38), ("no setup", []))


class Impulse(unittest.TestCase):
    """Two flat days of one-minute bars with a range of 1, then today's closes."""
    DAY = dt.datetime(2026, 11, 24, 9, 30, tzinfo=NY).timestamp()

    def plan(self, closes, late=5, more=0):
        rows = [[self.DAY - 86400 + 60 * k, 100, 100.5, 99.5, 100.0] for k in range(390)]
        rows += [[self.DAY + 60 * k, c, c + 0.5, c - 0.5, c] for k, c in enumerate(closes)]
        return sc.impulse_plan(rows, NY, 570, 960, self.DAY + 60 * (len(closes) + more) + late)

    def test_goes_with_the_impulse_when_it_starts(self):
        for side in (1, -1):
            why, (o,) = self.plan([100.0] * 30 + [100.0 + side * 9.5])
            self.assertEqual((why, o["side"], o["hold_min"]), (None, side, 55))
            usual = (19 + 10.0) / 20  # the last bar spans from the close before it to its own far end
            self.assertAlmostEqual(o["risk"], 10 * usual)
            self.assertAlmostEqual(o["reach"], 20 * usual)

    def test_stays_out(self):
        self.assertEqual(self.plan([100.0] * 30 + [108.9]), ("no setup", []))
        self.assertEqual(self.plan([100.0] * 30 + [109.5] * 4), ("no setup", []))  # started four minutes ago
        self.assertEqual(self.plan([100.0] * 10 + [109.5]), ("no setup", []))  # twenty minutes of the same day
        self.assertEqual(self.plan([100.0] * 30 + [109.5], more=4), ("bars too old", []))
        self.assertEqual(self.plan([100.0] * 340 + [109.5]), ("outside its hours", []))

    def test_watch_takes_each_signal_once(self):
        now, s = self.DAY + 3600, {}
        order = {"side": 1, "kind": "now", "entry": 101.0, "target": 120.0, "stop": 90.0, "hold_min": 55, "signal": now - 60}

        def step(price, at, *orders):
            return [e for e, _ in sc.step(s, {"rule": "impulse", "bid": price - 1, "ask": price + 1, "source": "onvista", "orders": list(orders)}, at)]
        self.assertEqual(step(100, now, order), ["enter"])
        self.assertEqual(step(80, now + 60), ["stopped"])
        self.assertEqual(step(80, now + 90, order), [])
        self.assertEqual(step(80, now + 600, dict(order, signal=now + 540, stop=60.0)), ["enter"])
        self.assertEqual(step(80, now + 600 + 3300), ["time"])


class Size(unittest.TestCase):
    def test_every_stop_loses_the_same_euros(self):
        near, far = {"entry": 100.0, "stop": 99.0}, {"entry": 100.0, "stop": 102.0}
        self.assertEqual(sc.size("NASDAQ", near, "es", (10000, 0.5)), "833 € en knock-out de 6x (arriesga 50 €)")
        self.assertEqual(sc.size("NASDAQ", far, "en", (10000, 0.5)), "417 € in a 6x knock-out (risks 50 €)")
        self.assertEqual(sc.size("GOLD", far, "es", (10000, 0.5)), "694 € en knock-out de 3,6x (arriesga 50 €)")
        self.assertEqual(sc.size("NVDA", far, "es", (10000, 1)), "5.000 € (arriesga 100 €)")

    def test_never_over_five_times_the_capital(self):
        self.assertEqual(sc.size("NVDA", {"entry": 100.0, "stop": 99.94}, "es", (1000, 1)), "5.000 € (arriesga 3 €)")


class Watch(unittest.TestCase):
    T = dt.datetime(2026, 11, 23, 11, 0, tzinfo=NY).timestamp()

    def found(self, price, orders=(), rule="yesterday"):
        return {"rule": rule, "bid": price - 1, "ask": price + 1, "source": "onvista", "orders": list(orders)}

    def order(self, **more):
        return dict({"side": 1, "kind": "stop", "entry": 110.0, "target": 120.0, "stop": 100.0, "valid_min": 30, "hold_min": 120}, **more)

    def names(self, events):
        return [e for e, _ in events]

    def test_wait_enter_and_gain(self):
        s = {}
        self.assertEqual(self.names(sc.step(s, self.found(105, [self.order()]), self.T)), ["wait"])
        self.assertEqual(sc.step(s, self.found(106, [self.order()]), self.T + 60), [])  # said once
        (event, trade), = sc.step(s, self.found(111), self.T + 120)  # crossed: the rule no longer lists it
        self.assertEqual((event, trade["entry"], trade["target"], trade["stop"]), ("enter", 112, 122.0, 102.0))
        self.assertEqual(sc.step(s, self.found(115, [self.order()]), self.T + 180), [])
        self.assertEqual(self.names(sc.step(s, self.found(123), self.T + 240)), ["target"])

    def test_old_order_dies_and_time_runs_out(self):
        s = {}
        sc.step(s, self.found(105, [self.order()]), self.T)
        self.assertEqual(sc.step(s, self.found(111), self.T + 1900), [])
        s = {}
        sc.step(s, self.found(111, [self.order(kind="now")]), self.T)
        self.assertEqual(self.names(sc.step(s, self.found(111), self.T + 7200)), ["time"])

    def test_noise_enters_once_a_day_and_keeps_the_open_as_stop(self):
        s, now = {}, self.order(kind="now", at="17:00")
        waiting = self.order(kind="check", at="17:00")
        del waiting["valid_min"], waiting["hold_min"], now["valid_min"], now["hold_min"]
        self.assertEqual(self.names(sc.step(s, self.found(115, [waiting], "noise"), self.T - 60)), ["wait"])  # not before its time
        (event, trade), = sc.step(s, self.found(115, [now], "noise"), self.T)
        self.assertEqual((event, trade["stop"]), ("enter", 100.0))
        self.assertEqual(self.names(sc.step(s, self.found(99), self.T + 60)), ["stopped"])
        self.assertEqual(sc.step(s, self.found(115, [now], "noise"), self.T + 120), [])

    def test_says_when_it_is_blind_and_when_it_sees_again(self):
        s, none = {}, {"rule": "noise", "why": "x"}
        self.assertEqual([self.names(sc.step(s, none, self.T)) for _ in range(4)], [[], [], ["blind"], []])
        self.assertEqual(self.names(sc.step(s, self.found(100), self.T)), ["back"])

    def test_spare_price_moves_with_the_etf(self):
        quote = {"market": {"name": "A"}, "codeQualityPrice": "RLT", "last": 1000.0, "bid": 1000.0, "ask": 1000.0,
                 "datetimeLast": dt.datetime.fromtimestamp(self.T, dt.timezone.utc).isoformat()}
        rows = [[self.T - 300, 0, 0, 0, 49.0], [self.T, 0, 0, 0, 50.0], [self.T + 1200, 0, 0, 0, 51.0]]
        self.assertAlmostEqual(sc.spare_quote({"quote": quote}, ("A",), rows, self.T + 1300)["last"], 1020.0)
        self.assertIsNone(sc.spare_quote({"quote": quote}, ("A",), rows, self.T + 3000))


class Live(unittest.TestCase):
    def setUp(self):
        self.rows = flat_days(6)[:78 * 5 + 12]
        self.now = self.rows[-1][0] + 300 + 60
        iso = lambda t: dt.datetime.fromtimestamp(t, dt.timezone.utc).isoformat()
        self.quote = {"market": {"name": "UBS Indikation"}, "codeQualityPrice": "RLT", "last": 10000.0, "bid": 9999.0, "ask": 10001.0,
                      "datetimeLast": iso(self.now - 20), "previousLast": 10000.0, "datetimePreviousLast": iso(self.rows[78 * 5 - 1][0] + 300)}

    def look(self, name="SP500"):
        with mock.patch.object(sc.sig, "fetch", return_value={}), mock.patch.object(sc.sig, "bars", return_value=self.rows), \
                mock.patch.object(sc.sig, "onvista_page", return_value={}), mock.patch.object(sc.sig, "onvista_live", return_value={"quote": self.quote}):
            return sc.look(name, self.now)

    def test_levels_are_in_onvista_prices(self):
        r = self.look()
        self.assertEqual([(o["side"], o["kind"]) for o in r["orders"]], [(1, "stop"), (-1, "stop")])
        buy, sell = r["orders"]
        self.assertAlmostEqual(buy["entry"], 10050.0)
        self.assertAlmostEqual(sell["entry"], 9950.0)
        self.assertTrue(buy["stop"] < buy["entry"] < buy["target"] and sell["target"] < sell["entry"] < sell["stop"])
        self.assertIn("si pierde 9.950,0", sc.table([r], "es"))

    def test_delayed_old_or_other_market_is_discarded(self):
        for key, bad in (("codeQualityPrice", "DLY"), ("market", {"name": "Spotpreis"}),
                         ("datetimeLast", dt.datetime.fromtimestamp(self.now - 600, dt.timezone.utc).isoformat())):
            keep, self.quote[key] = self.quote[key], bad
            with mock.patch.object(sc, "spare_quote", return_value=None):
                self.assertEqual(self.look()["why"], "no real-time price", key)
            self.quote[key] = keep

    def test_no_signal_when_something_is_wrong(self):
        self.quote["bid"], self.quote["ask"] = 10299.0, 10301.0
        self.assertEqual(self.look()["why"], "prices do not match")
        self.now += 1800
        self.quote["datetimeLast"] = dt.datetime.fromtimestamp(self.now, dt.timezone.utc).isoformat()
        self.assertEqual(self.look()["why"], "bars too old")
        self.now += 5 * 3600
        self.quote["datetimeLast"] = dt.datetime.fromtimestamp(self.now, dt.timezone.utc).isoformat()
        self.assertEqual(self.look()["why"], "outside its hours")

    def test_the_data_service_wins_and_the_page_fills_the_gaps(self):
        q = lambda name, last: {"market": {"name": name}, "last": last}
        page = {"instrument": {"entityType": "INDEX", "entityValue": "1"}, "quote": q("A", 1), "quoteList": {"list": [q("B", 2)]}}
        answer = mock.MagicMock()
        answer.__enter__.return_value.read.return_value = b'{"quote": {"market": {"name": "A"}, "last": 9}}'
        with mock.patch.object(sc.sig, "onvista_page", return_value=page):
            with mock.patch.object(sc.sig.urllib.request, "urlopen", return_value=answer):
                self.assertEqual([x["last"] for x in sc.sig.onvista_live("x")["quoteList"]["list"]], [9, 2])
            with mock.patch.object(sc.sig.urllib.request, "urlopen", side_effect=OSError):
                self.assertIs(sc.sig.onvista_live("x"), page)

    def test_unknown_exchange(self):
        self.assertEqual(sc.look("7203.T")["why"], "unknown hours")


if __name__ == "__main__":
    unittest.main()
