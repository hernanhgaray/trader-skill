#!/usr/bin/env python3
"""Swing and intraday setups for a watchlist, each with its own backtest (trader-alerts).

Read only: public delayed quotes from Yahoo Finance, standard library, no keys.
It never places an order and writes nothing.

    python3 signals.py --symbols ALV.DE,BAS.DE,AAPL,GC=F
    python3 signals.py --symbols-file watchlist.txt --json

Swing rules (long only, on finished daily bars, bought at the next open). The
state of the market picks the rule: its index above or under its 200-day average.
  low       falling market. Close in the lowest quarter of the 60-day range and
            above the high of the day before, no one-day fall of 20% in those
            60 days. Target: 90% of the range. Stop: 2.5 ATR under the low.
  strong    rising market. One of the strongest 20% of the watchlist (return of
            the last year without the last month), above its 200-day average,
            at least half of its highest close, RSI(2) under 10. Target: 3 ATR
            over the 60-day high. Stop: 2.5 ATR under the low made since then.
            Selling at the high itself won more often (56% against 46%) but
            made half as much per trade, in both halves of 2018 to 2026.
            It ranks the watchlist, so it needs over 50 symbols.
Both leave after 60 days if neither exit is hit. "any_low" and "any_strong" in
the backtest have the same market, stocks and exits but buy on any day: compare.
Intraday rule (long only):
  orb30     price breaks the high of the first 30 minutes. Stop: the low of
            those 30 minutes. Target: 2 times the risk. Out at the close.

The win rate and expected result of a setup are those of the third of past
trades of its rule with the closest ratio of gain to risk. A single asset's own
record is not used: it did not predict its later record. A rule is
"tradable" only when its average trade was positive after costs in both the
older and the newer half of the history. Past results do not promise future ones.
"""
import argparse
import bisect
import datetime as dt
import itertools
import json
import math
import re
import sys
import time
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor

ONVISTA = "https://www.onvista.de/"
ONVISTA_DATA = "https://api.onvista.de/api/v1/instruments/%s/%s/snapshot"
URL = "https://query1.finance.yahoo.com/v8/finance/chart/%s?range=%s&interval=%s"
SWING_COST, INTRA_COST = 0.002, 0.001
STALE_MIN = 40  # an older quote means a closed market (early close, holiday), whatever the clock says
RANGE, STOP_ATR, HOLD, RSI_MAX, BEYOND_ATR = 60, 2.5, 60, 10, 3
INDEX = {"DE": "^GDAXI", "L": "^FTSE", "T": "^N225", "KS": "^KS11", "KQ": "^KS11", "HK": "^HSI"}  # others: S&P 500


# Yahoo suffix or exchange code -> TradingView exchange
TV_SUFFIX = {"DE": "XETR", "F": "FWB", "L": "LSE", "T": "TSE", "KS": "KRX", "HK": "HKEX", "NS": "NSE",
             "PA": "EURONEXT", "AS": "EURONEXT", "CO": "OMXCOP", "MC": "BME", "MI": "MIL", "SW": "SIX",
             "HE": "OMXHEX", "ST": "OMXSTO", "OL": "OSL", "KQ": "KRX"}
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
# stocks whose ticker opens another company at onvista (checked 2026-12-31)
ISIN = {"EMR": "US2910111044", "CI": "US1255231003", "LYFT": "US55087P1049", "SDF.DE": "DE000KSAG888"}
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


def onvista_page(query, kind="aktien"):
    """The data of an onvista stock or fund page; a German ticker or home symbol redirects to it."""
    req = urllib.request.Request(ONVISTA + kind + "/" + urllib.parse.quote(query), headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=20) as fh:
        m = re.search(r'__NEXT_DATA__"[^>]*>(.*?)</script>', fh.read().decode("utf-8", "replace"), re.S)
    data = json.loads(m.group(1))["props"]["pageProps"]["data"]
    return data.get("snapshot") or data


def plain(symbol):
    return re.sub(r"[^A-Z0-9]", "", symbol.upper()).lstrip("0")


def onvista_live(query, kind="aktien", page=None):
    """The page with the quotes of onvista's own data service, which are seconds old. The page itself is
    stored for five minutes, so it only fills in the exchanges the service leaves out."""
    page = page or onvista_page(query, kind)
    who = page.get("instrument") or {}
    try:
        req = urllib.request.Request(ONVISTA_DATA % (who["entityType"], who["entityValue"]), headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=15) as fh:
            new = json.load(fh)
        first = [q for q in [new.get("quote")] + ((new.get("quoteList") or {}).get("list") or []) if q and q.get("market")]
    except (OSError, ValueError, KeyError, AttributeError):
        return page
    seen = {q["market"].get("name") for q in first}
    old = [q for q in [page.get("quote")] + ((page.get("quoteList") or {}).get("list") or [])
           if q and (q.get("market") or {}).get("name") not in seen]
    return dict(page, quote=None, quoteList={"list": first + old})


def onvista_quote(symbol, code, eur, read=None):
    """The gettex bid and ask in euros with their time, or None. A ticker can open another company
    (AMZ is Allianz there), so the symbol and the price must both match."""
    base = symbol if "." not in symbol else symbol.rpartition(".")[0]
    for query in dict.fromkeys(filter(None, (ISIN.get(symbol), code, base))):
        try:
            page = (read or onvista_page)(query)
            who = page["instrument"]
            q = [x for x in page["quoteList"]["list"] if x["market"]["name"] == "gettex" and x["isoCurrency"] == "EUR"][0]
            bid, ask = float(q["bid"]), float(q["ask"])
            at = dt.datetime.fromisoformat(q["datetimeAsk"].replace("Z", "+00:00")).timestamp()
        except (OSError, ValueError, KeyError, IndexError, TypeError, AttributeError):
            continue
        near = 0.15 if code and who.get("symbol") == code else 0.04 if plain(who.get("homeSymbol") or "") == plain(base) else 0
        if 0 < bid <= ask and abs(ask / eur - 1) < near:
            return {"code": who.get("symbol"), "isin": who.get("isin"), "bid": bid, "ask": ask, "time": int(at)}
    return None


def use_gettex_price(s, q, now):
    """Enter a swing at the gettex ask when it is newer than the home quote; otherwise the Yahoo price stays."""
    q["live"] = now - q["time"] < STALE_MIN * 60
    q["used"] = "limit_eur" in s and s["rule"] != "orb30" and q["time"] > now - 60 * s["quote_age_min"]
    s["gettex"] = q
    if q["used"]:
        # what the ask and half the spread cost beyond the costs the backtest already takes
        extra = q["ask"] / s["entry_eur"] - 1 + (q["ask"] - q["bid"]) / 2 / q["ask"] - SWING_COST
        s["expected_pct"] = round(s["expected_pct"] - 100 * max(0, extra), 2)
        s["chased"] = not s["stop_eur"] < q["ask"] <= s["limit_eur"]


def gettex(s, now=None):
    """Point the chart link at the gettex listing in euros when there is one, and add its bid and ask."""
    if s["symbol"].startswith("^") or "=" in s["symbol"] or "entry_eur" not in s or s["symbol"] == "BTC-EUR":
        return
    eur = s["price"] * s["entry_eur"] / s["entry"]
    code = german_ticker(s["symbol"], s["name"], eur)
    q = onvista_quote(s["symbol"], code, eur)
    if q:
        code = code or q["code"]
        use_gettex_price(s, q, now or time.time())
    if code:
        s["german_ticker"] = code
        s["tradingview"] = "https://www.tradingview.com/chart/?symbol=" + urllib.parse.quote("GETTEX:" + code, safe="")


def fetch(symbol, span, interval, extended=False):
    """One Yahoo chart; extended adds the bars before and after the trading hours."""
    url = URL % (urllib.parse.quote(symbol), span, interval) + "&includePrePost=true" * extended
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


def home_index(symbol):
    return INDEX.get(symbol.rpartition(".")[2], "^GSPC") if "." in symbol else "^GSPC"  # DE is Deere, SAP.DE is German


def market_days(b):
    """Day number -> True when the index closed above its 200-day average."""
    ma = indicators(b)["ma200"]
    return {b[i][0] // 86400: b[i][4] > ma[i] for i in range(199, len(b))}


def last_known(days, d, back=8):
    return next((days[d - k] for k in range(back) if d - k in days), None)


def momentum(b):
    """Day number -> return of the last year without the last month."""
    return {b[i][0] // 86400: b[i - 21][4] / b[i - 252][4] - 1 for i in range(252, len(b))}


def rank_strength(data):
    """Give every asset its share of weaker assets in the watchlist, per day."""
    days = {}
    for x in data:
        x["momentum"] = momentum(x["bars"])
        for d, m in x["momentum"].items():
            days.setdefault(d, []).append(m)
    for v in days.values():
        v.sort()
    for x in data:
        x["strength"] = {d: bisect.bisect_left(days[d], m) / len(days[d])
                         for d, m in x["momentum"].items() if len(days[d]) > 50}


def low_setup(x, i, any_day=False):
    """(stop, target) of the falling-market rule after bar i, or None."""
    b, atr = x["bars"], x["ind"]["atr"][i]
    if i < 260 or atr <= 0 or last_known(x["market"], b[i][0] // 86400) is not False:
        return None
    if not any_day and b[i][4] <= b[i - 1][2]:
        return None
    w = b[i - RANGE + 1:i + 1]
    lo, hi = min(r[3] for r in w), max(r[2] for r in w)
    if hi - lo < 5 * atr:
        return None
    if not any_day and ((b[i][4] - lo) / (hi - lo) > 0.25
                        or min(b[k][4] / b[k - 1][4] for k in range(i - RANGE + 1, i + 1)) <= 0.8):
        return None
    return lo - STOP_ATR * atr, lo + 0.9 * (hi - lo)


def strong_setup(x, i, any_day=False):
    """(stop, target) of the rising-market rule after bar i, or None."""
    b, ind = x["bars"], x["ind"]
    d, atr = b[i][0] // 86400, ind["atr"][i]
    if (i < 260 or atr <= 0 or not last_known(x["market"], d) or b[i][4] <= ind["ma200"][i]
            or x["strength"].get(d, 0) < 0.8 or b[i][4] < x["top"][i] / 2):
        return None
    if not any_day and ind["rsi2"][i] >= RSI_MAX:
        return None
    k = max(range(i - RANGE + 1, i + 1), key=lambda j: b[j][2])
    return min(r[3] for r in b[k:i + 1]) - STOP_ATR * atr, b[k][2] + BEYOND_ATR * atr


def swing_trade(b, i, stop, target):
    """Buy at the open after day i: (last day held, return after costs), None when the open is outside the exits."""
    entry = b[i + 1][1]
    if not stop < entry < target * 0.99:
        return None
    for j in range(i + 1, i + HOLD + 1):
        if b[j][3] <= stop:  # when one bar touches both, count the stop
            return j, min(stop, b[j][1]) / entry - 1 - SWING_COST
        if b[j][2] >= target:
            return j, max(target, b[j][1]) / entry - 1 - SWING_COST
    return j, b[j][4] / entry - 1 - SWING_COST


def swing_trades(x, setup, any_day=False):
    """Rows of (time, return, ratio of gain to risk), one trade at a time."""
    b, out, i = x["bars"], [], 260
    while i < len(b) - HOLD - 1:
        found = setup(x, i, any_day) if not any_day or i % 11 == 0 else None
        trade = swing_trade(b, i, *found) if found else None
        if trade:
            entry = b[i + 1][1]
            out.append((b[i][0], trade[1], (found[1] - entry) / (entry - found[0])))
            i = trade[0]
        i += 1
    return out


def odds(trades, ratio):
    """Win rate and average result, in percent, of the third of past trades with the closest gain to risk."""
    near = sorted(trades, key=lambda x: abs(math.log(x[2] / ratio)))[:max(1, len(trades) // 3)]
    return (round(100 * sum(x[1] > 0 for x in near) / len(near), 1), round(100 * sum(x[1] for x in near) / len(near), 2))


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
            "year": [r for r in bars(d) if r[0] > now - 366 * 86400],
            "provisional": provisional, "top": list(itertools.accumulate((r[4] for r in b), max)),
            "orb": [t for t in map(orb_trade, past) if t]}


def swing_signal(x, past):
    i = len(x["bars"]) - 1
    for rule, setup in (("low", low_setup), ("strong", strong_setup)):
        found = setup(x, i) if past[rule] and "market" in x else None
        p = x["price"]
        if not found or not found[0] < p < found[1] * 0.99:
            continue
        (stop, target), atr, last = found, x["ind"]["atr"][i], x["bars"][i]
        win, avg = odds(past[rule], (target - p) / (p - stop))
        return {"rule": rule, "signal_day": dt.datetime.fromtimestamp(last[0], dt.timezone.utc).strftime("%Y-%m-%d"),
                "provisional": x["provisional"], "win_pct": win, "expected_pct": avg,
                "entry": p, "limit": p + 0.5 * atr, "target": target, "stop": stop,
                "gain_pct": round(100 * (target / p - 1), 2), "risk_pct": round(100 * (1 - stop / p), 2),
                "max_days": HOLD, "chased": abs(p - last[4]) > atr}
    return None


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
            res, k = fetch("EUR%s=X" % c.upper(), "2y", "1d"), 100 if c == "GBp" else 1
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


def year_range(rows, rate=1.0, past=()):
    """[lowest, highest] price of the rows, each day at its own exchange rate. Not adjusted, as chart sites show it."""
    def side(k):
        return [c for _, c in closes_in_eur(
            [[dt.datetime.fromtimestamp(r[0], dt.timezone.utc).strftime("%Y-%m-%d"), r[k]] for r in rows], rate, past)]
    return [min(side(3)), max(side(2))]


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
    markets = {}
    for name in sorted({home_index(x["symbol"]) for x in data}):
        try:
            res = fetch(name, "10y", "1d")
            markets[name] = market_days(finished(bars(res), res["meta"], now))
        except (RuntimeError, KeyError) as exc:
            errors.append("%s, no swing rule for its market: %s" % (name, exc))
    stocks = [x for x in data if not x["symbol"].startswith("^") and "=" not in x["symbol"]]
    rank_strength(stocks)
    for x in stocks:
        x["market"] = markets.get(home_index(x["symbol"]), {})
    trades = {name: [t for x in stocks for t in swing_trades(x, setup, any_day)] for name, setup, any_day in (
        ("low", low_setup, False), ("any_low", low_setup, True), ("strong", strong_setup, False),
        ("any_strong", strong_setup, True))}
    back = {k: stats(v) for k, v in trades.items()}
    back["orb30"] = stats([t for x in data for t in x["orb"]])
    try:  # for information: no rule uses it
        v = bars(fetch("^VIX", "1mo", "1d"))
        vix = {"price": round(v[-1][4], 2), "before": round(v[-2][4], 2)}
    except (RuntimeError, KeyError, IndexError) as exc:
        vix = None
        errors.append("^VIX: %s" % exc)
    rates, past = eur_rates(x["currency"] for x in data)
    out = {"as_of_utc": dt.datetime.fromtimestamp(now, dt.timezone.utc).strftime("%Y-%m-%d %H:%M"), "per_eur": rates,
           "backtest": back, "swing": [], "intraday": [], "errors": errors, "scanned": len(data), "vix": vix,
           "rising": {k: last_known(v, int(now // 86400), 12) for k, v in markets.items()}}
    for x in data:
        base = {k: x[k] for k in ("symbol", "name", "currency", "price", "quote_age_min", "open")}
        base["tradingview"] = tradingview(x["symbol"], x["exchange"])
        base["closes"] = [[dt.datetime.fromtimestamp(b[0], dt.timezone.utc).strftime("%Y-%m-%d"), round(b[4], 6)]
                          for b in x["bars"][-60:]]
        base["year"] = year_range(x["year"])
        for kind, sig in (("swing", swing_signal(x, trades)), ("intraday", intraday_signal(x))):
            if sig:
                if kind == "intraday":
                    sig["win_pct"], sig["expected_pct"] = back["orb30"]["win_pct"], back["orb30"]["avg_pct"]
                sig["tradable"] = back[sig["rule"]]["tradable"]
                rate = rates.get(x["currency"])
                if rate and not x["symbol"].startswith("^") and "=" not in x["symbol"]:
                    for k in ("entry", "limit", "stop", "target"):
                        if k in sig:
                            sig[k + "_eur"] = round(sig[k] / rate, 4)
                    sig["closes_eur"] = closes_in_eur(base["closes"], rate, past.get(x["currency"], []))
                    sig["year_eur"] = year_range(x["year"], rate, past.get(x["currency"], []))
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
        print("  %-10s %5d trades  win %s%%  average %s%%  halves %s  %s" % (
            k, v["trades"], v["win_pct"], v["avg_pct"], v.get("halves_avg_pct"),
            "tradable" if v["tradable"] else "NOT TRADABLE: no edge"))
    print("\nMarkets: " + ", ".join("%s %s" % (k, "rising" if v else "falling") for k, v in r["rising"].items()))
    if r.get("vix"):
        print("VIX: %.1f (%.1f the day before)" % (r["vix"]["price"], r["vix"]["before"]))
    print("\nSwing")
    for s in r["swing"]:
        print("  %-10s %-6s win %s%%  expected %+.2f%%  entry %.5g %s  target %.5g (+%s%%)  stop %.5g (-%s%%)  %d days at most%s%s" % (
            s["symbol"], s["rule"], s["win_pct"], s["expected_pct"], s["entry"], s["currency"], s["target"], s["gain_pct"],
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
    ap.add_argument("--gettex", action="store_true", help="link the charts to gettex and price the setups there, in euros (use with --top)")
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
