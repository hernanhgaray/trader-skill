#!/usr/bin/env python3
"""Scalping orders, long and short, with their backtest (trader-alerts).

    python3 scalp.py                          # every market below
    python3 scalp.py DAX NVDA SAP.DE          # some of them, or any stock
    python3 scalp.py --lang es --json
    python3 scalp.py --watch 120 --lang es    # one pass a minute; prints only what changes
    python3 scalp.py --capital 5000 --risk 0.25   # euros, and percent of them lost at the stop

Every order carries its size: the same euros are lost at every stop, so a far
stop means a smaller trade. On 2016 to 2026 that cut the worst fall of all the
rules together from 17% to 12% with about the same gain.

The price comes from onvista and must be real time: without a
quote from the last three minutes the asset is discarded. The levels come from
Yahoo five-minute bars of something that moves the same and arrives fresh (an
ETF, or the DAX with its 15 minutes of delay),
scaled to the onvista price. One rule per market. NASDAQ, GOLD, SILVER, DAX and
BRENT carry the result of years of one-minute bars; for the S&P 500, every run
tests its rule again on the latest 60 days.

  ema20      trend (EMA 20, 50 and 200 in order): limit order at the EMA 20
  yesterday  stop orders at the high and the low of the day before
  bollinger  limit order at the band, on the side of the EMA 200
  range30    stop orders at both ends of the first 30 minutes
  noise      NASDAQ only, tested on 1-minute bars from 2016 to 2026: every half
             hour, buy when the price is above its usual distance from the open
             (1.5 times the 14-day average at that hour), sell short when it is
             below; only when days are wide; out at the open price, at the
             target or at the close
  gap        gold and silver, tested from 2006 to 2026: when New York opens
             below the last close by more than a usual day's range (20 days),
             sell short five minutes later; stop and target at 1.5 usual
             ranges, or out at the close. Silver also needs the gap in gold.
             Buying after a gap up did not hold in the check and is not here.
  strong     DAX only, tested from 2005 to 2026: at 15:35 German time, buy when
             the price is above its level of the day before at that hour by
             more than a usual daily change (20 days) and above its 50-day
             average; stop and target at one usual change, or out at 17:30.
             Selling short on weak days did not hold and is not here.
  morning    DAX-AM, tested from 2007 to 2026: the noise idea on the DAX, every
             half hour from 9:30 to 12:00 German time, only when its days are
             wider than their one-year median; stop at one usual range, target
             at three, or out at 21:55. It needs the price of 22:00 the evening
             before: with the 17:30 close the gain halves.
  impulse    NASDAQ-FAST, on one-minute bars, trades under an hour: when the
             price moves in 20 minutes more than 9 usual minute ranges, go the
             same way; stop at 10 usual minute ranges, target at 20, or out
             after 55 minutes. The weakest rule here: almost nothing from 2005
             to 2015, and nothing on the DAX or the S&P 500. Signals only.

A market whose rule loses in either part is marked "do not trade". The rules
are the best of many tries, so a pass means "on trial". Read only.
"""
import argparse
import datetime as dt
import json
import math
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from zoneinfo import ZoneInfo

import signals as sig

NY, DE = ZoneInfo("America/New_York"), ZoneInfo("Europe/Berlin")
BAR, VALID = 300, 6  # seconds in a bar, bars an order lives
FRESH, LATE_BAR = 180, 25 * 60  # oldest quote and oldest bar that can give a signal, in seconds
LS = ("Lang & Schwarz Indikation", "LS Exchange Indikation")
# onvista page, names of its real-time market, Yahoo bars, their delay in bars, zone, open and close in minutes,
# cost of a round trip, rule, (stop in ATR, target in stops, most bars held)
MARKETS = {
    "NASDAQ": ("index", "NASDAQ-100", ("UBS Indikation",), "QQQ", 1, NY, 570, 960, 2.0e-4, "noise", None),
    "NASDAQ-FAST": ("index", "NASDAQ-100", ("UBS Indikation",), "QQQ", 1, NY, 570, 960, 2.0e-4, "impulse", None),
    "SP500": ("index", "S-P-500-Index-4359526", ("UBS Indikation",), "SPY", 1, NY, 570, 960, 2.0e-4, "range30", (1.5, 2, 24)),
    "DAX": ("index", "DAX-Index-20735", ("UBS Indikation", LS[0]), "^GDAXI", 3, DE, 540, 1050, 1.0e-4, "strong", None),
    "DAX-AM": ("index", "DAX-Index-20735", ("UBS Indikation", LS[0]), "^GDAXI", 3, DE, 540, 1050, 1.0e-4, "morning", None),
    "GOLD": ("rohstoffe", "Goldpreis-1472977", LS, "GLD", 1, NY, 570, 960, 1.5e-4, "gap", None),
    "SILVER": ("rohstoffe", "Silberpreis-1431157", LS, "SLV", 1, NY, 570, 960, 5e-4, "gap", None),
    "BRENT": ("rohstoffe", "Oelpreis-Brent-5389904", LS, "BNO", 1, NY, 570, 960, 4e-4, "range30", (3, 1, 24)),
}
# band in average moves, days of the average, smallest average day range, target in average day ranges, minutes a signal lives
NOISE = (1.5, 14, 0.0114, 0.75, 10)
# chosen on 2016 to 2021 (first part) and checked on 2022 to 2026-11-25; on 2005 to 2015, another feed, it made 0.039%
# smallest gap, stop and target in usual day ranges, days of that average, minutes a signal lives
GAP = (1.0, 1.5, 1.5, 20, 15)
# minute of the check, least rise and exits in usual daily changes, days of that change, days of the average, minutes a signal lives
STRONG = (935, 1.0, 1.0, 20, 50, 5)
# band in average moves, days of the averages, days of the median range, stop and target in usual ranges, last check, minutes a signal lives
MORNING = (1.5, 14, 250, 1.0, 3.0, 180, 3)
# minutes of the move, least move in usual minute ranges, minutes of that average, stop and target in usual minute ranges,
# most minutes held, last minute to enter, minutes a signal lives
IMPULSE = (20, 9, 20, 10, 20, 55, 330, 3)
BACK = {
    "NASDAQ": {"trades": 615, "win_pct": 56.4, "avg_pct": 0.121, "parts_avg_pct": [0.140, 0.107], "tradable": True},
    # 2005 to 2015, another feed that had no part in the choice, and 2016 to 2026
    "NASDAQ-FAST": {"trades": 3598, "win_pct": 47.6, "avg_pct": 0.016, "parts_avg_pct": [0.005, 0.034], "tradable": True, "weak": True},
    # chosen on 2006 to 2014, checked on 2015 to 2026
    "GOLD": {"trades": 409, "win_pct": 52.3, "avg_pct": 0.105, "parts_avg_pct": [0.142, 0.083], "tradable": True},
    "SILVER": {"trades": 242, "win_pct": 52.5, "avg_pct": 0.214, "parts_avg_pct": [0.181, 0.235], "tradable": True},
    # 2005 to 2014 and 2015 to 2026
    "DAX": {"trades": 596, "win_pct": 56.0, "avg_pct": 0.056, "parts_avg_pct": [0.062, 0.052], "tradable": True},
    # 2007 to 2014 and 2015 to 2026
    "DAX-AM": {"trades": 789, "win_pct": 54.0, "avg_pct": 0.140, "parts_avg_pct": [0.216, 0.083], "tradable": True},
    # WTI, for want of long Brent bars: 2005 to 2014 and 2015 to 2020
    "BRENT": {"trades": 2950, "win_pct": 49.0, "avg_pct": -0.010, "parts_avg_pct": [-0.002, -0.027], "tradable": False},
}
# usual leverage of the knock-outs for each market, to turn the size into the amount to pay; five times the capital at most
LEVERAGE, MOST = {"NASDAQ": 6, "NASDAQ-FAST": 6, "DAX": 5, "DAX-AM": 5, "GOLD": 3.6, "SILVER": 3}, 5
WATCHED = ("NASDAQ", "NASDAQ-FAST", "GOLD", "SILVER", "DAX", "DAX-AM")  # the ones whose rule won in both parts
MADRID = ZoneInfo("Europe/Madrid")
EURO = (".DE", ".PA", ".AS", ".MI", ".MC", ".BR")
STOCK_RULE, STOCK_COST = ("range30", (3, 1, 24)), 8e-4
# one stock has too few trades to judge the rule, so this is the pool of 60 large US and German stocks, 60 days to 2026-12-31
STOCK_BACK = {"trades": 1961, "win_pct": 47.7, "avg_pct": -0.023, "parts_avg_pct": [-0.003, -0.051], "tradable": False}

TEXT = {
    "en": {"head": ["Asset", "Rule", "Now (real time)", "Signal", "Entry", "Sell with a gain", "Sell with a loss", "Size", "Wins", "Average", "Verdict"],
           "ema20": "Pullback to the EMA 20", "yesterday": "Break of yesterday's high or low", "bollinger": "Bollinger band with the trend",
           "range30": "Break of the first 30 minutes", "noise": "Noise area", "gap": "Short after a big gap down", "strong": "Buy a strong day", "morning": "Morning noise area", "impulse": "Strong impulse, under an hour", "check": "if at {at} it is above", "check-1": "if at {at} it is below",
           "ago": "%s (%d s ago)", 1: "Buy (long)", -1: "Sell (short)", "now": "now", "limit": "if it falls to", "limit-1": "if it rises to",
           "stop": "if it breaks above", "stop-1": "if it breaks below", "ok": "On trial: won in both parts", "weak": "Signal only, no real money: weak before 2016",
           "no": "Do not trade: lost in the check", "none": "No signal", "out": "Discarded", "enter": "ENTER NOW", "wait": "Get ready:", "target": "reached the gain exit at", "stopped": "hit the loss exit at",
           "time": "time is up, close at", "blind": "no live price for three passes", "back": "the live price is back", "started": "watching",
           "size": "%s € (risks %s €)", "ko": "%s € in a %sx knock-out (risks %s €)", "finished": "End of the watch: %d passes, %d entries",
           "before": {True: "the day before rose: it won 61% of those", False: "the day before fell: it won 48% of those, take care"}},
    "es": {"head": ["Activo", "Estrategia", "Precio ahora (tiempo real)", "Señal", "Entrada", "Salida con ganancia", "Salida con pérdida", "Monto", "Aciertos",
                    "Resultado medio", "Veredicto"],
           "ema20": "Retroceso a la EMA 20", "yesterday": "Ruptura del máximo o mínimo de ayer",
           "bollinger": "Banda de Bollinger a favor de la tendencia", "range30": "Ruptura de los primeros 30 minutos",
           "noise": "Zona de ruido", "gap": "Vender tras un hueco grande a la baja", "strong": "Comprar en día muy fuerte", "morning": "Zona de ruido de la mañana", "impulse": "Impulso fuerte, menos de una hora", "check": "si a las {at} está por encima de", "check-1": "si a las {at} está por debajo de",
           "ago": "%s (hace %d s)", 1: "Comprar (long)", -1: "Vender (short)", "now": "ahora a", "limit": "si baja a", "limit-1": "si sube a",
           "stop": "si supera", "stop-1": "si pierde", "ok": "En prueba: ganó en las dos partes", "weak": "Solo aviso, sin dinero real: floja antes de 2016",
           "no": "No operar: perdió en la comprobación", "none": "Sin señal", "out": "Descartado", "enter": "ENTRAR AHORA", "wait": "Preparar:", "target": "llegó a la salida con ganancia en",
           "stopped": "tocó la salida con pérdida en", "time": "se acabó el tiempo, cerrar a", "blind": "sin precio en vivo hace tres pasadas",
           "back": "volvió el precio en vivo", "started": "vigilando", "size": "%s € (arriesga %s €)", "ko": "%s € en knock-out de %sx (arriesga %s €)",
           "finished": "Fin de la vigilancia: %d pasadas, %d entradas",
           "before": {True: "ayer subió: ganó el 61% de esas veces", False: "ayer bajó: ganó el 48% de esas veces, más cuidado"}},
}
WHY = {
    "es": {"no real-time price": "onvista no tiene precio en tiempo real ahora", "bars too old": "las velas llegan con demasiado atraso",
           "outside its hours": "fuera de su horario", "no setup": "ninguna condición se cumple ahora",
           "calm market": "el mercado se mueve poco", "no gap": "no abrió con un hueco grande a la baja", "not strong": "el día no viene muy fuerte", "no evening price": "falta el precio de las 22:00 de ayer", "signal passed": "la señal de hoy ya pasó, no entrar tarde",
           "prices do not match": "los precios de las dos fuentes no coinciden", "no bars": "no hay velas", "unknown hours": "no conozco el horario de esa bolsa"},
    "en": {},
}


def features(rows, zone, start, end):
    """Everything the rules need at each bar; averages use all bars, sessions only the trading hours."""
    x = {k: [] for k in ("atr", "e20", "e50", "e200", "ma", "sd", "k", "left", "day", "high", "low", "in")}
    e = {20: rows[0][4], 50: rows[0][4], 200: rows[0][4]}
    atr, day, first, hi, lo, before = rows[0][2] - rows[0][3], None, 0, 0, 0, (None, None)
    for i, (t, o, h, l, c) in enumerate(rows):
        prev = rows[i - 1][4] if i else c
        tr = max(h - l, abs(h - prev), abs(l - prev))
        atr = max(atr + (min(tr, 5 * atr) - atr) / 14, c * 1e-5)
        for n in e:
            e[n] += 2 / (n + 1) * (c - e[n])
        win = [r[4] for r in rows[max(0, i - 19):i + 1]]
        mean = sum(win) / len(win)
        at = dt.datetime.fromtimestamp(t, zone)
        minute, inside = at.hour * 60 + at.minute, False
        if start <= minute < end:
            inside = True
            if at.date() != day:
                before, day, first, hi, lo = (hi, lo) if day else (None, None), at.date(), i, h, l
            hi, lo = max(hi, h), min(lo, l)
        for k, v in zip(x, (atr, e[20], e[50], e[200], mean, math.sqrt(max(0, sum((w - mean) ** 2 for w in win) / len(win))),
                            i - first if inside else 0, end - minute, at.date(), before[0], before[1], inside)):
            x[k].append(v)
    return x


def orders(rows, x, rule, i, j, price):
    """[(side, kind, level)] seen at bar i, with the levels of bar j when the bars arrive late."""
    atr, e200 = x["atr"][j], x["e200"][j]
    if rule == "ema20":
        side = 1 if x["e20"][j] > x["e50"][j] > e200 else -1 if x["e20"][j] < x["e50"][j] < e200 else 0
        return [(side, "limit", x["e20"][j])] if side and (price - x["e20"][j]) * side > -0.5 * atr else []
    if rule == "bollinger":
        side = 1 if price > e200 else -1
        level = x["ma"][j] - side * 2 * x["sd"][j]
        return [(side, "limit", level)] if (price - level) * side > -atr else []
    if rule == "yesterday":
        hi, lo = x["high"][i], x["low"][i]
    else:
        k = x["k"][i]
        if not 6 + i - j <= k < 36:
            return []
        first = rows[i - k:i - k + 6]
        hi, lo = max(r[2] for r in first), min(r[3] for r in first)
    if hi is None:
        return []
    return [(1, "stop", hi)] * (price < hi) + [(-1, "stop", lo)] * (price > lo)


def noise_plan(rows, zone, start, end, now):
    """What the noise rule says now, in bar prices: a reason, or the orders with stop, target and check time."""
    band, days, wide, reach, alive = NOISE
    at, by_day = dt.datetime.fromtimestamp(now, zone), {}
    for row in rows:
        when = dt.datetime.fromtimestamp(row[0], zone)
        minute = when.hour * 60 + when.minute - start
        if 0 <= minute < end - start and row[0] + BAR <= now:
            by_day.setdefault(when.date(), {})[minute + BAR // 60] = row  # keyed by the minute the bar closes
    today = by_day.pop(at.date(), {})
    full = [by_day[d] for d in sorted(by_day) if len(by_day[d]) >= 74][-days:]  # short days have no usual distance
    if len(full) < days or BAR // 60 not in today:
        return "bars too old", []
    wideness = sum((max(b[2] for b in s.values()) - min(b[3] for b in s.values())) / s[min(s)][1] for s in full) / days
    if wideness <= wide:
        return "calm market", []
    first, before = today[BAR // 60][1], by_day[max(by_day)]
    before, passed = before[max(before)][4], at.hour * 60 + at.minute - start
    for check in range(30, 361, 30):
        usual = [abs(s[check][4] / s[min(s)][1] - 1) for s in full if check in s]
        move = band * sum(usual) / len(usual)
        levels = {1: max(first, before) * (1 + move), -1: min(first, before) * (1 - move)}
        if passed >= check:
            if check not in today:
                return "bars too old", []
            close = today[check][4]
            side = 1 if close > levels[1] else -1 if close < levels[-1] else 0
            if side and passed - check > alive:
                return "signal passed", []
            if not side:
                continue
            levels = {side: None}
        clock = dt.datetime.combine(at.date(), dt.time(), zone) + dt.timedelta(minutes=start + check)
        return None, [{"side": s, "level": v, "stop": first, "reach": reach * wideness * first,
                       "at": clock.astimezone(MADRID).strftime("%H:%M")} for s, v in levels.items()]
    return "no setup", []


def gap_plan(series, zone, start, end, now):
    """The gap rule for the first of these bar series; every one of them must have opened with the gap."""
    least, stop, target, days, alive = GAP
    at, usual = dt.datetime.fromtimestamp(now, zone), []
    for rows in series:
        by_day = {}
        for row in rows:
            when = dt.datetime.fromtimestamp(row[0], zone)
            if start <= when.hour * 60 + when.minute < end:
                by_day.setdefault(when.date(), []).append(row)
        today = by_day.pop(at.date(), None)
        past = [by_day[d] for d in sorted(by_day)][-days:]
        opening = dt.datetime.combine(at.date(), dt.time(), zone) + dt.timedelta(minutes=start)
        if not today or today[0][0] != opening.timestamp() or len(past) < days:
            return "bars too old", []
        wide = sum((max(r[2] for r in s) - min(r[3] for r in s)) / s[0][1] for s in past) / days
        if today[0][1] / past[-1][-1][4] - 1 >= -least * wide:
            return "no gap", []
        usual.append(wide * today[0][1])
    if at.hour * 60 + at.minute - start > alive:
        return "signal passed", []
    return None, [{"side": -1, "risk": stop * usual[0], "reach": target * usual[0]}]


def strong_plan(rows, zone, now, price):
    """The strong-day rule in bar prices: a reason, or the buy order with its level before the check and None at it."""
    check, least, reach, days, average, alive = STRONG
    at, past = dt.datetime.fromtimestamp(now, zone), []
    for row in rows:
        when = dt.datetime.fromtimestamp(row[0], zone)
        if when.hour * 60 + when.minute == check - BAR // 60 and when.date() < at.date():
            past.append(row[4])
    if len(past) < max(average - 1, days + 1):
        return "bars too old", []
    moves = [b / a - 1 for a, b in zip(past[-days - 1:], past[-days:])]
    mean = sum(moves) / days
    usual = math.sqrt(sum((m - mean) ** 2 for m in moves) / (days - 1))
    level = max(past[-1] * (1 + least * usual), sum(past[1 - average:]) / (average - 1))
    minute = at.hour * 60 + at.minute
    if minute > check + alive:
        return "signal passed" if price > level else "not strong", []
    if minute >= check and price <= level:
        return "not strong", []
    midnight = dt.datetime.combine(at.date(), dt.time(), zone)
    return None, [{"side": 1, "level": None if minute >= check else level, "risk": reach * usual,
                   "at": (midnight + dt.timedelta(minutes=check)).astimezone(MADRID).strftime("%H:%M")}]


def rose_before(rows, zone, start, end, now):
    """Whether the session before today closed above its open; None when flat or unknown. For information, it filters nothing."""
    today, last = dt.datetime.fromtimestamp(now, zone).date(), []
    for row in rows:
        when = dt.datetime.fromtimestamp(row[0], zone)
        if when.date() < today and start <= when.hour * 60 + when.minute < end:
            if last and last[0][0] != when.date():
                last = []
            last.append((when.date(), row[1], row[4]))
    return None if not last or last[-1][2] == last[0][1] else last[-1][2] > last[0][1]


def impulse_plan(rows, zone, start, end, now):
    """The impulse rule on one-minute bars: a reason, or the order with its distances in bar prices."""
    span, least, days, stop, target, hold, last, alive = IMPULSE
    at, s = dt.datetime.fromtimestamp(now, zone), []
    for t, o, h, l, c in rows:
        when = dt.datetime.fromtimestamp(t, zone)
        minute = when.hour * 60 + when.minute - start
        if 0 <= minute < end - start and t + 60 <= now:
            wide = h - l if minute == 0 or not s else max(h, s[-1][2]) - min(l, s[-1][2])
            s.append((when.date(), minute, c, wide, t))
    if at.hour * 60 + at.minute - start > last:
        return "outside its hours", []
    if len(s) < 2 * span + days or now - s[-1][4] - 60 > 60 * alive:
        return "bars too old", []

    def usual(i):
        return sum(x[3] for x in s[i - days + 1:i + 1]) / days

    def side(i):
        move, need = s[i][2] - s[i - span][2], least * usual(i - span)
        return 1 if move > need else -1 if move < -need else 0

    for i in range(len(s) - 1, len(s) - 1 - alive, -1):
        if now - s[i][4] - 60 > 60 * alive or s[i][0] != at.date() or s[i][1] < span:
            break
        way = side(i)
        if way and way != side(i - 1):  # only the minute it starts; an impulse from the night before is not new
            return None, [{"side": way, "risk": stop * usual(i), "reach": target * usual(i), "hold_min": hold, "signal": s[i][4]}]
    return "no setup", []


def evening_price(page, day):
    """Price of 22:00 German time on the evening of that day or later, from any market that stops then."""
    for q in (page.get("quoteList") or {}).get("list") or []:
        if q.get("previousLast") and q.get("datetimePreviousLast"):
            at = dt.datetime.fromtimestamp(stamp(q["datetimePreviousLast"]), DE)
            if at.date() >= day and 1310 <= at.hour * 60 + at.minute <= 1325:
                return q["previousLast"]
    return None


def morning_plan(rows, daily, page, zone, start, now, price):
    """The morning rule: a reason, or the orders. Checks already gone are read from the bars, which come 15 minutes late."""
    band, days, long, stop, target, last, alive = MORNING
    at, by_day = dt.datetime.fromtimestamp(now, zone), {}
    for row in rows:
        when = dt.datetime.fromtimestamp(row[0], zone)
        by_day.setdefault(when.date(), {})[when.hour * 60 + when.minute - start + BAR // 60] = row
    today = by_day.pop(at.date(), {})
    full = [by_day[d] for d in sorted(by_day) if BAR // 60 in by_day[d] and last in by_day[d]][-days:]
    ranges = [(r[2] - r[3]) / r[1] for r in daily if dt.datetime.fromtimestamp(r[0], zone).date() < at.date()]
    if BAR // 60 not in today or len(full) < days or len(ranges) < days + long:
        return "bars too old", []
    usual = sum(ranges[-days:]) / days
    past = sorted(sum(ranges[j - days:j]) / days for j in range(len(ranges) - long, len(ranges)))
    if usual <= (past[long // 2 - 1] + past[long // 2]) / 2:
        return "calm market", []
    evening = evening_price(page, max(by_day))
    if not evening:
        return "no evening price", []
    first, passed = today[BAR // 60][1], at.hour * 60 + at.minute - start
    midnight = dt.datetime.combine(at.date(), dt.time(), zone)
    for check in range(30, last + 1, 30):
        move = band * sum(abs(s[check][4] / s[BAR // 60][1] - 1) for s in full if check in s) / sum(check in s for s in full)
        levels = {1: max(first, evening) * (1 + move), -1: min(first, evening) * (1 - move)}
        if passed >= check:
            live = passed - check <= alive
            close = price if live else today[check][4] if check in today else None
            side = 0 if close is None else 1 if close > levels[1] else -1 if close < levels[-1] else 0
            if side and not live:
                return "signal passed", []
            if not side:
                continue
            levels = {side: None}
        clock = midnight + dt.timedelta(minutes=start + check)
        return None, [{"side": s, "level": v, "risk": stop * usual * first, "reach": target * usual * first,
                       "at": clock.astimezone(MADRID).strftime("%H:%M")} for s, v in levels.items()]
    return "no setup", []


def trade(rows, x, i, found, atr, exits, cost):
    """(last bar, return after costs) of the first order filled in the bars after i, or None."""
    stop_atr, ratio, hold = exits
    for j in range(i + 1, min(i + 1 + VALID, len(rows))):
        if x["day"][j] != x["day"][i] or x["left"][j] < 20:
            return None
        o, h, l = rows[j][1:4]
        for side, kind, level in found:
            beyond = (o - level) * side
            if beyond <= 0 if kind == "limit" else beyond >= 0:
                entry = o
            elif l <= level if (side > 0) == (kind == "limit") else h >= level:
                entry = level
            else:
                continue
            stop, target = entry - side * stop_atr * atr, entry + side * stop_atr * ratio * atr
            for m in range(j, len(rows)):
                o, h, l, c = rows[m][1:]
                if (l <= stop) if side > 0 else (h >= stop):  # when one bar touches both, count the stop
                    out = stop if m == j or (o - stop) * side > 0 else o
                # on the entry bar the target only counts when the close confirms it
                elif ((h >= target) if side > 0 else (l <= target)) and (m > j or (c - target) * side >= 0):
                    out = target
                elif (m - j >= hold or m + 1 >= len(rows) or x["day"][m + 1] != x["day"][m] or x["left"][m] <= 5):
                    out = c
                else:
                    continue
                return m, side * (out / entry - 1) - cost
    return None


def backtest(rows, x, rule, exits, cost, lag):
    out, free = [], 215
    for i in range(215, len(rows)):
        if i < free or not x["in"][i] or x["left"][i] <= 45 or x["k"][i] < 1 or x["k"][i] % VALID:
            continue
        found = orders(rows, x, rule, i, i - lag, rows[i][4])
        done = trade(rows, x, i, found, x["atr"][i - lag], exits, cost)
        if done:
            out.append((x["day"][i], done[1]))
            free = done[0] + 1
    return out


def judge(trades, days):
    """Average of the part that picked the rule and of the part that checks it; both must win."""
    if not trades:
        return {"trades": 0, "win_pct": None, "avg_pct": None, "parts_avg_pct": None, "tradable": False}
    cut = days[int(len(days) * 0.6)]
    avg = [100 * sum(p) / len(p) if p else 0.0 for p in ([r for d, r in trades if d < cut], [r for d, r in trades if d >= cut])]
    return {"trades": len(trades), "win_pct": round(100 * sum(r > 0 for _, r in trades) / len(trades), 1),
            "avg_pct": round(100 * sum(r for _, r in trades) / len(trades), 3), "parts_avg_pct": [round(a, 3) for a in avg],
            "tradable": len(trades) >= 30 and min(avg) > 0}


def stamp(text):
    return dt.datetime.fromisoformat(text.replace("Z", "+00:00")).timestamp()


def live_quote(page, names, now, oldest=FRESH):
    """The newest real-time quote of those markets, or None when it is older than three minutes."""
    best = None
    for q in [page.get("quote") or {}] + ((page.get("quoteList") or {}).get("list") or []):
        if (q.get("market") or {}).get("name") in names and q.get("codeQualityPrice") == "RLT" and q.get("last"):
            at = stamp(q["datetimeLast"])
            if now - at <= oldest and (not best or at > best["time"]):
                best = {"bid": q.get("bid") or q["last"], "ask": q.get("ask") or q["last"], "last": q["last"], "time": at,
                        "before": q.get("previousLast"), "before_time": q.get("datetimePreviousLast")}
    return best


def spare_quote(page, names, rows, now):
    """Plan B when onvista has gone quiet: its last real-time price, moved as much as the ETF has moved since."""
    last = live_quote(page, names, now, 26 * 3600)
    if not last or not rows or now - rows[-1][0] > BAR + FRESH:
        return None
    then = [r for r in rows if r[0] <= last["time"] < r[0] + 2 * BAR]
    if not then:
        return None
    price = last["last"] * rows[-1][4] / then[-1][4]
    return dict(last, bid=price, ask=price, last=price, time=max(rows[-1][0], now - 60), spare=True)


def scale(rows, quote):
    """onvista price over bar price, both at the last quote of the day before, or None."""
    if not quote["before"] or not quote["before_time"]:
        return None
    at = stamp(quote["before_time"])
    past = [r for r in rows if r[0] + BAR <= at + 60]
    return quote["before"] / past[-1][4] if past and at - past[-1][0] < 3600 else None


def recent_bars(symbol, extended, memory, span="60d", size="5m"):
    """Sixty days of bars, or five days of one minute; while watching, only today is read again."""
    old = memory.get("bars")
    if not old:
        memory["bars"] = sig.bars(sig.fetch(symbol, span, size, extended))
        return memory["bars"]
    new = sig.bars(sig.fetch(symbol, "1d", size, extended))
    if new:
        memory["bars"] = [r for r in old if r[0] < new[0][0]] + new
    return memory["bars"]


def look(name, now=None, memory=None):
    memory = {} if memory is None else memory
    out, known = {"asset": name}, name in MARKETS
    if known:
        kind, page, names, symbol, lag, zone, start, end, cost, rule, exits = MARKETS[name]
    else:
        symbol, lag, cost, (rule, exits) = name, 1, STOCK_COST, STOCK_RULE
        if "." in name and not name.endswith(EURO):
            return dict(out, why="unknown hours")
        zone, start, end = (DE, 540, 1050) if name.endswith(EURO) else (NY, 570, 960)
    out["rule"] = rule
    rows = recent_bars(symbol, known and symbol[0] != "^", memory, *(("5d", "1m") if rule == "impulse" else ()))
    if len(rows) < 300:
        return dict(out, why="no bars")
    x = features(rows, zone, start, end)
    if known:
        memory["back"] = memory.get("back") or (BACK.get(name) or judge(backtest(rows, x, rule, exits, cost, lag), sorted({d for d, i in zip(x["day"], x["in"]) if i})))
        out["backtest"] = memory["back"]
        if time.time() - memory.get("page_time", 0) > 300:  # onvista stores its pages that long
            memory["page"], memory["page_time"] = sig.onvista_page(page, kind), time.time()
        prices = sig.onvista_live(page, kind, memory["page"])
        quote = live_quote(prices, names, now or time.time())
        if not quote and symbol[0] != "^":
            quote = spare_quote(prices, names, rows, now or time.time())
        ratio = 1.0 if symbol[0] == "^" else quote and scale(rows, quote)
    else:
        out["backtest"] = STOCK_BACK
        meta = sig.fetch(name, "5d", "1d")["meta"]
        out["name"] = meta.get("longName") or name
        ratio = 1 / sig.eur_rates([meta["currency"]])[0][meta["currency"]]
        home = rows[-1][4] * ratio
        quote = sig.onvista_quote(name, sig.german_ticker(name, out["name"], home), home, sig.onvista_live)
        quote = quote if quote and (now or time.time()) - quote["time"] <= FRESH else None
    if not quote:
        return dict(out, why="no real-time price")
    clock, i = now or time.time(), len(rows) - 1
    out.update(bid=quote["bid"], ask=quote["ask"], quote_age_s=round(clock - quote["time"]), source="ETF" if quote.get("spare") else "onvista")
    at = dt.datetime.fromtimestamp(clock, zone)
    if at.weekday() > 4 or not start + 5 <= at.hour * 60 + at.minute < end - (20 if rule == "noise" else 45):
        return dict(out, why="outside its hours")
    if clock - rows[i][0] - BAR > LATE_BAR or x["day"][i] != at.date() or not x["in"][i]:
        return dict(out, why="bars too old")
    mid = (quote["bid"] + quote["ask"]) / 2
    if not ratio or abs(rows[i][4] * ratio / mid - 1) > 0.01:
        return dict(out, why="prices do not match")
    if rule == "noise":
        why, plan = noise_plan(rows, zone, start, end, clock)
        for o in plan:
            side, stop = o["side"], o["stop"] * ratio
            entry = o["level"] * ratio if o["level"] else quote["ask"] if side > 0 else quote["bid"]
            if (entry - stop) * side > 0:
                out.setdefault("orders", []).append({"side": side, "kind": "check" if o["level"] else "now", "at": o["at"], "entry": entry,
                                                     "stop": stop, "target": entry + side * o["reach"] * ratio, "hold": "until the close"})
        return out if out.get("orders") else dict(out, why=why or "no setup")
    if rule == "impulse":
        why, plan = impulse_plan(rows, zone, start, end, clock)
        for o in plan:
            side = o["side"]
            entry = quote["ask"] if side > 0 else quote["bid"]
            out["orders"] = [{"side": side, "kind": "now", "entry": entry, "stop": entry - side * o["risk"] * ratio,
                              "target": entry + side * o["reach"] * ratio, "hold_min": o["hold_min"], "signal": o["signal"]}]
        return out if plan else dict(out, why=why)
    if rule == "morning":
        if "daily" not in memory:
            memory["daily"] = sig.bars(sig.fetch(symbol, "2y", "1d"))
        why, plan = morning_plan(rows, memory["daily"], prices, zone, start, clock, mid)
        close = dt.datetime.combine(at.date(), dt.time(21, 55), zone).timestamp()
        for o in plan:
            side = o["side"]
            entry = o["level"] or (quote["ask"] if side > 0 else quote["bid"])
            out.setdefault("orders", []).append({"side": side, "kind": "check" if o["level"] else "now", "at": o["at"], "entry": entry,
                                                 "stop": entry - side * o["risk"], "target": entry + side * o["reach"], "until": close,
                                                 "hold": "until 21:55"})
        return out if plan else dict(out, why=why)
    if rule == "strong":
        why, plan = strong_plan(rows, zone, clock, mid / ratio)
        out["rose_before"] = rose_before(rows, zone, start, end, clock)
        close = dt.datetime.combine(at.date(), dt.time(end // 60, end % 60), zone).timestamp()
        for o in plan:
            entry = o["level"] * ratio if o["level"] else quote["ask"]
            out["orders"] = [{"side": 1, "kind": "check" if o["level"] else "now", "at": o["at"], "entry": entry, "stop": entry * (1 - o["risk"]),
                              "target": entry * (1 + o["risk"]), "until": close, "hold": "until 17:30"}]
        return out if plan else dict(out, why=why)
    if rule == "gap":
        series = [rows] if name == "GOLD" else [rows, recent_bars("GLD", True, memory.setdefault("gold", {}))]
        why, plan = gap_plan(series, zone, start, end, clock)
        for o in plan:
            entry = quote["bid"]
            out["orders"] = [{"side": -1, "kind": "now", "entry": entry, "stop": entry + o["risk"] * ratio,
                              "target": entry - o["reach"] * ratio, "hold": "until the close"}]
        return out if plan else dict(out, why=why)
    price, risk = mid / ratio, exits[0] * x["atr"][i] * ratio
    out["orders"] = []
    for side, kind, level in orders(rows, x, rule, i, i, price):
        entry, how = level * ratio, kind
        if kind == "limit" and (price - level) * side <= 0:
            entry, how = quote["ask"] if side > 0 else quote["bid"], "now"
        out["orders"].append({"side": side, "kind": how, "entry": entry, "stop": entry - side * risk,
                              "target": entry + side * risk * exits[1], "valid_min": VALID * BAR // 60, "hold_min": exits[2] * BAR // 60})
    return out if out["orders"] else dict(out, why="no setup")


def reached(order, bid, ask):
    """Whether the price now fills a waiting order. A noise level only counts at its check time, which look() handles."""
    price = ask if order["side"] > 0 else bid
    return {"now": True, "stop": (price - order["entry"]) * order["side"] >= 0,
            "limit": (price - order["entry"]) * order["side"] <= 0}.get(order["kind"], False)


def step(state, found, clock):
    """One pass of the watch over one asset: the events since the pass before."""
    if "bid" not in found:
        state["blind"] = state.get("blind", 0) + 1
        return [("blind", None)] if state["blind"] == 3 else []
    events = [("back", None)] if state.get("blind", 0) >= 3 else []
    state["blind"], bid, ask = 0, found["bid"], found["ask"]
    trade = state.get("trade")
    if trade:
        price = bid if trade["side"] > 0 else ask
        why = ("target" if (price - trade["target"]) * trade["side"] >= 0 else "stopped" if (price - trade["stop"]) * trade["side"] <= 0
               else "time" if clock >= trade["until"] else None)
        if why:
            state["trade"], state["waiting"], state["last"] = None, [], clock
            events.append((why, dict(trade, exit=price)))
        return events
    day = dt.datetime.fromtimestamp(clock, NY).date()
    fresh, noise, daily = found.get("orders") or [], found["rule"] == "noise", found["rule"] in ("noise", "gap", "strong", "morning")
    if daily and state.get("done") == day:
        return events
    # an order given in an earlier pass may have been crossed since, which removes it from the new list
    for order in [o for o in state.get("waiting") or [] if o["dies"] > clock] + fresh:
        if order.get("signal") and order["signal"] <= state.get("last", 0):  # traded already, or it came during a trade
            continue
        if reached(order, bid, ask):
            entry = ask if order["side"] > 0 else bid
            moved = entry - order["entry"]
            close = dt.datetime.combine(day, dt.time(15, 55), NY).timestamp()
            trade = dict(order, entry=entry, target=order["target"] + moved, stop=order["stop"] + (0 if noise else moved),
                         until=order.get("until") or close if daily else clock + 60 * order["hold_min"])
            state.update(trade=trade, waiting=[], done=day, last=clock)
            return events + [("enter", trade)]
    fresh = [] if found["rule"] == "impulse" else fresh  # it never waits: taken above or gone
    new = [(o["side"], o.get("at"), o["kind"]) for o in fresh]
    if fresh and new != state.get("told"):
        events += [("wait", o) for o in fresh]
    if fresh:
        state["told"] = new
        state["waiting"] = [dict(o, dies=clock + 60 * o.get("valid_min", 30)) for o in fresh]
    return events


def size(name, order, lang, money):
    """What to pay so that the stop loses the chosen euros, spread aside."""
    capital, risk = money
    full = min(capital * risk / 100 / abs(order["stop"] / order["entry"] - 1), MOST * capital)
    lost = number(full * abs(order["stop"] / order["entry"] - 1), lang, whole=True)
    k = LEVERAGE.get(name)
    return (TEXT[lang]["ko"] % (number(full / k, lang, whole=True), ("%g" % k).replace(".", "," if lang == "es" else "."), lost) if k
            else TEXT[lang]["size"] % (number(full, lang, whole=True), lost))


def say(name, found, event, order, lang, money=(10000, 0.5)):
    t, n = TEXT[lang], lambda v: number(v, lang)
    if order is None:
        return "%s: %s" % (name, t[event])
    if event in ("target", "stopped", "time"):
        return "%s: %s %s (%s%%)" % (name, t[event], n(order["exit"]), number(100 * order["side"] * (order["exit"] / order["entry"] - 1), lang, True))
    how = "" if event == "enter" else t.get(order["kind"] + ("-1" if order["side"] < 0 else ""), t.get(order["kind"], "")).format(at=order.get("at", ""))
    return "%s: %s %s %s %s | %s %s | %s %s | %s %s | %s" % (name, t[event], t[order["side"]], how, n(order["entry"]), t["head"][5], n(order["target"]),
                                                     t["head"][6], n(order["stop"]), t["head"][7], size(name, order, lang, money), found["source"]) + (
        " | " + t["before"][found["rose_before"]] if found.get("rose_before") is not None else "")


def watch(names, minutes, lang, every=60, money=(10000, 0.5)):
    memory, states, end, passes, seen = {n: {} for n in names}, {n: {} for n in names}, time.time() + 60 * minutes, 0, 0
    while time.time() < end:
        began = time.time()
        with ThreadPoolExecutor(3) as pool:
            found = list(pool.map(lambda n: safe_look(n, memory[n]), names))
        passes += 1
        for name, one in zip(names, found):
            if passes == 1:
                print("%s: %s" % (name, TEXT[lang]["started"] if "bid" in one else WHY[lang].get(one["why"], one["why"])), flush=True)
            for event, order in step(states[name], one, time.time()):
                seen += event == "enter"
                print(dt.datetime.now(MADRID).strftime("%H:%M ") + say(name, one, event, order, lang, money), flush=True)
        time.sleep(max(1, min(every - (time.time() - began), end - time.time())))
    print(TEXT[lang]["finished"] % (passes, seen), flush=True)


def safe_look(name, memory=None):
    try:
        return look(name, memory=memory)
    except (RuntimeError, OSError, KeyError, ValueError, TypeError, AttributeError) as exc:
        return {"asset": name, "why": "%s: %s" % (type(exc).__name__, exc)}


def number(v, lang, signed=False, whole=False):
    s = "{:{}{}.{}f}".format(v, "+" if signed else "", ",", 0 if whole else 2 if signed or abs(v) < 1000 else 1)
    return s.translate(str.maketrans(",.", ".,")) if lang == "es" else s


def table(found, lang, money=(10000, 0.5)):
    t = TEXT[lang]
    out = ["| " + " | ".join(t["head"]) + " |", "|" + "---|" * len(t["head"])]
    for r in found:
        b = r.get("backtest") or {"trades": 0}
        stats = ["%.0f%%" % b["win_pct"], number(b["avg_pct"], lang, True) + "%"] if b["trades"] else ["-", "-"]
        verdict = t["weak"] if b.get("weak") else t["ok"] if b.get("tradable") else t["no"]
        now = t["ago"] % (number((r["bid"] + r["ask"]) / 2, lang), r["quote_age_s"]) if "bid" in r else "-"
        rule = t.get(r.get("rule"), "-") + (" (%s)" % t["before"][r["rose_before"]] if r.get("rose_before") is not None else "")
        name = "%s (%s)" % (r["name"], r["asset"]) if "name" in r else r["asset"]
        for o in r.get("orders") or []:
            pct = lambda v: "%s (%s%%)" % (number(v, lang), number(100 * o["side"] * (v / o["entry"] - 1), lang, True))
            how = t.get(o["kind"] + ("-1" if o["side"] < 0 else ""), t[o["kind"]]).format(at=o.get("at", ""))
            out.append("| " + " | ".join([name, rule, now, t[o["side"]], how + " " + number(o["entry"], lang), pct(o["target"]), pct(o["stop"]), size(r["asset"], o, lang, money)]
                                         + stats + [verdict]) + " |")
        if not r.get("orders"):
            why = WHY[lang].get(r["why"], r["why"])
            out.append("| " + " | ".join([name, rule, now, "%s: %s" % (t["none"] if "bid" in r else t["out"], why), "-", "-", "-", "-"]
                                         + stats + [verdict]) + " |")
    return "\n".join(out)


def main(argv=None):
    ap = argparse.ArgumentParser(description="Scalping orders with their backtest (trader-alerts).")
    ap.add_argument("assets", nargs="*", help="%s, or any Yahoo stock symbol; default all these markets" % ", ".join(MARKETS))
    ap.add_argument("--lang", choices=sorted(TEXT), default="en")
    ap.add_argument("--watch", type=int, metavar="MINUTES", help="look once a minute and print only what changes")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--capital", type=float, default=10000, help="euros set aside for this (default 10000)")
    ap.add_argument("--risk", type=float, default=0.5, help="percent of the capital lost at a stop (default 0.5)")
    a = ap.parse_args(argv)
    if a.capital <= 0 or not 0 < a.risk <= 2:
        ap.error("--capital must be positive and --risk between 0 and 2")
    money = (a.capital, a.risk)

    names = [n.upper() for n in a.assets] or list(MARKETS)
    if a.watch:
        watch([n.upper() for n in a.assets] or list(WATCHED), a.watch, a.lang, money=money)
        return 0
    with ThreadPoolExecutor(3) as pool:
        found = list(pool.map(safe_look, names))
    print(json.dumps(found, indent=1) if a.json else table(found, a.lang, money))
    return 0 if any("bid" in r for r in found) else 1


if __name__ == "__main__":
    sys.exit(main())
