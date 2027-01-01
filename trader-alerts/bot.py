#!/usr/bin/env python3
"""Paper bot: follows every strategy of this folder live, writes each trade down and reports (trader-alerts).

    python3 bot.py watch --minutes 115 --lang es     # the six scalping rules, one pass a minute
    python3 bot.py bell --minutes 115 --lang es      # waits, prints the next signals or exits, and ends
    python3 bot.py swing signals.json --lang es      # opens and closes the swing trades; file from signals.py --json --gettex
    python3 bot.py note 6098.T "Esperar"             # a remark on an open trade
    python3 bot.py until 20:00                       # no scalping entry after that, Madrid time; open trades run on
    python3 bot.py status
    python3 bot.py report --lang es --html day.html  # today and since the start, real against backtest

No money and no orders: it never talks to a broker. A scalping trade enters at
the live ask (or bid) of the index on onvista and leaves at the live bid (or
ask) of the first pass that reaches an exit, so the delay of a minute is in the
result. It also reads the bid and ask of a real knock-out at both moments,
which gives the euros a person would have made, spread included.
A swing enters at the gettex ask while its home market is open, never over the
limit of the signal, and leaves at its stop, its target or after 60 sessions,
on the 15-minute bars of its home market less half the gettex spread.
When the watch was off, its open trades are followed on bars and marked
"rebuilt"; signals that came while it was off are lost, and the report says
how much of each rule's hours was really watched.

Everything lives in one file (--state, default trader/state/bot.json).
"""
import argparse
import contextlib
import datetime as dt
import fcntl
import html
import json
import os
import sys
import time
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor

import scalp as sc
import signals as sig

MADRID, NY, DE = sc.MADRID, sc.NY, sc.DE
SWING_EUR, ENOUGH = 1000, 100  # euros in each swing trade, closed trades before a result says something
# minutes of the day when each rule can give an entry
WINDOW = {"NASDAQ": (NY, 600, 930), "NASDAQ-FAST": (NY, 591, 901), "GOLD": (NY, 575, 585), "SILVER": (NY, 575, 585),
          "DAX": (DE, 935, 940), "DAX-AM": (DE, 570, 723)}
# a knock-out for each market and side: ISIN, leverage and price on 2026-12-30. The leverage follows the price.
KNOCKOUT = {("NASDAQ", 1): ("DE000UN6P5Z8", 6.2, 42.16), ("NASDAQ", -1): ("DE000GW79M16", 5.7, 4.6),
            ("DAX", 1): ("DE000GV53033", 4.4, 60.34), ("DAX", -1): ("DE000GN1KZB8", 4.4, 60.36),
            ("GOLD", -1): ("DE000UR2J7D4", 3.6, 92.0), ("SILVER", -1): ("DE000GW3FXM5", 3.0, 12.87)}
ISSUERS = ("gettex", "Goldman Sachs", "UniCredit Bank GmbH")
SCALABLE = "https://de.scalable.capital/broker/security?isin="
ASIA = (".T", ".KS", ".KQ", ".HK", ".NS")
ORDER = ("NASDAQ", "NASDAQ-FAST", "GOLD", "SILVER", "DAX", "DAX-AM", "low", "strong")
TEXT = {
    "es": {"NASDAQ": "Nasdaq, zona de ruido", "NASDAQ-FAST": "Nasdaq impulso, menos de 1 hora", "GOLD": "Oro short", "SILVER": "Plata short",
           "DAX": "DAX 15:35", "DAX-AM": "DAX de mañana", "low": "Swing, mercado en caída", "strong": "Swing, mercado subiendo",
           "title": "Bot de señales", "rules": ["Estrategia", "Hoy", "Abiertas", "Cerradas", "Aciertos: real / prueba", "Resultado medio: real / prueba", "€ hoy", "€ total", "Vigilado hoy"],
           "trades": ["Entrada", "Estrategia", "Activo", "Dirección", "Precio de entrada", "Salida o ahora", "Estado", "Resultado", "Knock-out", "€"],
           1: "Comprar (long)", -1: "Vender (short)", "open": "abierta", "target": "llegó a la ganancia", "stopped": "tocó la pérdida", "time": "se acabó el tiempo",
           "void": "sin cierre, no cuenta", "rebuilt": " (reconstruida)", "none": "Sin operaciones hoy.", "ko": "Knock-out %s (%sx) a %s €, spread equivalente %s%%, poner %s €: %s",
           "wide": " | SPREAD ALTO, no conviene", "noko": "sin precio del knock-out", "in": "COMPRA SWING %s (%s) a %s € | vender con ganancia %s € | vender con pérdida %s €",
           "out": "%s: %s, %s%%, %s €", "high": "%s: no se entra, gettex pide %s € y el máximo es %s €", "stop": "La vigilancia se detuvo: volver a lanzarla.",
           "over": "Scalping terminado por hoy. No volver a lanzar watch ni bell hasta el próximo día de bolsa.", "busy": "ya hay una vigilancia en marcha", "split": "%s: salto de precio raro (¿división de acciones?), revisar a mano",
           "few": "Sin dinero real. Hacen falta unas %d operaciones cerradas por estrategia para sacar conclusiones." % ENOUGH,
           "total": "Total desde el %s: %s € en %d operaciones cerradas (scalping %s €, swing %s €).", "today": "Hoy, %s: %s €, %d entradas, %d cierres.", "all": "Todas las operaciones",
           "curve": "Resultado acumulado en euros, operaciones cerradas", "empty": "Todavía no hay operaciones cerradas.", "scalp": "Scalping", "swing": "Swing", "day": "Hoy y abiertas"},
    "en": {"NASDAQ": "Nasdaq noise area", "NASDAQ-FAST": "Nasdaq impulse, under an hour", "GOLD": "Gold short", "SILVER": "Silver short",
           "DAX": "DAX 15:35", "DAX-AM": "DAX morning", "low": "Swing, falling market", "strong": "Swing, rising market",
           "title": "Signal bot", "rules": ["Strategy", "Today", "Open", "Closed", "Wins: real / backtest", "Average: real / backtest", "€ today", "€ total", "Watched today"],
           "trades": ["Entered", "Strategy", "Asset", "Side", "Entry price", "Exit or now", "State", "Result", "Knock-out", "€"],
           1: "Buy (long)", -1: "Sell (short)", "open": "open", "target": "hit the gain", "stopped": "hit the loss", "time": "time ran out",
           "void": "no exit known, not counted", "rebuilt": " (rebuilt)", "none": "No trades today.", "ko": "Knock-out %s (%sx) at %s €, equivalent spread %s%%, pay %s €: %s",
           "wide": " | WIDE SPREAD, better not", "noko": "no knock-out price", "in": "SWING BUY %s (%s) at %s € | sell with a gain %s € | sell with a loss %s €",
           "out": "%s: %s, %s%%, %s €", "high": "%s: no entry, gettex asks %s € and the limit is %s €", "stop": "The watch stopped: start it again.",
           "over": "Scalping is over for today. Do not start watch or bell again until the next trading day.", "busy": "a watch is already running", "split": "%s: odd price jump (a split?), check by hand",
           "few": "No real money. It takes about %d closed trades per strategy to conclude anything." % ENOUGH,
           "total": "Total since %s: %s € in %d closed trades (scalping %s €, swing %s €).", "today": "Today, %s: %s €, %d entries, %d exits.", "all": "All trades",
           "curve": "Running result in euros, closed trades", "empty": "No closed trades yet.", "scalp": "Scalping", "swing": "Swing", "day": "Today and open"},
}


@contextlib.contextmanager
def book(path):
    """The journal under a lock; what changes inside is saved at the end."""
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    with open(path + ".lock", "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        b = {"version": 1, "started": dt.datetime.now(MADRID).strftime("%Y-%m-%d"), "trades": [], "events": [], "told": 0, "states": {}, "cover": {},
             "expected": {}, "beat": 0}
        if os.path.exists(path):
            with open(path, encoding="utf-8") as fh:
                b.update(json.load(fh))
        yield b
        with open(path + ".new", "w", encoding="utf-8") as fh:
            json.dump(b, fh, indent=1, ensure_ascii=False)
        os.replace(path + ".new", path)


def glance(path):
    """The journal to look at, without the lock: saving swaps whole files."""
    try:
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    except OSError:
        return {"events": [], "told": 0, "beat": 0, "trades": []}


def day_of(t):
    return dt.datetime.fromtimestamp(t, MADRID).strftime("%Y-%m-%d")


def tell(b, clock, text):
    """A line for the bell, kept until it is read."""
    last = b["events"][-1]["n"] if b["events"] else b["told"]
    b["events"] = b["events"][-300:] + [{"n": last + 1, "at": clock, "text": dt.datetime.fromtimestamp(clock, MADRID).strftime("%H:%M ") + text}]


def late(b, clock):
    """True after the hour of the day, Madrid time, set for the last scalping entry."""
    return bool(b.get("until")) and dt.datetime.fromtimestamp(clock, MADRID).strftime("%H:%M") >= b["until"]


def finished(b, clock):
    return late(b, clock) and not any(r["state"] == "open" and r["rule"] in sc.MARKETS for r in b["trades"])


def minutes_of(rule, until, day):
    """Minutes of that day in which the rule can give an entry, before the last hour."""
    zone, first, last = WINDOW[rule]
    if until:
        cut = dt.datetime.combine(dt.date.fromisoformat(day), dt.time.fromisoformat(until), MADRID).astimezone(zone)
        last = min(last, cut.hour * 60 + cut.minute)
    return max(0, last - first)


def pack(state):
    return dict(state, done=state["done"].isoformat()) if state.get("done") else dict(state)


def unpack(state):
    s = dict(state)
    if s.get("done"):
        s["done"] = dt.date.fromisoformat(s["done"])
    if s.get("told"):
        s["told"] = [tuple(x) for x in s["told"]]
    return s


def knockout(name, side, now=None, read=None):
    """Bid, ask and leverage now of the knock-out for that market and side, or None without a fresh price."""
    known = KNOCKOUT.get((name.partition("-")[0], side))
    if not known:
        return None
    isin, leverage, price = known
    try:
        page = (read or ko_page)(isin)
    except (OSError, ValueError, KeyError, StopIteration):
        return None
    fresh = {}
    for q in [page.get("quote")] + ((page.get("quoteList") or {}).get("list") or []):
        where = ((q or {}).get("market") or {}).get("name")
        if where in ISSUERS and q.get("bid") and q.get("ask") and (now or time.time()) - sc.stamp(q.get("datetimeBid") or q["datetimeLast"]) <= sc.FRESH:
            fresh[where] = q
    for where in ISSUERS:
        if where in fresh:
            q = fresh[where]
            return {"isin": isin, "bid": q["bid"], "ask": q["ask"], "where": where, "leverage": round(leverage * price / q["ask"], 2)}
    return None


def ko_page(isin):
    def get(url):
        with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"}), timeout=15) as fh:
            return json.load(fh)
    found = next(x for x in get("https://api.onvista.de/api/v1/instruments/query?limit=5&searchValue=" + isin)["list"] if x.get("isin") == isin)
    return get(sig.ONVISTA_DATA % (found["entityType"], found["entityValue"]))


def amount(order, money):
    """Euros of the market to hold so that the stop loses the chosen risk, as scalp.size does."""
    capital, risk = money
    return min(capital * risk / 100 / abs(order["stop"] / order["entry"] - 1), sc.MOST * capital)


def enter(name, trade, found, ko, clock, money):
    """The journal row of a scalping entry."""
    full = amount(trade, money)
    row = {"id": "%s %s" % (name, dt.datetime.fromtimestamp(clock, MADRID).strftime("%Y-%m-%d %H:%M")), "rule": name, "asset": name, "side": trade["side"],
           "opened": clock, "entry": trade["entry"], "stop": trade["stop"], "target": trade["target"], "until": trade["until"], "state": "open",
           "full_eur": round(full, 2), "source": found.get("source"), "scale": found.get("scale")}
    if found.get("rose_before") is not None:
        row["rose_before"] = found["rose_before"]
    if ko:
        row["ko"] = dict(ko, paid=round(full / ko["leverage"], 2))
    return row


def leave(row, why, price, clock, ko=None, rebuilt=False):
    """Close a row: the result on the market, and in euros with the knock-out when its two prices are known."""
    row.update(state=why, closed=clock, exit=price, ret_pct=round(100 * row["side"] * (price / row["entry"] - 1), 4))
    if rebuilt:
        row["rebuilt"] = True
    row["eur"] = round(row["full_eur"] * row["ret_pct"] / 100, 2)
    if ko and row.get("ko") and ko["isin"] == row["ko"]["isin"]:
        row["ko"]["out"] = ko["bid"]
        row["ko"]["ret_pct"] = round(100 * (ko["bid"] / row["ko"]["ask"] - 1), 3)
        row["eur"] = round(row["ko"]["paid"] * row["ko"]["ret_pct"] / 100, 2)
    return row


def catch_up(row, rows, since, now):
    """What happened to an open trade on the bars from one moment to another: (why, price, time), or None while it lives."""
    k, side, last = row.get("scale") or 1.0, row["side"], None
    for t, o, h, l, c in rows:
        if t < since - 60 or t >= min(now, row["until"]):
            continue
        o, h, l, c = o * k, h * k, l * k, c * k
        if (l if side > 0 else h) * side <= row["stop"] * side:
            return "stopped", min(row["stop"] * side, o * side) * side, t
        if (h if side > 0 else l) * side >= row["target"] * side:
            return "target", row["target"], t
        last = (c, t)
    if now < row["until"]:
        return None
    return ("time", last[0], row["until"]) if last and row["until"] - last[1] <= 1800 else ("void", None, row["until"])


def resume(b, clock, read=None):
    """After a pause, follow every open scalping trade on bars from the last pass to now."""
    for row in b["trades"]:
        if row["state"] != "open" or row["rule"] not in sc.MARKETS or clock - b["beat"] < 180:
            continue
        symbol = sc.MARKETS[row["rule"]][3]
        try:
            rows = (read or (lambda s: sig.bars(sig.fetch(s, "5d", "5m", s[0] != "^"))))(symbol)
        except RuntimeError:
            continue
        end = catch_up(row, rows, max(b["beat"], row["opened"]), clock)
        if not end:
            continue
        why, price, at = end
        if why == "void":
            row.update(state="void", closed=at)
        else:
            leave(row, why, price, at, rebuilt=True)
        state = b["states"].get(row["rule"]) or {}
        state.update(trade=None, waiting=[], last=clock)
        yield row


def euros(row):
    return row.get("eur") or 0.0


def closing(row, t, lang):
    n = lambda v: sc.number(v, lang, True)
    name = row.get("name") or t[row["rule"]]
    if row["state"] == "void":
        return "%s: %s" % (name, t["void"])
    return t["out"] % (name, t[row["state"]] + (t["rebuilt"] if row.get("rebuilt") else ""), n(row["ret_pct"]), n(euros(row)))


def watch(path, minutes, lang, money, every=60):
    t = TEXT[lang]
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    with open(path + ".watch", "w") as alone:
        try:
            fcntl.flock(alone, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            print(t["busy"])
            return 1
        names, memory, end = list(sc.WATCHED), {n: {} for n in sc.WATCHED}, time.time() + 60 * minutes
        with book(path) as b:
            for row in resume(b, time.time()):
                tell(b, time.time(), closing(row, t, lang))
            states = {n: unpack(b["states"].get(n) or {}) for n in names}
            b["beat"] = time.time()
        while time.time() < end:
            began = time.time()
            if finished(glance(path), began):
                print(t["over"])
                return 0
            with ThreadPoolExecutor(3) as pool:
                found = dict(zip(names, pool.map(lambda n: sc.safe_look(n, memory[n]), names)))
            one_pass(path, names, found, states, memory, time.time(), lang, money)
            time.sleep(max(1, min(every - (time.time() - began), end - time.time())))
    return 0


def one_pass(path, names, found, states, memory, clock, lang, money, ko=knockout):
    t, done, closed = TEXT[lang], [], late(glance(path), clock)
    for name in names:
        one = found[name]
        if closed and not states[name].get("trade"):  # open trades run on to their exit
            states[name]["waiting"] = []
            continue
        for event, order in sc.step(states[name], one, clock):
            if event in ("enter", "target", "stopped", "time"):
                done.append((name, event, order, ko(name, order["side"])))
            elif event == "blind" and states[name].get("trade"):
                done.append((name, event, None, None))
    with book(path) as b:
        for name, event, order, quote in done:
            one = found[name]
            if event == "blind":
                tell(b, clock, "%s: %s" % (t[name], sc.TEXT[lang]["blind"]))
            elif event == "enter":
                rows = memory[name].get("bars")
                one["scale"] = 1.0 if sc.MARKETS[name][3][0] == "^" or not rows else order["entry"] / rows[-1][4]
                row = enter(name, order, one, quote, clock, money)
                states[name]["trade"]["id"] = row["id"]
                b["trades"].append(row)
                tell(b, clock, sc.say(name, one, event, order, lang, money))
                tell(b, clock, ko_line(row, t, lang))
            else:
                row = next((r for r in b["trades"] if r["id"] == order.get("id") and r["state"] == "open"), None)
                if row:
                    tell(b, clock, closing(leave(row, event, order["exit"], clock, quote), t, lang))
        for name in names:
            zone, first, last = WINDOW[name]
            at, one = dt.datetime.fromtimestamp(clock, zone), found[name]
            if not closed and at.weekday() < 5 and first <= at.hour * 60 + at.minute < last:
                seen = b["cover"].setdefault(day_of(clock), {}).setdefault(name, 0)
                b["cover"][day_of(clock)][name] = seen + ("bid" in one and one.get("why") not in ("bars too old", "prices do not match"))
            live = next((r for r in b["trades"] if r["rule"] == name and r["state"] == "open"), None)
            if live and "bid" in one:
                live["now"] = one["bid"] if live["side"] > 0 else one["ask"]
        b["states"].update({n: pack(states[n]) for n in names})
        b["beat"] = clock


def ko_line(row, t, lang):
    ko, n = row.get("ko"), lambda v, **k: sc.number(v, lang, **k)
    if not ko:
        return "%s: %s" % (t[row["rule"]], t["noko"])
    spread = 100 * (ko["ask"] - ko["bid"]) / ko["ask"] / ko["leverage"]
    return t["ko"] % (ko["isin"], n(round(ko["leverage"], 1)).rstrip("0").rstrip(",."), n(ko["ask"]), dot(spread, lang), n(ko["paid"], whole=True),
                      SCALABLE + ko["isin"]) + (t["wide"] if spread > 0.1 else "")


def dot(v, lang, digits=3, signed=False):
    s = "{:{}.{}f}".format(v, "+" if signed else "", digits)
    return s.replace(".", ",") if lang == "es" else s


def bell(path, minutes, lang, every=5):
    """Print what is new and end, so that whoever waits for this program wakes up."""
    end, began = time.time() + 60 * minutes, time.time()
    while time.time() < end:
        b = glance(path)
        new, beat = [e for e in b["events"] if e["n"] > b["told"]], b["beat"]
        if new:
            with book(path) as b:
                b["told"] = new[-1]["n"]
            print("\n".join(e["text"] for e in new))
            return 0
        if finished(b, time.time()):
            print(TEXT[lang]["over"])
            return 0
        if time.time() - max(beat, began) > 300:
            print(TEXT[lang]["stop"])
            return 1
        time.sleep(every)
    return 0


def swing(path, r, lang, now=None, read=None, rates=None):
    """Open the swing signals that can be bought now and follow the open ones."""
    now, t, n, out = now or time.time(), TEXT[lang], lambda v: sc.number(v, lang), []
    with book(path) as b:
        live = [x for x in b["trades"] if x["state"] == "open" and x["rule"] in ("low", "strong")]
    with ThreadPoolExecutor(3) as pool:  # outside the lock, the watch must not wait for this
        seen = {x["id"]: p for x, p in zip(live, pool.map(lambda x: prices(x, now, read), live))}
    per_eur = (rates or sig.eur_rates)({x["home"]["currency"] for x in live})[0] if live else {}
    with book(path) as b:
        for rule in ("low", "strong"):
            back = (r.get("backtest") or {}).get(rule)
            if back and back.get("trades"):
                b["expected"][rule] = {k: back[k] for k in ("trades", "win_pct", "avg_pct")}
        for row in b["trades"]:
            rate = per_eur.get(row["home"]["currency"]) if seen.get(row["id"]) and row["state"] == "open" else None
            line = follow(row, now, t, lang, seen[row["id"]], rate) if rate else None
            if line:
                out.append(line)
        missing = [x["asset"] for x in live if not seen.get(x["id"]) or not per_eur.get(x["home"]["currency"])]
        if missing:
            out.append("no data: " + ", ".join(missing))
        for s in r["swing"]:
            mine = [x for x in b["trades"] if x["asset"] == s["symbol"]]
            if (not s["tradable"] or s.get("provisional") or s.get("chased") or "entry_eur" not in s or any(x["state"] == "open" for x in mine)
                    or any(s["signal_day"] <= day_of(x.get("closed") or now) for x in mine)):
                continue
            q = s.get("gettex")
            if not (s["open"] or s["symbol"].endswith(ASIA)) or (q and not q["live"]) or not (q or s["open"]):
                continue
            ask, bid = (q["ask"], q["bid"]) if q else (s["entry_eur"] * (1 + sig.SWING_COST / 2), s["entry_eur"] * (1 - sig.SWING_COST / 2))
            if not s["stop_eur"] < ask <= s["limit_eur"]:
                out.append(t["high"] % (s["name"], n(ask), n(s["limit_eur"])))
                continue
            b["trades"].append({
                "id": "%s %s" % (s["symbol"], day_of(now)), "rule": s["rule"], "asset": s["symbol"], "name": s["name"], "side": 1, "opened": now, "entry": ask,
                "stop": s["stop_eur"], "target": s["target_eur"], "home": {"currency": s["currency"], "stop": s["stop"], "target": s["target"], "price": s["price"]},
                "half_spread_pct": round(50 * (ask - bid) / ask, 4), "signal_day": s["signal_day"], "win_pct": s["win_pct"], "expected_pct": s["expected_pct"],
                "vix": (r.get("vix") or {}).get("price"), "source": "gettex" if q else "Yahoo", "state": "open", "checked": now, "full_eur": SWING_EUR, "now": bid,
                "link": s["tradingview"]})
            out.append(t["in"] % (s["name"], t[s["rule"]], n(ask), n(s["target_eur"]), n(s["stop_eur"])))
    return out


def prices(row, now, read=None):
    try:
        return (read or (lambda s, span, size: sig.bars(sig.fetch(s, span, size))))(row["asset"], "1mo" if now - row["checked"] < 25 * 86400 else "60d", "15m")
    except (RuntimeError, KeyError):
        return None


def follow(row, now, t, lang, bars, rate):
    """One open swing on the 15-minute bars since the last look."""
    home = row["home"]
    net = lambda p: p / rate * (1 - row["half_spread_pct"] / 100)
    for at, o, h, l, c in bars:
        if at < row["checked"] or at + 900 > now:  # the bar of the entry also holds prices from before it
            continue
        if not 0.6 < o / home["price"] < 1.7:
            return t["split"] % row["name"]
        why = "stopped" if l <= home["stop"] else "target" if h >= home["target"] else None
        row["checked"], home["price"], row["now"] = at + 900, c, net(c)
        if not why and day_of(at) != row.get("day"):
            row["day"], row["days"] = day_of(at), row.get("days", 0) + (day_of(at) > day_of(row["opened"]))
            why = "time" if row["days"] >= sig.HOLD else None  # the first bar after 60 sessions
        if why:
            leave(row, why, net({"stopped": min(home["stop"], o), "target": max(home["target"], o), "time": c}[why]), at)
            return closing(row, t, lang)
    return None


def summary(b, today):
    """One dictionary per strategy, in the fixed order."""
    out = []
    for rule in ORDER:
        rows = [r for r in b["trades"] if r["rule"] == rule]
        over = [r for r in rows if r["state"] in ("target", "stopped", "time")]
        back = sc.BACK.get(rule) or b["expected"].get(rule) or {}
        watched = None
        if rule in WINDOW:
            span = minutes_of(rule, b.get("until"), today)
            watched = min(100.0, 100.0 * (b["cover"].get(today) or {}).get(rule, 0) / span) if span else None
        out.append({"rule": rule, "today": sum(day_of(r["opened"]) == today for r in rows), "open": sum(r["state"] == "open" for r in rows), "closed": len(over),
                    "win": 100.0 * sum(r["ret_pct"] > 0 for r in over) / len(over) if over else None, "avg": sum(r["ret_pct"] for r in over) / len(over) if over else None,
                    "back_win": back.get("win_pct"), "back_avg": back.get("avg_pct"), "watched": watched,
                    "eur_today": sum(euros(r) for r in over if day_of(r["closed"]) == today), "eur": sum(euros(r) for r in over)})
    return out


def rule_cells(s, t, lang):
    pct = lambda v, digits=0, signed=False: "-" if v is None else dot(v, lang, digits, signed) + "%"
    money = lambda v: sc.number(v, lang, True)
    return [t[s["rule"]], str(s["today"]), str(s["open"]), str(s["closed"]), "%s / %s" % (pct(s["win"]), pct(s["back_win"])),
            "%s / %s" % (pct(s["avg"], 2, True), pct(s["back_avg"], 2, True)), money(s["eur_today"]), money(s["eur"]), pct(s["watched"])]


def trade_cells(r, t, lang):
    n = lambda v: sc.number(v, lang)
    swing_ = r["rule"] in ("low", "strong")
    unit = " €" if swing_ else ""
    state, last = r["state"], r.get("exit") or r.get("now")
    ret = r.get("ret_pct") if state != "open" else 100 * r["side"] * (last / r["entry"] - 1) if last else None
    eur = r.get("eur") if state != "open" else r["full_eur"] * ret / 100 if ret is not None else None
    ko = (r.get("ko") or {}).get("ret_pct")
    return [dt.datetime.fromtimestamp(r["opened"], MADRID).strftime("%d/%m %H:%M"), t[r["rule"]], r.get("name") or r["asset"].partition("-")[0], t[r["side"]],
            n(r["entry"]) + unit, n(last) + unit if last else "-", t[state] + (t["rebuilt"] if r.get("rebuilt") else "") + (" | " + r["note"] if r.get("note") else ""),
            dot(ret, lang, 2, True) + "%" if ret is not None else "-", dot(ko, lang, 2, True) + "%" if ko is not None else "-",
            sc.number(eur, lang, True) if eur is not None else "-"]


def lines(b, today, lang):
    """The two sentences on top of the report."""
    t, n = TEXT[lang], lambda v: sc.number(v, lang, True)
    over = [r for r in b["trades"] if r["state"] in ("target", "stopped", "time")]
    part = lambda keep: sum(euros(r) for r in over if (r["rule"] in sc.MARKETS) == keep)
    now = [r for r in over if day_of(r["closed"]) == today]
    shown = lambda d: dt.date.fromisoformat(d).strftime("%d/%m/%Y")
    return [t["today"] % (shown(today), n(sum(map(euros, now))), sum(day_of(r["opened"]) == today for r in b["trades"]), len(now)),
            t["total"] % (shown(b["started"]), n(part(True) + part(False)), len(over), n(part(True)), n(part(False)))]


def of_today(b, today):
    return [r for r in b["trades"] if r["state"] == "open" or today in (day_of(r["opened"]), day_of(r.get("closed") or r["opened"]))]


def markdown(b, today, lang):
    t, out = TEXT[lang], lines(b, today, lang)
    row = lambda cells: "| " + " | ".join(c.replace("|", "/") for c in cells) + " |"
    table = lambda head, body: [row(head), "|" + "---|" * len(head)] + [row(c) for c in body]
    out += [""] + table(t["rules"], [rule_cells(s, t, lang) for s in summary(b, today)]) + [""]
    now = of_today(b, today)
    return "\n".join(out + (table(t["trades"], [trade_cells(r, t, lang) for r in now]) if now else [t["none"]]) + ["", t["few"]])


CSS = """
:root{color-scheme:light dark;--bg:#fff;--ink:#191919;--ink2:#666;--rule:#e4e4e4;--s1:#257de0;--s2:#f47230}
@media(prefers-color-scheme:dark){:root:not([data-theme=light]){--bg:#191919;--ink:#efefef;--ink2:#9c9c9c;--rule:#383838;--s1:#338ced;--s2:#e76624}}
:root[data-theme=dark]{color-scheme:dark;--bg:#191919;--ink:#efefef;--ink2:#9c9c9c;--rule:#383838;--s1:#338ced;--s2:#e76624}
:root[data-theme=light]{color-scheme:light}
*{box-sizing:border-box;min-width:0}body{margin:0;background:var(--bg);color:var(--ink);font:16px/1.5 Inter,system-ui,sans-serif}
main{max-width:1240px;margin:auto;padding:32px 16px 56px}h1{font-size:20px;margin:0;font-weight:600}h2{font-size:20px;margin:40px 0 8px}
.big{font-size:clamp(44px,9vw,84px);line-height:1.05;font-weight:300;margin:12px 0}p{margin:4px 0;max-width:70ch}.soft{color:var(--ink2)}
.scroll{overflow-x:auto}table{border-collapse:collapse;width:100%;font-size:13px;font-variant-numeric:tabular-nums}
th,td{text-align:right;padding:9px 6px;border-bottom:1px solid var(--rule);white-space:nowrap}th{color:var(--ink2);font-weight:500}
th.l,td.l{text-align:left}td:first-child{position:sticky;left:0;background:var(--bg)}
svg{display:block;width:100%;height:280px;margin-top:8px}svg text{font-size:13px;fill:var(--ink)}svg .g{stroke:var(--rule)}svg .a{fill:var(--ink2)}
.tip{min-height:24px;font-size:14px;color:var(--ink2)}@media(max-width:600px){table{font-size:13px}td:first-child{max-width:36vw;white-space:normal}}
"""
JS = """{
const svg=document.querySelector('svg');if(svg){const D=JSON.parse(svg.dataset.p),tip=svg.nextElementSibling;
const el=(n,a,x)=>{const e=document.createElementNS('http://www.w3.org/2000/svg',n);for(const k in a)e.setAttribute(k,a[k]);if(x)e.textContent=x;svg.append(e);return e};
const draw=()=>{svg.replaceChildren();const W=svg.clientWidth,H=280,R=W-96,all=D.flatMap(s=>s.p.map(q=>q[1])).concat(0),lo=Math.min(...all),hi=Math.max(...all),
ts=D.flatMap(s=>s.p.map(q=>q[0])),t0=Math.min(...ts),t1=Math.max(...ts),y=v=>16+(H-44)*(hi-v)/((hi-lo)||1),x=v=>6+(R-12)*(v-t0)/((t1-t0)||1);
el('line',{class:'g',x1:0,x2:R,y1:y(0),y2:y(0)});el('text',{class:'a',x:0,y:H-4},D[0].from);el('text',{class:'a',x:R,y:H-4,'text-anchor':'end'},D[0].to);
const ends=D.filter(s=>s.p.length).map(s=>({s,y:y(s.p.at(-1)[1])})).sort((a,b)=>a.y-b.y);if(ends.length>1&&ends[1].y-ends[0].y<18)ends[1].y=ends[0].y+18;
for(const{s,y:ly}of ends){let d='';s.p.forEach((q,i)=>{d+=i?`H${x(q[0])}V${y(q[1])}`:`M${x(q[0])},${y(0)}V${y(q[1])}`});
el('path',{d:d+`H${R-6}`,fill:'none',stroke:`var(${s.c})`,'stroke-width':2});el('text',{x:R+6,y:ly+4},s.n);
for(const q of s.p){el('circle',{cx:x(q[0]),cy:y(q[1]),r:4,fill:`var(${s.c})`,stroke:'var(--bg)','stroke-width':2});
const h=el('circle',{cx:x(q[0]),cy:y(q[1]),r:16,fill:'transparent'});h.onpointerenter=h.onclick=()=>tip.textContent=q[2]}}};
const ro=new ResizeObserver(draw);ro.observe(svg)}}"""


def page(b, today, lang):
    t, e = TEXT[lang], html.escape
    over = sorted((r for r in b["trades"] if r["state"] in ("target", "stopped", "time")), key=lambda r: r["closed"])
    left = {"rules": (0,), "trades": (0, 1, 2, 3, 6)}

    def table(kind, rows):
        cell = lambda tag, i, c: "<%s%s>%s</%s>" % (tag, ' class="l"' if i in left[kind] else "", e(c), tag)
        return '<div class="scroll"><table><thead><tr>%s</tr></thead><tbody>%s</tbody></table></div>' % (
            "".join(cell("th", i, c) for i, c in enumerate(t[kind])), "".join("<tr>%s</tr>" % "".join(cell("td", i, c) for i, c in enumerate(r)) for r in rows))

    series = []
    for name, color, keep in ((t["scalp"], "--s1", True), (t["swing"], "--s2", False)):
        run, points = 0.0, []
        for r in over:
            if (r["rule"] in sc.MARKETS) == keep:
                run += euros(r)
                points.append([r["closed"], round(run, 2), "%s, %s: %s €, %s %s €" % (dt.datetime.fromtimestamp(r["closed"], MADRID).strftime("%d/%m %H:%M"),
                               r.get("name") or t[r["rule"]], sc.number(euros(r), lang, True), name, sc.number(run, lang, True))])
        series.append({"n": name, "c": color, "p": points})
    if over:
        series[0].update({"from": dt.datetime.fromtimestamp(over[0]["closed"], MADRID).strftime("%d/%m"), "to": dt.datetime.fromtimestamp(over[-1]["closed"], MADRID).strftime("%d/%m")})
    chart = '<svg role="img" aria-label="%s" data-p="%s"></svg><div class="tip"></div>' % (e(t["curve"]), e(json.dumps(series))) if over else '<p class="soft">%s</p>' % t["empty"]
    first, second = lines(b, today, lang)
    rows = lambda items: [trade_cells(r, t, lang) for r in items]
    now = of_today(b, today)
    return ('<!DOCTYPE html><html lang="%s"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width"><title>%s</title>'
            '<meta name="claude:search" content="%s"><style>%s</style></head><body><main><h1>%s</h1><div class="big">%s €</div><p>%s</p><p>%s</p><p class="soft">%s</p>'
            "<h2>%s</h2>%s%s<h2>%s</h2>%s<h2>%s</h2>%s</main><script>%s</script></body></html>" % (
                lang, t["title"], e("%s. %s" % (t["title"], t["curve"])), CSS, t["title"], sc.number(sum(map(euros, over)), lang, True), e(first), e(second), e(t["few"]),
                t["curve"], chart, table("rules", [rule_cells(s, t, lang) for s in summary(b, today)]), t["day"], table("trades", rows(now)) if now else "<p>%s</p>" % t["none"],
                t["all"], table("trades", rows(sorted(b["trades"], key=lambda r: -r["opened"]))) if b["trades"] else "<p>%s</p>" % t["empty"], JS))


def main(argv=None):
    shared = argparse.ArgumentParser(add_help=False)
    shared.add_argument("--state", default="trader/state/bot.json")
    shared.add_argument("--lang", choices=sorted(TEXT), default="en")
    ap = argparse.ArgumentParser(description="Paper bot for every strategy of this folder (trader-alerts).")
    sub = ap.add_subparsers(dest="do", required=True)
    w = sub.add_parser("watch", parents=[shared], help="follow the six scalping rules")
    w.add_argument("--capital", type=float, default=10000)
    w.add_argument("--risk", type=float, default=0.5, help="percent of the capital lost at a stop")
    g = sub.add_parser("bell", parents=[shared], help="wait for the next signal or exit, print it and end")
    for p in (w, g):
        p.add_argument("--minutes", type=float, default=115)
    sub.add_parser("swing", parents=[shared], help="open and follow the swing trades").add_argument("file")
    c = sub.add_parser("note", parents=[shared], help="a remark on an open trade")
    c.add_argument("asset")
    c.add_argument("text")
    h = sub.add_parser("until", parents=[shared], help="last hour of the day for a scalping entry, Madrid time; kept in the journal")
    h.add_argument("hour", help="HH:MM, or none")
    sub.add_parser("status", parents=[shared], help="is the watch alive")
    r = sub.add_parser("report", parents=[shared], help="today and since the start")
    r.add_argument("--html")
    r.add_argument("--day", help="YYYY-MM-DD, default today in Madrid")
    a = ap.parse_args(argv)
    if a.do == "watch":
        if a.capital <= 0 or not 0 < a.risk <= 2:
            ap.error("--capital must be positive and --risk between 0 and 2")
        return watch(a.state, a.minutes, a.lang, (a.capital, a.risk))
    if a.do == "bell":
        return bell(a.state, a.minutes, a.lang)
    if a.do == "swing":
        with open(a.file, encoding="utf-8") as fh:
            print("\n".join(swing(a.state, json.load(fh), a.lang)))
        return 0
    with book(a.state) as b:
        if a.do == "note":
            rows = [x for x in b["trades"] if x["asset"] == a.asset and x["state"] == "open"]
            for x in rows:
                x["note"] = a.text
            return 0 if rows else 1
        if a.do == "until":
            b["until"] = None if a.hour == "none" else dt.time.fromisoformat(a.hour).strftime("%H:%M")
            print("last scalping entry: %s" % (b["until"] or "no limit"))
            return 0
        if a.do == "status":
            if finished(b, time.time()):
                print(TEXT[a.lang]["over"])
                return 0
            age = time.time() - b["beat"]
            print("watch %s, last pass %d s ago, %d open trades" % ("alive" if age < 180 else "OFF", age, sum(x["state"] == "open" for x in b["trades"])))
            return 0 if age < 180 else 1
        day = a.day or day_of(time.time())
        if a.html:
            with open(a.html, "w", encoding="utf-8") as fh:
                fh.write(page(b, day, a.lang))
        print(markdown(b, day, a.lang))
    return 0


if __name__ == "__main__":
    sys.exit(main())
