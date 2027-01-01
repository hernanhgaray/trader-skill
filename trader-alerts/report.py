#!/usr/bin/env python3
"""Turn the JSON of signals.py into a table with mini charts (trader-alerts).

    python3 signals.py --json --top 10 --symbols AAPL,ALV.DE > signals.json
    python3 report.py signals.json --html report.html --lang es

Prints a Markdown table (price now, exits, TradingView link) and, with --html,
writes one page with a price chart per setup: the last 60 closes, the profit
zone up to the target and the loss zone down to the stop. Prices are in
euros when there is a rate, with one decimal (two under 10). Reads the file, no network.
"""
import argparse
import datetime as dt
import html
import json
import sys
from zoneinfo import ZoneInfo

TEXT = {
    "en": {"title": "Trading setups", "asset": "Asset", "win": "Win odds", "now": "Price now", "max": "Do not pay more than",
           "over": "Buy if it breaks", "target": "Sell with a gain", "stop": "Sell with a loss", "avg": "Expected",
           "status": "Status", "view": "Open chart", "swing": "Swing", "intraday": "Intraday", "none": "No setups now.",
           "ok": "Confirmed", "prov": "Provisional", "no": "Do not trade: loses in the backtest",
           "low": "Falling market", "strong": "Rising market", "orb30": "Intraday",
           "chart": "closing price, last 3 months", "year": "Low / high, 1 year",
           "gx": "gettex buy / sell", "last": "closed, last", "nogx": "no data, Yahoo price", "late": "Out of range: do not buy",
           "foot": "Delayed quotes, %s UTC. Education and tooling, not financial advice. Nothing was ordered."},
    "es": {"title": "Señales de trading", "asset": "Activo", "win": "Prob. de ganar", "now": "Precio actual",
           "max": "No pagar más de", "over": "Comprar si supera", "target": "Vender con ganancia", "stop": "Vender con pérdida",
           "avg": "Resultado esperado", "status": "Estado", "view": "Ver gráfico", "swing": "Swing", "intraday": "Intradía",
           "none": "No hay señales ahora.", "ok": "Confirmada", "prov": "Provisional",
           "low": "Mercado en caída", "strong": "Mercado subiendo", "orb30": "Intradía",
           "no": "No operar: pierde en la prueba histórica", "chart": "precio de cierre, últimos 3 meses",
           "year": "Mín. / máx. 1 año", "gx": "Compra / venta en gettex", "last": "cerrado, último",
           "nogx": "sin datos, precio de Yahoo", "late": "Fuera de precio: no comprar",
           "foot": "Precios con retraso, %s UTC. No es asesoramiento financiero. No se puso ninguna orden."},
}

CSS = """
:root{color-scheme:light dark;--page:#f9f9f9;--card:#fff;--ink:#191919;--ink2:#666;--line:#257de0;--rule:#e7e7e7;--up:#0aac23;--down:#dc3c3d}
@media (prefers-color-scheme:dark){:root{--page:#0b0b0b;--card:#191919;--ink:#efefef;--ink2:#9c9c9c;--line:#338ced;--rule:#303030}}
*{box-sizing:border-box}body{margin:0;padding:24px 16px;background:var(--page);color:var(--ink);font:14px/1.4 system-ui,sans-serif}
main{max-width:1120px;margin:auto}h1{font-size:24px;margin:0 0 4px}h2{font-size:17px;margin:28px 0 12px}p{color:var(--ink2);margin:0}
.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,440px),1fr));gap:16px}
.card{background:var(--card);border:1px solid var(--rule);border-radius:12px;padding:16px}
.top{display:flex;justify-content:space-between;gap:12px;align-items:start}.top b{font-size:16px;display:block}.price{text-align:right;white-space:nowrap}
.price strong{font-size:20px;display:block;font-weight:600}small{color:var(--ink2);font-size:12px}
svg{display:block;width:100%;height:auto;margin:10px 0 0}svg text{font-size:12px;fill:var(--ink)}svg .d{fill:var(--ink2);font-size:11px}
.area{fill:var(--line);opacity:.1}.up{fill:var(--up);opacity:.16}.down{fill:var(--down);opacity:.13}.lvl{stroke:var(--ink2);stroke-width:1.5;stroke-dasharray:6 4;opacity:.7}
.px{fill:none;stroke:var(--line);stroke-width:2;stroke-linejoin:round}.dot{fill:var(--line);stroke:var(--card);stroke-width:2}
.tip{height:18px;font-size:12px;color:var(--ink2)}dl{display:grid;grid-template-columns:repeat(3,1fr);gap:10px;margin:10px 0 12px}
dt{color:var(--ink2);font-size:12px}dd{margin:0;font-weight:600}dd small{display:block;font-weight:400}
.end{display:flex;justify-content:space-between;gap:12px;border-top:1px solid var(--rule);padding-top:10px}a{color:var(--line)}
"""
JS = """
document.querySelectorAll('svg[data-p]').forEach(function(s){var p=JSON.parse(s.dataset.p),d=s.querySelector('.dot'),t=s.nextElementSibling,l=p[p.length-1];
function put(q){d.setAttribute('cx',q[0]);d.setAttribute('cy',q[1]);t.textContent=q[2]}
s.addEventListener('pointermove',function(e){var r=s.getBoundingClientRect(),x=(e.clientX-r.left)/r.width*440;
put(p.reduce(function(a,b){return Math.abs(b[0]-x)<Math.abs(a[0]-x)?b:a}))});s.addEventListener('pointerleave',function(){put(l)})});
"""
SIGNS = {"USD": "US$", "EUR": "\u20ac", "GBp": "p", "JPY": "\u00a5"}


def number(x, lang, signed=False):
    digits = 1 if signed or abs(x) >= 10 else 2 if abs(x) >= 0.1 else 4
    s = "{:{}{}.{}f}".format(x, "+" if signed else "", ",", digits)
    return s.translate(str.maketrans(",.", ".,")) if lang == "es" else s


def in_eur(s):
    """The same setup with every price in euros, when the scan had a rate."""
    if "entry_eur" not in s:
        return dict(s, unit="" if s["symbol"].startswith("^") else SIGNS.get(s["currency"], s["currency"] or ""))
    k = s["entry_eur"] / s["entry"]
    new = {f: s[f] * k for f in ("price", "entry", "limit", "target", "stop")}
    if "year" in s:
        new["year"] = s.get("year_eur") or [p * k for p in s["year"]]
    if s.get("gettex", {}).get("used"):
        new["price"] = new["entry"] = s["gettex"]["ask"]
    return dict(s, unit="\u20ac", closes=s.get("closes_eur") or [[d, c * k] for d, c in s["closes"]], **new)


def price(s, key, lang):
    return (number(s[key], lang) + " " + s["unit"]).strip()


def year(s, lang):
    return " / ".join(number(p, lang) for p in s["year"]) + " " + s["unit"] if "year" in s else ""


def quotes(s, lang):
    """Ask and bid at gettex with their time in Germany."""
    q, t = s.get("gettex"), TEXT[lang]
    if not q:
        return t["nogx"]
    at = dt.datetime.fromtimestamp(q["time"], ZoneInfo("Europe/Berlin"))
    return "%s / %s \u20ac (%s)" % (number(q["ask"], lang), number(q["bid"], lang), at.strftime("%H:%M") if q["live"]
                                  else "%s %s" % (t["last"], at.strftime("%d/%m %H:%M")))


def ready(s):
    """Prices in euros, and the most to pay: beyond it the odds shown no longer hold."""
    return in_eur(dict(s, limit=s.get("limit", s["entry"])))


def status(s, t):
    return t["no"] if not s["tradable"] else t["late"] if s.get("chased") else t["prov"] if s.get("provisional") else t["ok"]


def change(s, key, lang):
    return number(100 * (s[key] / s["entry"] - 1), lang, True) + "%"


def markdown(r, lang):
    t = TEXT[lang]
    # the status column only appears when some row is not a confirmed setup
    mixed = any(status(s, t) != t["ok"] for s in r["swing"] + r["intraday"])
    vix = [number(r["vix"]["price"], lang)] if r.get("vix") else []  # the same in every row, for information
    out = ["| " + " | ".join(["", t["asset"], t["now"], t["gx"], t["year"], t["max"], t["target"], t["stop"], t["win"], t["avg"]]
                             + ["VIX"] * len(vix) + [t["status"]] * mixed + ["TradingView"]) + " |", "|" + "---|" * (11 + len(vix) + mixed)]
    for kind in ("swing", "intraday"):
        for s in map(ready, r[kind]):
            limit = price(s, "limit", lang) if kind == "swing" else "%s %s" % (t["over"].lower(), price(s, "limit", lang))
            out.append("| " + " | ".join([
                t[s["rule"]], "%s (%s)" % (s["name"].replace("|", "/"), s.get("german_ticker", s["symbol"])), price(s, "price", lang), quotes(s, lang), year(s, lang), limit,
                "%s (%s)" % (price(s, "target", lang), change(s, "target", lang)),
                "%s (%s)" % (price(s, "stop", lang), change(s, "stop", lang)), "%.0f%%" % s["win_pct"],
                number(s["expected_pct"], lang, True) + "%"] + vix + [status(s, t)] * mixed
                + ["[%s](%s)" % (t["view"], s["tradingview"])]) + " |")
    return "\n".join(out) if r["swing"] or r["intraday"] else t["none"]


def svg(s, lang):
    t = TEXT[lang]
    v = [x[1] for x in s["closes"]]
    entry, target, stop = s["entry"], s["target"], s["stop"]
    lo, hi = min(v + [stop]), max(v + [target])
    right, top, tall = 330.0, 10.0, 150.0  # the labels go to the right of the plot
    y = lambda p: top + tall * (hi - p) / ((hi - lo) or 1)
    pts = [[round(4 + (right - 34) * i / max(1, len(v) - 1), 1), round(y(p), 1),
            "%s: %s" % (d, (number(p, lang) + " " + s["unit"]).strip())]
           for i, (d, p) in enumerate(s["closes"])]
    ty, ey, sy = y(target), y(entry), y(stop)
    # labels keep 14 px between them even when the levels are close
    ly = [min(ty, ey - 14), ey, max(sy, ey + 14)]
    names = {"en": ("Gain", "Entry", "Loss"), "es": ("Ganancia", "Entrada", "Pérdida")}[lang]
    zones = ('<rect class="up" x="0" width="%g" y="%.1f" height="%.1f"/><rect class="down" x="0" width="%g" y="%.1f" height="%.1f"/>'
             % (right, ty, ey - ty, right, ey, sy - ey))
    refs = "".join('<line class="lvl" x1="0" x2="%g" y1="%.1f" y2="%.1f"/><text x="%g" y="%.1f">%s %s</text>'
                   % (right, a, a, right + 6, b + 4, n, number(p, lang))
                   for a, b, n, p in zip((ty, ey, sy), ly, names, (target, entry, stop)))
    line = " ".join("%g,%g" % (a, b) for a, b, _ in pts)
    dates = '<text class="d" x="4" y="180">%s</text><text class="d" x="%g" y="180" text-anchor="end">%s</text>' % (
        s["closes"][0][0], pts[-1][0], s["closes"][-1][0])
    return ('<svg viewBox="0 0 440 186" role="img" aria-label="%s" data-p="%s">%s<polygon class="area" points="%g,%g %s %g,%g"/>%s'
            '<polyline class="px" points="%s"/><circle class="dot" r="5" cx="%g" cy="%g"/>%s</svg><div class="tip">%s</div>' % (
                html.escape("%s, %s" % (s["name"], t["chart"])), html.escape(json.dumps(pts)), zones, pts[0][0], top + tall,
                line, pts[-1][0], top + tall, refs, line, pts[-1][0], pts[-1][1], dates, t["chart"].capitalize()))


def card(s, lang):
    t = TEXT[lang]
    e = html.escape

    def item(label, key, extra=""):
        return "<div><dt>%s</dt><dd>%s<small>%s</small></dd></div>" % (
            label, e(price(s, key, lang)), extra)

    return ('<article class="card"><div class="top"><div><b>%s</b><small>%s \u00b7 %s \u00b7 %s<br>%s: %s<br>%s: %s</small></div>'
            '<div class="price"><small>%s</small><strong>%s</strong></div></div>%s<dl>%s%s%s</dl>'
            '<div class="end"><span>%s <b>%.0f%%</b> \u00b7 %s <b>%s%%</b></span><a href="%s" target="_blank" rel="noopener">TradingView</a></div></article>'
            % (e(s["name"]), e(s.get("german_ticker", s["symbol"])), t[s["rule"]], status(s, t), t["year"], e(year(s, lang)), t["gx"], e(quotes(s, lang)), t["now"], e(price(s, "price", lang)), svg(s, lang),
               item(t["over"] if s["rule"] == "orb30" else t["max"], "limit"),
               item(t["target"], "target", change(s, "target", lang)), item(t["stop"], "stop", change(s, "stop", lang)),
               t["win"], s["win_pct"], t["avg"], number(s["expected_pct"], lang, True), e(s["tradingview"])))


def page(r, lang):
    t = TEXT[lang]
    body = "".join('<h2>%s</h2><div class="grid">%s</div>' % (t[k], "".join(card(ready(s), lang) for s in r[k]))
                   for k in ("swing", "intraday") if r[k])
    return ('<!DOCTYPE html><html lang="%s"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width">'
            '<title>%s</title><style>%s</style></head><body><main><h1>%s</h1><p>%s</p>%s</main><script>%s</script></body></html>'
            % (lang, t["title"], CSS, t["title"], ("VIX %s. " % number(r["vix"]["price"], lang) if r.get("vix") else "") + t["foot"] % r["as_of_utc"], body or t["none"], JS))


def main(argv=None):
    ap = argparse.ArgumentParser(description="Table and mini charts from signals.py --json (trader-alerts).")
    ap.add_argument("file")
    ap.add_argument("--html", help="write the page with the charts here")
    ap.add_argument("--lang", choices=sorted(TEXT), default="en")
    ap.add_argument("--intraday", type=int, default=3, help="most intraday rows to show (default 3)")
    a = ap.parse_args(argv)
    with open(a.file, encoding="utf-8") as fh:
        r = json.load(fh)
    r["intraday"] = r["intraday"][:max(0, a.intraday)]
    if a.html:
        with open(a.html, "w", encoding="utf-8") as fh:
            fh.write(page(r, a.lang))
    print(markdown(r, a.lang))
    return 0


if __name__ == "__main__":
    sys.exit(main())
