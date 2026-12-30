#!/usr/bin/env python3
"""Swing and intraday setups for a watchlist, each with its own backtest (trader-alerts).

Read only: public delayed quotes from Yahoo Finance, standard library, no keys.
It never places an order and writes nothing.

    python3 signals.py --symbols ALV.DE,BAS.DE,AAPL,GC=F
    python3 signals.py --symbols-file watchlist.txt --json

Swing rules (long only, on finished daily bars, bought at the next open):
  pullback  close above its 200-day average and RSI(2) under 5.
            Out: first close above the 5-day average, 10 days, or a 3 ATR stop.
  breakout  close above the high of the 20 days before, and above its 200-day
            average. Out: after 20 days, or a 2 ATR stop.
Intraday rule (long only):
  orb30     price breaks the high of the first 30 minutes. Stop: the low of
            those 30 minutes. Target: 2 times the risk. Out at the close.

The win rate printed is the share of past trades of that rule, on the symbols
asked for, that made money after costs. A rule is "tradable" only when its
average trade was positive in both the older and the newer half of the
history. Past results do not promise future ones.
"""
import argparse
import datetime as dt
import json
import sys
import time
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor

URL = "https://query1.finance.yahoo.com/v8/finance/chart/%s?range=%s&interval=%s"
SWING_COST, INTRA_COST = 0.002, 0.001
STALE_MIN = 40  # an older quote means a closed market (early close, holiday), whatever the clock says
SHRINK = 100  # a symbol needs this many past trades to count as much as the whole list


def fetch(symbol, span, interval):
    url = URL % (urllib.parse.quote(symbol), span, interval)
    last = None
    for wait in (0, 3):
        time.sleep(wait)
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
            with urllib.request.urlopen(req, timeout=15) as r:
                return json.load(r)["chart"]["result"][0]
        except Exception as exc:  # network, 429, unknown symbol
            last = exc
    raise RuntimeError("%s: %s" % (symbol, last))


def bars(result, adjust=False):
    """Rows of [time, open, high, low, close]; adjusted for splits and dividends if asked."""
    q = result["indicators"]["quote"][0]
    adj = (result["indicators"].get("adjclose") or [{}])[0].get("adjclose") if adjust else None
    out = []
    for i, t in enumerate(result.get("timestamp") or []):
        row = [q[k][i] for k in ("open", "high", "low", "close")]
        if None in row or min(row) <= 0:
            continue
        f = adj[i] / row[3] if adj and adj[i] else 1.0
        out.append([t] + [x * f for x in row])
    return out


def local_day(t, offset):
    return int((t + offset) // 86400)


def finished(daily, meta, now):
    """Drop today's bar while its session is still running."""
    end = meta.get("currentTradingPeriod", {}).get("regular", {}).get("end", 0)
    off = meta.get("gmtoffset", 0)
    if daily and now < end and local_day(daily[-1][0], off) >= local_day(now, off):
        return daily[:-1]
    return daily


def indicators(b):
    c = [x[4] for x in b]
    n, up, dn = len(b), 0.0, 0.0
    ind = {"ma5": [], "ma200": [], "rsi2": [], "atr": [], "hi20": []}
    tr = []
    for i in range(n):
        d = c[i] - c[i - 1] if i else 0.0
        up += (max(d, 0) - up) / 2
        dn += (max(-d, 0) - dn) / 2
        ind["rsi2"].append(100 * up / (up + dn) if up + dn else 50.0)
        prev = c[i - 1] if i else c[i]
        tr.append(max(b[i][2] - b[i][3], abs(b[i][2] - prev), abs(b[i][3] - prev)))
        for name, w, src in (("ma5", 5, c), ("ma200", 200, c), ("atr", 14, tr)):
            win = src[max(0, i - w + 1):i + 1]
            ind[name].append(sum(win) / len(win))
        ind["hi20"].append(max(x[2] for x in b[max(0, i - 20):i]) if i else b[i][2])
    return ind


def setup(b, ind, i):
    if i < 200 or b[i][4] <= ind["ma200"][i]:
        return None
    if ind["rsi2"][i] < 5:
        return "pullback"
    if b[i][4] > ind["hi20"][i]:
        return "breakout"
    return None


RULES = {"pullback": (3.0, 10), "breakout": (2.0, 20)}  # stop in ATR, most days held


def swing_trades(b, ind, rule):
    stop_atr, hold = RULES[rule]
    out, i = [], 200
    while i < len(b) - hold - 2:
        if setup(b, ind, i) != rule:
            i += 1
            continue
        entry, stop, exit_ = b[i + 1][1], b[i + 1][1] - stop_atr * ind["atr"][i], None
        for j in range(i + 1, i + hold + 1):
            if b[j][3] <= stop:
                exit_ = min(stop, b[j][1])
                break
            if rule == "pullback" and b[j][4] > ind["ma5"][j]:
                exit_ = b[j + 1][1]
                break
        if exit_ is None:
            exit_ = b[j][4]
        out.append((b[i][0], exit_ / entry - 1 - SWING_COST))
        i = j + 1
    return out


def sessions(b, offset):
    days = {}
    for x in b:
        days.setdefault(local_day(x[0], offset), []).append(x)
    return [days[d] for d in sorted(days)]


def orb_trade(s):
    """One day of 15-minute bars: the return of the rule, or None when there was no break."""
    if len(s) < 20:
        return None
    hi, lo = max(s[0][2], s[1][2]), min(s[0][3], s[1][3])
    if hi <= lo:
        return None
    for k in range(2, len(s) - 4):
        if s[k][2] > hi:
            break
    else:
        return None
    entry = max(hi, s[k][1])
    target, exit_ = entry + 2 * (entry - lo), s[-1][4]
    for j in range(k + 1, len(s)):
        if s[j][3] <= lo:
            exit_ = min(lo, s[j][1])
            break
        if s[j][2] >= target:
            exit_ = target
            break
    return s[0][0], exit_ / entry - 1 - INTRA_COST


def stats(trades):
    r = [x[1] for x in sorted(trades)]
    if not r:
        return {"trades": 0, "win_pct": None, "avg_pct": None, "tradable": False}
    h = len(r) // 2
    halves = [100 * sum(p) / len(p) if p else 0.0 for p in (r[:h], r[h:])]
    return {"trades": len(r), "win_pct": round(100 * sum(x > 0 for x in r) / len(r), 1),
            "avg_pct": round(100 * sum(r) / len(r), 3), "halves_avg_pct": [round(x, 3) for x in halves],
            "tradable": len(r) >= 100 and min(halves) > 0}


def win_for(own, pool):
    """The symbol's own win rate, pulled toward the whole list's when it has few trades."""
    if pool["win_pct"] is None:
        return None
    wins = sum(x[1] > 0 for x in own)
    return round(100 * (wins + SHRINK * pool["win_pct"] / 100) / (len(own) + SHRINK), 1)


def load(symbol, now):
    d, m = fetch(symbol, "10y", "1d"), fetch(symbol, "60d", "15m")
    meta = m["meta"]
    b = finished(bars(d, adjust=True), d["meta"], now)
    if len(b) < 260:
        raise RuntimeError("%s: only %d daily bars" % (symbol, len(b)))
    ind = indicators(b)
    s = sessions(bars(m), meta.get("gmtoffset", 0))
    period = meta.get("currentTradingPeriod", {}).get("regular", {})
    is_open = (period.get("start", 0) <= now < period.get("end", 0)
               and now - meta["regularMarketTime"] < STALE_MIN * 60)
    past = s[:-1] if is_open else s
    return {"symbol": symbol, "name": meta.get("longName") or meta.get("shortName") or symbol,
            "currency": meta.get("currency"), "price": meta["regularMarketPrice"],
            "quote_age_min": round((now - meta["regularMarketTime"]) / 60), "open": is_open,
            "session_start": period.get("start", 0), "bars": b, "ind": ind, "today": s[-1] if s else [],
            "swing": {r: swing_trades(b, ind, r) for r in RULES},
            "orb": [t for t in map(orb_trade, past) if t]}


def swing_signal(x):
    b, ind, i = x["bars"], x["ind"], len(x["bars"]) - 1
    rule = setup(b, ind, i)
    if not rule:
        return None
    stop_atr, hold = RULES[rule]
    p, atr = x["price"], ind["atr"][i]
    return {"rule": rule, "signal_day": dt.datetime.fromtimestamp(b[i][0], dt.timezone.utc).strftime("%Y-%m-%d"),
            "entry": p, "stop": p - stop_atr * atr, "risk_pct": round(100 * stop_atr * atr / p, 2),
            "exit": ("first daily close above the 5-day average (now %.4g) or %d trading days"
                     % (ind["ma5"][i], hold)) if rule == "pullback" else "after %d trading days" % hold,
            "ma5": ind["ma5"][i], "rsi2": round(ind["rsi2"][i], 1), "max_days": hold,
            "chased": abs(p - b[i][4]) > atr}


def intraday_signal(x):
    s = x["today"]
    if not x["open"] or not s or s[-1][0] < x["session_start"]:
        return None
    s = [r for r in s if r[0] >= x["session_start"]]
    if not s:
        return None
    first = s[:2]
    hi, lo, p = max(r[2] for r in first), min(r[3] for r in first), x["price"]
    if hi <= lo:
        return None
    ready = len(s) > 2
    broke = ready and any(r[2] > hi for r in s[2:])
    failed = ready and any(r[3] <= lo for r in s[2:])
    state = "failed" if failed else "broken_out" if broke and p > hi else "waiting"
    return {"rule": "orb30", "state": state, "range_final": ready, "entry": hi, "stop": lo,
            "target": hi + 2 * (hi - lo), "risk_pct": round(100 * (hi - lo) / hi, 2),
            "to_entry_pct": round(100 * (hi / p - 1), 2), "late": p > hi + 0.5 * (hi - lo)}


def eur_rates(currencies):
    """Units of each currency per euro. Yahoo quotes London in pence (GBp)."""
    out = {"EUR": 1.0}
    for c in sorted(set(filter(None, currencies)) - {"EUR"}):
        try:
            rate = fetch("EUR%s=X" % c.upper(), "5d", "1d")["meta"]["regularMarketPrice"]
            out[c] = rate * 100 if c == "GBp" else rate
        except (RuntimeError, KeyError):
            pass  # no rate: the row simply has no euro prices
    return out


def actionable(kind, s):
    if kind == "swing":
        return not s["chased"]
    return s["state"] != "failed" and s["range_final"] and not s["late"]


def scan(symbols, now=None, top=None):
    now = now or time.time()
    data, errors = [], []

    def one(s):
        try:
            return load(s, now)
        except Exception as exc:
            return str(exc)

    with ThreadPoolExecutor(3) as pool:
        for r in pool.map(one, symbols):
            (errors if isinstance(r, str) else data).append(r)
    back = {r: stats([t for x in data for t in x["swing"][r]]) for r in RULES}
    back["orb30"] = stats([t for x in data for t in x["orb"]])
    rates = eur_rates(x["currency"] for x in data)
    out = {"as_of_utc": dt.datetime.fromtimestamp(now, dt.timezone.utc).strftime("%Y-%m-%d %H:%M"), "per_eur": rates,
           "backtest": back, "swing": [], "intraday": [], "errors": errors, "scanned": len(data)}
    for x in data:
        base = {k: x[k] for k in ("symbol", "name", "currency", "price", "quote_age_min", "open")}
        for kind, sig in (("swing", swing_signal(x)), ("intraday", intraday_signal(x))):
            if sig:
                own = x["orb"] if kind == "intraday" else x["swing"][sig["rule"]]
                sig["win_pct"] = win_for(own, back[sig["rule"]])
                sig["tradable"] = back[sig["rule"]]["tradable"]
                sig["avg_pct"] = back[sig["rule"]]["avg_pct"]
                rate = rates.get(x["currency"])
                if rate and not x["symbol"].startswith("^") and "=" not in x["symbol"]:
                    for k in ("entry", "stop", "target", "ma5"):
                        if k in sig:
                            sig[k + "_eur"] = round(sig[k] / rate, 4)
                out[kind].append(dict(base, **sig))
        out["swing"].sort(key=lambda r: -(r["win_pct"] or 0))
        out["intraday"].sort(key=lambda r: (r["state"] != "broken_out", r["state"] == "failed", -(r["win_pct"] or 0)))
    for kind in ("swing", "intraday"):
        good = [s for s in out[kind] if actionable(kind, s)]
        out[kind + "_actionable"] = len(good)
        if top:
            out[kind] = good[:top]
    return out


def show(r):
    print("%s UTC, %d symbols, delayed quotes" % (r["as_of_utc"], r["scanned"]))
    print("\nBacktest after costs")
    for k, v in r["backtest"].items():
        print("  %-9s %5d trades  win %s%%  average %s%%  halves %s  %s" % (
            k, v["trades"], v["win_pct"], v["avg_pct"], v.get("halves_avg_pct"),
            "tradable" if v["tradable"] else "NOT TRADABLE: no edge"))
    print("\nSwing")
    for s in r["swing"]:
        print("  %-10s %-9s win %s%%  entry %.5g %s  stop %.5g (-%s%%)  exit: %s%s  quote %d min old" % (
            s["symbol"], s["rule"], s["win_pct"], s["entry"], s["currency"], s["stop"], s["risk_pct"], s["exit"],
            "  MOVED OVER 1 ATR, skip" if s["chased"] else "", s["quote_age_min"]))
    print("\nIntraday")
    for s in r["intraday"]:
        if s["state"] != "failed":
            print("  %-10s %-10s win %s%%  buy over %.5g %s  stop %.5g (-%s%%)  target %.5g%s%s  quote %d min old" % (
                s["symbol"], s["state"], s["win_pct"], s["entry"], s["currency"], s["stop"], s["risk_pct"],
                s["target"], "" if s["range_final"] else "  range not final", "  LATE, skip" if s["late"] else "",
                s["quote_age_min"]))
    for e in r["errors"]:
        print("  no data: " + e)
    print("\nEducation and tooling, not financial advice. Nothing was ordered.")


def main(argv=None):
    ap = argparse.ArgumentParser(description="Swing and intraday setups with their backtests (trader-alerts).")
    ap.add_argument("--symbols", help="comma separated Yahoo symbols")
    ap.add_argument("--symbols-file", help="one symbol per line")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--top", type=int, help="only the best N setups of each kind that can still be entered")
    a = ap.parse_args(argv)
    names = (a.symbols or "").split(",")
    if a.symbols_file:
        with open(a.symbols_file, encoding="utf-8") as fh:
            names += fh.read().split()
    names = list(dict.fromkeys(n.strip() for n in names if n.strip()))
    if not names:
        ap.error("give --symbols or --symbols-file")
    r = scan(names, top=a.top)
    print(json.dumps(r, indent=1)) if a.json else show(r)
    return 0 if r["scanned"] else 1


if __name__ == "__main__":
    sys.exit(main())
