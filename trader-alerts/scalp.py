#!/usr/bin/env python3
"""Scalping orders, long and short, with their backtest (trader-alerts).

    python3 scalp.py                          # the six markets
    python3 scalp.py DAX NVDA SAP.DE          # some of them, or any stock
    python3 scalp.py --lang es --json

The price comes from onvista and must be real time: without a
quote from the last three minutes the asset is discarded. The levels come from
Yahoo five-minute bars of something that moves the same and arrives fresh (an
ETF, or the DAX with its 15 minutes of delay, which the backtest also has),
scaled to the onvista price. One rule per market: the best on the first 60% of
the 60 days to 2026-12-31, among five well-known ones with seven exits each.
The other 40% checks it, and every run repeats both on the latest 60 days.

  ema20      trend (EMA 20, 50 and 200 in order): limit order at the EMA 20
  yesterday  stop orders at the high and the low of the day before
  bollinger  limit order at the band, on the side of the EMA 200
  range30    stop orders at both ends of the first 30 minutes
  noise      NASDAQ only, tested on 1-minute bars from 2016 to 2026: every half
             hour, buy when the price is above its usual distance from the open
             (1.5 times the 14-day average at that hour), sell short when it is
             below; only when days are wide; out at the open price, at the
             target or at the close
  (another one, back to the VWAP, lost everywhere and is not here)

A market whose rule loses in either part is marked "do not trade". The best of
35 tries on 60 days can win by luck, so a pass means "on trial". Read only.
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
    "SP500": ("index", "S-P-500-Index-4359526", ("UBS Indikation",), "SPY", 1, NY, 570, 960, 2.0e-4, "range30", (1.5, 2, 24)),
    "DAX": ("index", "DAX-Index-20735", ("UBS Indikation", LS[0]), "^GDAXI", 3, DE, 540, 1050, 1.0e-4, "yesterday", (2, 1, 24)),
    "GOLD": ("rohstoffe", "Goldpreis-1472977", LS, "GLD", 1, NY, 570, 960, 1.5e-4, "ema20", (2, 1.5, 24)),
    "SILVER": ("rohstoffe", "Silberpreis-1431157", LS, "SLV", 1, NY, 570, 960, 7e-4, "bollinger", (3, 1, 24)),
    "BRENT": ("rohstoffe", "Oelpreis-Brent-5389904", LS, "BNO", 1, NY, 570, 960, 4e-4, "range30", (3, 1, 24)),
}
# band in average moves, days of the average, smallest average day range, target in average day ranges, minutes a signal lives
NOISE = (1.5, 14, 0.0114, 0.75, 10)
# chosen on 2016 to 2021 (first part) and checked on 2022 to 2026-11-25; on 2005 to 2015, another feed, it made 0.039%
NOISE_BACK = {"trades": 615, "win_pct": 56.4, "avg_pct": 0.121, "parts_avg_pct": [0.140, 0.107], "tradable": True}
MADRID = ZoneInfo("Europe/Madrid")
EURO = (".DE", ".PA", ".AS", ".MI", ".MC", ".BR")
STOCK_RULE, STOCK_COST = ("range30", (3, 1, 24)), 8e-4
# one stock has too few trades to judge the rule, so this is the pool of 60 large US and German stocks, 60 days to 2026-12-31
STOCK_BACK = {"trades": 1961, "win_pct": 47.7, "avg_pct": -0.023, "parts_avg_pct": [-0.003, -0.051], "tradable": False}

TEXT = {
    "en": {"head": ["Asset", "Rule", "Now (real time)", "Signal", "Entry", "Sell with a gain", "Sell with a loss", "Wins", "Average", "Verdict"],
           "ema20": "Pullback to the EMA 20", "yesterday": "Break of yesterday's high or low", "bollinger": "Bollinger band with the trend",
           "range30": "Break of the first 30 minutes", "noise": "Noise area", "check": "if at {at} it is above", "check-1": "if at {at} it is below",
           "ago": "%s (%d s ago)", 1: "Buy (long)", -1: "Sell (short)", "now": "now", "limit": "if it falls to", "limit-1": "if it rises to",
           "stop": "if it breaks above", "stop-1": "if it breaks below", "ok": "On trial: won in both parts",
           "no": "Do not trade: lost in the check", "none": "No signal", "out": "Discarded"},
    "es": {"head": ["Activo", "Estrategia", "Precio ahora (tiempo real)", "Señal", "Entrada", "Salida con ganancia", "Salida con pérdida", "Aciertos",
                    "Resultado medio", "Veredicto"],
           "ema20": "Retroceso a la EMA 20", "yesterday": "Ruptura del máximo o mínimo de ayer",
           "bollinger": "Banda de Bollinger a favor de la tendencia", "range30": "Ruptura de los primeros 30 minutos",
           "noise": "Zona de ruido", "check": "si a las {at} está por encima de", "check-1": "si a las {at} está por debajo de",
           "ago": "%s (hace %d s)", 1: "Comprar (long)", -1: "Vender (short)", "now": "ahora a", "limit": "si baja a", "limit-1": "si sube a",
           "stop": "si supera", "stop-1": "si pierde", "ok": "En prueba: ganó en las dos partes",
           "no": "No operar: perdió en la comprobación", "none": "Sin señal", "out": "Descartado"},
}
WHY = {
    "es": {"no real-time price": "onvista no tiene precio en tiempo real ahora", "bars too old": "las velas llegan con demasiado atraso",
           "outside its hours": "fuera de su horario", "no setup": "ninguna condición se cumple ahora",
           "calm market": "el mercado se mueve poco", "signal passed": "la señal de hoy ya pasó, no entrar tarde",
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


def live_quote(page, names, now):
    """The newest real-time quote of those markets, or None when it is older than three minutes."""
    best = None
    for q in [page.get("quote") or {}] + ((page.get("quoteList") or {}).get("list") or []):
        if (q.get("market") or {}).get("name") in names and q.get("codeQualityPrice") == "RLT" and q.get("last"):
            at = stamp(q["datetimeLast"])
            if now - at <= FRESH and (not best or at > best["time"]):
                best = {"bid": q.get("bid") or q["last"], "ask": q.get("ask") or q["last"], "last": q["last"], "time": at,
                        "before": q.get("previousLast"), "before_time": q.get("datetimePreviousLast")}
    return best


def scale(rows, quote):
    """onvista price over bar price, both at the last quote of the day before, or None."""
    if not quote["before"] or not quote["before_time"]:
        return None
    at = stamp(quote["before_time"])
    past = [r for r in rows if r[0] + BAR <= at + 60]
    return quote["before"] / past[-1][4] if past and at - past[-1][0] < 3600 else None


def look(name, now=None):
    out, known = {"asset": name}, name in MARKETS
    if known:
        kind, page, names, symbol, lag, zone, start, end, cost, rule, exits = MARKETS[name]
    else:
        symbol, lag, cost, (rule, exits) = name, 1, STOCK_COST, STOCK_RULE
        if "." in name and not name.endswith(EURO):
            return dict(out, why="unknown hours")
        zone, start, end = (DE, 540, 1050) if name.endswith(EURO) else (NY, 570, 960)
    out["rule"] = rule
    rows = sig.bars(sig.fetch(symbol, "60d", "5m", known and symbol[0] != "^"))
    if len(rows) < 300:
        return dict(out, why="no bars")
    x = features(rows, zone, start, end)
    if known:
        out["backtest"] = NOISE_BACK if rule == "noise" else judge(backtest(rows, x, rule, exits, cost, lag), sorted({d for d, i in zip(x["day"], x["in"]) if i}))
        quote = live_quote(sig.onvista_live(page, kind), names, now or time.time())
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
    out.update(bid=quote["bid"], ask=quote["ask"], quote_age_s=round(clock - quote["time"]))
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
    price, risk = mid / ratio, exits[0] * x["atr"][i] * ratio
    out["orders"] = []
    for side, kind, level in orders(rows, x, rule, i, i, price):
        entry, how = level * ratio, kind
        if kind == "limit" and (price - level) * side <= 0:
            entry, how = quote["ask"] if side > 0 else quote["bid"], "now"
        out["orders"].append({"side": side, "kind": how, "entry": entry, "stop": entry - side * risk,
                              "target": entry + side * risk * exits[1], "valid_min": VALID * BAR // 60, "hold_min": exits[2] * BAR // 60})
    return out if out["orders"] else dict(out, why="no setup")


def number(v, lang, signed=False):
    s = "{:{}{}.{}f}".format(v, "+" if signed else "", ",", 2 if signed or abs(v) < 1000 else 1)
    return s.translate(str.maketrans(",.", ".,")) if lang == "es" else s


def table(found, lang):
    t = TEXT[lang]
    out = ["| " + " | ".join(t["head"]) + " |", "|" + "---|" * len(t["head"])]
    for r in found:
        b = r.get("backtest") or {"trades": 0}
        stats = ["%.0f%%" % b["win_pct"], number(b["avg_pct"], lang, True) + "%"] if b["trades"] else ["-", "-"]
        verdict = t["ok"] if b.get("tradable") else t["no"]
        now = t["ago"] % (number((r["bid"] + r["ask"]) / 2, lang), r["quote_age_s"]) if "bid" in r else "-"
        rule = t.get(r.get("rule"), "-")
        name = "%s (%s)" % (r["name"], r["asset"]) if "name" in r else r["asset"]
        for o in r.get("orders") or []:
            pct = lambda v: "%s (%s%%)" % (number(v, lang), number(100 * o["side"] * (v / o["entry"] - 1), lang, True))
            how = t.get(o["kind"] + ("-1" if o["side"] < 0 else ""), t[o["kind"]]).format(at=o.get("at", ""))
            out.append("| " + " | ".join([name, rule, now, t[o["side"]], how + " " + number(o["entry"], lang), pct(o["target"]), pct(o["stop"])]
                                         + stats + [verdict]) + " |")
        if not r.get("orders"):
            why = WHY[lang].get(r["why"], r["why"])
            out.append("| " + " | ".join([name, rule, now, "%s: %s" % (t["none"] if "bid" in r else t["out"], why), "-", "-", "-"]
                                         + stats + [verdict]) + " |")
    return "\n".join(out)


def main(argv=None):
    ap = argparse.ArgumentParser(description="Scalping orders with their backtest (trader-alerts).")
    ap.add_argument("assets", nargs="*", help="%s, or any Yahoo stock symbol; default the six markets" % ", ".join(MARKETS))
    ap.add_argument("--lang", choices=sorted(TEXT), default="en")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)

    def one(name):
        name = name.upper()
        try:
            return look(name)
        except (RuntimeError, OSError, KeyError, ValueError, TypeError, AttributeError) as exc:
            return {"asset": name, "why": "%s: %s" % (type(exc).__name__, exc)}

    with ThreadPoolExecutor(3) as pool:
        found = list(pool.map(one, a.assets or MARKETS))
    print(json.dumps(found, indent=1) if a.json else table(found, a.lang))
    return 0 if any("bid" in r for r in found) else 1


if __name__ == "__main__":
    sys.exit(main())
