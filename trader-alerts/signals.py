#!/usr/bin/env python3
"""Swing and intraday setups for a watchlist, each with its own backtest (trader-alerts).

Read only: public delayed quotes from Yahoo Finance, standard library, no keys.
It never places an order and writes nothing.

    python3 signals.py --symbols ALV.DE,BAS.DE,AAPL,GC=F
    python3 signals.py --symbols-file watchlist.txt --json

Swing rule (long only, on finished daily bars, bought at the next open):
  dip       close above its 200-day average and RSI(2) under 10.
            Target: 2 ATR. Stop: 3 ATR. Out after 20 days if neither is hit.
            The target is nearer than the stop, so wins are frequent and
            small and losses are rarer and bigger. "any_day" in the backtest
            is the same trade bought on any day of an uptrend: compare them.
Intraday rule (long only):
  orb30     price breaks the high of the first 30 minutes. Stop: the low of
            those 30 minutes. Target: 2 times the risk. Out at the close.

The win rate of a dip is the one of past dips in assets that move about as
much, and its expected result scales with how much the asset moves. A single
asset's own record is not used: it did not predict its later record. A rule is
"tradable" only when its average trade was positive after costs in both the
older and the newer half of the history. Past results do not promise future ones.
"""
import argparse
import datetime as dt
import json
import re
import sys
import time
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor

URL = "https://query1.finance.yahoo.com/v8/finance/chart/%s?range=%s&interval=%s"
SWING_COST, INTRA_COST = 0.002, 0.001
STALE_MIN = 40  # an older quote means a closed market (early close, holiday), whatever the clock says
TARGET_ATR, STOP_ATR, HOLD, RSI_MAX = 2.0, 3.0, 20, 10


# Yahoo suffix or exchange code -> TradingView exchange
TV_SUFFIX = {"DE": "XETR", "F": "FWB", "L": "LSE", "T": "TSE", "KS": "KRX", "HK": "HKEX", "NS": "NSE",
             "PA": "EURONEXT", "AS": "EURONEXT", "CO": "OMXCOP", "MC": "BME", "MI": "MIL", "SW": "SIX"}
TV_US = {"NMS": "NASDAQ", "NGM": "NASDAQ", "NCM": "NASDAQ", "NYQ": "NYSE", "ASE": "AMEX", "PCX": "AMEX"}
TV_OTHER = {"^GSPC": "SP:SPX", "^NDX": "NASDAQ:NDX", "^GDAXI": "XETR:DAX", "^FTSE": "TVC:UKX", "^N225": "TVC:NI225",
            "^HSI": "TVC:HSI", "^KS11": "KRX:KOSPI", "EURUSD=X": "FX:EURUSD", "BZ=F": "TVC:UKOIL",
            "GC=F": "TVC:GOLD", "SI=F": "TVC:SILVER", "BTC-EUR": "COINBASE:BTCEUR"}


def tradingview(symbol, exchange=None):
    """Chart link, or a TradingView symbol search when the exchange is not known."""
    name = TV_OTHER.get(symbol)
    if not name:
        base, _, suffix = symbol.partition(".")
        if suffix in TV_SUFFIX:
            if suffix == "HK":
                base = base.lstrip("0")
            elif suffix == "L":  # London pads two-letter codes: BP. ; share classes use a dot: BT.A
                base = base.replace("-", ".") if "-" in base else base + "." if len(base) == 2 else base
            elif suffix == "CO":
                base = base.replace("-", "_")
            name = TV_SUFFIX[suffix] + ":" + base
        else:
            market = TV_US.get(exchange)
            name = (market + ":" if market else "") + base.replace("-", ".")
    return "https://www.tradingview.com/chart/?symbol=" + urllib.parse.quote(name, safe="")


# German tickers that the name search misses (checked 2026-12-30); the price check below still applies
GERMAN = dict(x.split("=") for x in (
    "TSLA=TL0 TMUS=TM5 AGNC=4OQ1 GSBD=GSB DOW=2OY MRK=6MK TEF.MC=TNE5 T=SOBA JPM=CMC BAC=NCB WFC=NWT GS=GOS MS=DWD "
    "ABBV=4AB TJX=TJX GEV=Y5C WMB=WMB NEE=FP3 AMT=A0T AMAT=AP2 GOOGL=ABEA AMZN=AMZ STAN.L=STD 6501.T=HIA1 "
    "8306.T=MFZ 2318.HK=PZX 9618.HK=013C").split())
GERMAN_EXCHANGES = ("DE", "F", "MU", "SG", "DU", "HM", "HA", "BE")


def german_ticker(symbol, name, eur):
    """The ticker used on German exchanges, gettex included, or None. A match must quote within 6% in euros."""
    if symbol.endswith(".DE"):
        return symbol[:-3]

    def fits(candidate):
        try:
            m = fetch(candidate, "5d", "1d")["meta"]
            return m["currency"] == "EUR" and abs(m["regularMarketPrice"] / eur - 1) < 0.06
        except (RuntimeError, KeyError):
            return False

    if symbol in GERMAN and fits(GERMAN[symbol] + ".F"):
        return GERMAN[symbol]
    seen = set()
    words = re.sub(r"(?i)[,.&]|\b(the|inc|corporation|company|limited|ltd|plc|incorporated)\b", " ", name).split()
    for q in (name, " ".join(words[:2])):
        url = "https://query1.finance.yahoo.com/v1/finance/search?newsCount=0&quotesCount=40&q=" + urllib.parse.quote(q)
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
            with urllib.request.urlopen(req, timeout=15) as fh:
                found = json.load(fh).get("quotes", [])
        except (OSError, ValueError):
            continue
        for x in found:
            base, _, suffix = x.get("symbol", "").rpartition(".")
            if suffix in GERMAN_EXCHANGES and 0 < len(base) <= 5 and base not in seen and x.get("quoteType") == "EQUITY":
                seen.add(base)
                if fits(x["symbol"]):
                    return base
    return None


def gettex(s):
    """Point the chart link at the gettex listing in euros when there is one."""
    if s["symbol"].startswith("^") or "=" in s["symbol"] or "entry_eur" not in s or s["symbol"] == "BTC-EUR":
        return
    code = german_ticker(s["symbol"], s["name"], s["price"] * s["entry_eur"] / s["entry"])
    if code:
        s["german_ticker"] = code
        s["tradingview"] = "https://www.tradingview.com/chart/?symbol=" + urllib.parse.quote("GETTEX:" + code, safe="")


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
    ind = {"ma200": [], "rsi2": [], "atr": []}
    tr = []
    for i in range(n):
        d = c[i] - c[i - 1] if i else 0.0
        up += (max(d, 0) - up) / 2
        dn += (max(-d, 0) - dn) / 2
        ind["rsi2"].append(100 * up / (up + dn) if up + dn else 50.0)
        prev = c[i - 1] if i else c[i]
        tr.append(max(b[i][2] - b[i][3], abs(b[i][2] - prev), abs(b[i][3] - prev)))
        for name, w, src in (("ma200", 200, c), ("atr", 14, tr)):
            win = src[max(0, i - w + 1):i + 1]
            ind[name].append(sum(win) / len(win))
    return ind


def is_dip(b, ind, i):
    return i >= 200 and b[i][4] > ind["ma200"][i] and ind["rsi2"][i] < RSI_MAX and ind["atr"][i] > 0


def swing_trade(b, atr, i):
    """Buy at the open after day i: (last day held, return after costs)."""
    entry = b[i + 1][1]
    target, stop = entry + TARGET_ATR * atr, entry - STOP_ATR * atr
    for j in range(i + 1, i + HOLD + 1):
        if b[j][3] <= stop:  # when one bar touches both, count the stop
            return j, min(stop, b[j][1]) / entry - 1 - SWING_COST
        if b[j][2] >= target:
            return j, max(target, b[j][1]) / entry - 1 - SWING_COST
    return j, b[j][4] / entry - 1 - SWING_COST


def swing_trades(b, ind, picked):
    """Rows of (time, return, ATR as a share of the price), one trade at a time."""
    out, i = [], 200
    while i < len(b) - HOLD - 1:
        if picked(i) and ind["atr"][i] > 0:
            j, r = swing_trade(b, ind["atr"][i], i)
            out.append((b[i][0], r, ind["atr"][i] / b[i][4]))
            i = j
        i += 1
    return out


def dip_odds(trades, atr_pct):
    """Win rate among the third of past dips closest in volatility, and the expected result in percent."""
    near = sorted(trades, key=lambda x: abs(x[2] - atr_pct))[:max(1, len(trades) // 3)]
    in_atr = sum((x[1] + SWING_COST) / x[2] for x in trades) / len(trades)
    return (round(100 * sum(x[1] > 0 for x in near) / len(near), 1),
            round(100 * (in_atr * atr_pct - SWING_COST), 2))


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


def load(symbol, now, live=False):
    d, m = fetch(symbol, "10y", "1d"), fetch(symbol, "60d", "15m")
    meta = m["meta"]
    b = bars(d, adjust=True)
    done = finished(b, d["meta"], now)
    provisional = live and len(done) < len(b)
    b = b if live else done
    if len(b) < 260:
        raise RuntimeError("%s: only %d daily bars" % (symbol, len(b)))
    ind = indicators(b)
    s = sessions(bars(m), meta.get("gmtoffset", 0))
    period = meta.get("currentTradingPeriod", {}).get("regular", {})
    is_open = (period.get("start", 0) <= now < period.get("end", 0)
               and now - meta["regularMarketTime"] < STALE_MIN * 60)
    past = s[:-1] if is_open else s
    return {"symbol": symbol, "name": meta.get("longName") or meta.get("shortName") or symbol,
            "currency": meta.get("currency"), "exchange": meta.get("exchangeName"), "price": meta["regularMarketPrice"],
            "quote_age_min": round((now - meta["regularMarketTime"]) / 60), "open": is_open,
            "session_start": period.get("start", 0), "bars": b, "ind": ind, "today": s[-1] if s else [],
            "provisional": provisional,
            "dip": swing_trades(b, ind, lambda i: is_dip(b, ind, i)),
            "any_day": swing_trades(b, ind, lambda i: i % 7 == 0 and b[i][4] > ind["ma200"][i]),
            "orb": [t for t in map(orb_trade, past) if t]}


def swing_signal(x, dips):
    b, ind, i = x["bars"], x["ind"], len(x["bars"]) - 1
    if not dips or not is_dip(b, ind, i):
        return None
    p, atr = x["price"], ind["atr"][i]
    win, avg = dip_odds(dips, atr / p)
    return {"rule": "dip", "signal_day": dt.datetime.fromtimestamp(b[i][0], dt.timezone.utc).strftime("%Y-%m-%d"),
            "provisional": x["provisional"], "win_pct": win, "expected_pct": avg,
            "entry": p, "target": p + TARGET_ATR * atr, "stop": p - STOP_ATR * atr,
            "gain_pct": round(100 * TARGET_ATR * atr / p, 2), "risk_pct": round(100 * STOP_ATR * atr / p, 2),
            "max_days": HOLD, "rsi2": round(ind["rsi2"][i], 1), "chased": abs(p - b[i][4]) > atr}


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
    """Units of each currency per euro: the rate now, and the daily history. Yahoo quotes London in pence (GBp)."""
    out, past = {"EUR": 1.0}, {}
    for c in sorted(set(filter(None, currencies)) - {"EUR"}):
        try:
            res, k = fetch("EUR%s=X" % c.upper(), "6mo", "1d"), 100 if c == "GBp" else 1
            out[c] = res["meta"]["regularMarketPrice"] * k
            # currency bars start at midnight in London, which is 23:00 UTC of the day before in summer
            past[c] = [(dt.datetime.fromtimestamp(a + 3600, dt.timezone.utc).strftime("%Y-%m-%d"), b * k)
                       for a, b in zip(res["timestamp"], res["indicators"]["quote"][0]["close"]) if b]
        except (RuntimeError, KeyError):
            pass  # no rate: the row simply has no euro prices
    return out, past


def closes_in_eur(closes, rate, past):
    """Each close at the exchange rate of its own day; the last one at the rate now, like the entry."""
    out = []
    for d, c in closes:
        known = [x for day, x in past if day <= d]
        out.append([d, round(c / (known[-1] if known else rate), 4)])
    if out:
        out[-1][1] = round(closes[-1][1] / rate, 4)
    return out


def actionable(kind, s):
    if kind == "swing":
        return not s["chased"]
    return s["state"] != "failed" and s["range_final"] and not s["late"]


def scan(symbols, now=None, top=None, live=False):
    now = now or time.time()
    data, errors = [], []

    def one(s):
        try:
            return load(s, now, live)
        except Exception as exc:
            return str(exc)

    with ThreadPoolExecutor(3) as pool:
        for r in pool.map(one, symbols):
            (errors if isinstance(r, str) else data).append(r)
    dips = [t for x in data for t in x["dip"]]
    back = {"dip": stats(dips), "any_day": stats([t for x in data for t in x["any_day"]]),
            "orb30": stats([t for x in data for t in x["orb"]])}
    rates, past = eur_rates(x["currency"] for x in data)
    out = {"as_of_utc": dt.datetime.fromtimestamp(now, dt.timezone.utc).strftime("%Y-%m-%d %H:%M"), "per_eur": rates,
           "backtest": back, "swing": [], "intraday": [], "errors": errors, "scanned": len(data)}
    for x in data:
        base = {k: x[k] for k in ("symbol", "name", "currency", "price", "quote_age_min", "open")}
        base["tradingview"] = tradingview(x["symbol"], x["exchange"])
        base["closes"] = [[dt.datetime.fromtimestamp(b[0], dt.timezone.utc).strftime("%Y-%m-%d"), round(b[4], 6)]
                          for b in x["bars"][-60:]]
        for kind, sig in (("swing", swing_signal(x, dips)), ("intraday", intraday_signal(x))):
            if sig:
                if kind == "intraday":
                    sig["win_pct"], sig["expected_pct"] = back["orb30"]["win_pct"], back["orb30"]["avg_pct"]
                sig["tradable"] = back[sig["rule"]]["tradable"]
                rate = rates.get(x["currency"])
                if rate and not x["symbol"].startswith("^") and "=" not in x["symbol"]:
                    for k in ("entry", "stop", "target"):
                        if k in sig:
                            sig[k + "_eur"] = round(sig[k] / rate, 4)
                    sig["closes_eur"] = closes_in_eur(base["closes"], rate, past.get(x["currency"], []))
                out[kind].append(dict(base, **sig))
    out["swing"].sort(key=lambda r: -r["expected_pct"])
    out["intraday"].sort(key=lambda r: (r["state"] == "failed", abs(r["to_entry_pct"])))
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
        print("  %-10s win %s%%  expected %+.2f%%  entry %.5g %s  target %.5g (+%s%%)  stop %.5g (-%s%%)  %d days at most%s%s" % (
            s["symbol"], s["win_pct"], s["expected_pct"], s["entry"], s["currency"], s["target"], s["gain_pct"],
            s["stop"], s["risk_pct"], s["max_days"], "  PROVISIONAL until the close" if s["provisional"] else "",
            "  MOVED OVER 1 ATR, skip" if s["chased"] else ""))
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
    ap.add_argument("--live", action="store_true",
                    help="also read today's unfinished daily bar; those setups can still vanish at the close")
    ap.add_argument("--gettex", action="store_true", help="link the charts to gettex, in euros (use with --top)")
    a = ap.parse_args(argv)
    names = (a.symbols or "").split(",")
    if a.symbols_file:
        with open(a.symbols_file, encoding="utf-8") as fh:
            names += fh.read().split()
    names = list(dict.fromkeys(n.strip() for n in names if n.strip()))
    if not names:
        ap.error("give --symbols or --symbols-file")
    r = scan(names, top=a.top, live=a.live)
    if a.gettex:
        with ThreadPoolExecutor(3) as pool:
            list(pool.map(gettex, r["swing"] + r["intraday"]))
    print(json.dumps(r, indent=1)) if a.json else show(r)
    return 0 if r["scanned"] else 1


if __name__ == "__main__":
    sys.exit(main())
