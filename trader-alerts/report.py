#!/usr/bin/env python3
"""Turn the JSON of signals.py into a table with mini charts (trader-alerts).

    python3 signals.py --json --top 10 --symbols AAPL,ALV.DE > signals.json
    python3 report.py signals.json --html report.html --lang es

Prints a Markdown table (text sparkline, TradingView link) and, with --html,
writes one page with a small price chart per setup: the last 60 closes with
the entry, the target and the stop. Reads the file, asks nothing of the network.
"""
import argparse
import html
import json
import sys

BLOCKS = "\u2581\u2582\u2583\u2584\u2585\u2586\u2587\u2588"
TEXT = {
    "en": {"title": "Trading setups", "asset": "Asset", "chart": "Last 60 days", "win": "Win odds", "entry": "Entry",
           "target": "Target", "stop": "Stop", "avg": "Expected", "status": "Status", "view": "Open chart",
           "swing": "Swing", "intraday": "Intraday", "none": "No setups now.", "ok": "Valid",
           "prov": "Provisional until the close", "no": "Do not trade: loses in the backtest",
           "foot": "Delayed quotes, %s UTC. Education and tooling, not financial advice. Nothing was ordered."},
    "es": {"title": "Señales de trading", "asset": "Activo", "chart": "Últimas 60 ruedas", "win": "Prob. de ganar",
           "entry": "Entrada", "target": "Salida con ganancia", "stop": "Salida con pérdida", "avg": "Resultado esperado",
           "status": "Estado", "view": "Ver gráfico", "swing": "Swing", "intraday": "Intradía",
           "none": "No hay señales ahora.", "ok": "Válida", "prov": "Provisional hasta el cierre",
           "no": "No operar: pierde en la prueba histórica",
           "foot": "Precios con retraso, %s UTC. No es asesoramiento financiero. No se puso ninguna orden."},
}

CSS = """
:root{color-scheme:light dark;--page:#f9f9f9;--card:#fff;--ink:#191919;--ink2:#666;--line:#257de0;--rule:#e7e7e7}
@media (prefers-color-scheme:dark){:root{--page:#0b0b0b;--card:#191919;--ink:#efefef;--ink2:#9c9c9c;--line:#338ced;--rule:#303030}}
*{box-sizing:border-box}body{margin:0;padding:24px 16px;background:var(--page);color:var(--ink);font:14px/1.45 system-ui,sans-serif}
main{max-width:1160px;margin:auto}h1{font-size:22px;margin:0 0 4px}h2{font-size:16px;margin:28px 0 8px}p{color:var(--ink2);margin:0 0 12px}
.wrap{overflow-x:auto;background:var(--card);border:1px solid var(--rule);border-radius:8px}table{border-collapse:collapse;width:100%}
th,td{padding:10px 12px;text-align:left;border-top:1px solid var(--rule);vertical-align:middle}thead th{border-top:0;color:var(--ink2);font-weight:500;font-size:12px}
td.n{white-space:nowrap;font-variant-numeric:tabular-nums}small{color:var(--ink2);display:block}a{color:var(--line)}
svg{display:block;width:300px;height:96px}svg text{font-size:10px;fill:var(--ink2)}.ref{stroke:var(--ink2);stroke-width:1.5;stroke-dasharray:6 4;opacity:.7}
.px{fill:none;stroke:var(--line);stroke-width:2;stroke-linejoin:round}.dot{fill:var(--line);stroke:var(--card);stroke-width:2}.tip{min-height:18px;font-size:11px;color:var(--ink2)}
"""
JS = """
document.querySelectorAll('svg[data-p]').forEach(function(s){var p=JSON.parse(s.dataset.p),d=s.querySelector('.dot'),t=s.nextElementSibling,l=p[p.length-1];
function put(q){d.setAttribute('cx',q[0]);d.setAttribute('cy',q[1]);t.textContent=q[2]}put(l);
s.addEventListener('pointermove',function(e){var r=s.getBoundingClientRect(),x=(e.clientX-r.left)/r.width*300;
put(p.reduce(function(a,b){return Math.abs(b[0]-x)<Math.abs(a[0]-x)?b:a}))});s.addEventListener('pointerleave',function(){put(l)})});
"""


def spark(values, width=16):
    """A text sparkline of the last value of each of `width` equal slices."""
    n = len(values)
    if not n:
        return ""
    width = min(width, n)
    v = [values[(k + 1) * n // width - 1] for k in range(width)]
    lo, hi = min(v), max(v)
    return "".join(BLOCKS[round(7 * (x - lo) / (hi - lo))] if hi > lo else BLOCKS[3] for x in v)


def number(x, lang, signed=False):
    digits = 2 if abs(x) >= 1 else 4
    s = ("%+.*f" if signed else "%.*f") % (digits if not signed else 2, x)
    if not signed:
        s = "{:,.{}f}".format(x, digits)
    return s.translate(str.maketrans(",.", ".,")) if lang == "es" else s


def levels(s):
    """Entry, target, stop and closes in euros when there is a rate, else as quoted."""
    if "entry_eur" in s:
        return s["entry_eur"], s["target_eur"], s["stop_eur"], s["closes_eur"], "\u20ac"
    unit = "" if s["symbol"].startswith("^") else s["currency"] or ""
    return s["entry"], s["target"], s["stop"], s["closes"], unit


def status(s, t):
    return t["no"] if not s["tradable"] else t["prov"] if s.get("provisional") else t["ok"]


def cells(s, lang):
    entry, target, stop, closes, unit = levels(s)
    money = lambda x: (number(x, lang) + " " + unit).strip()
    return {"win": "%.0f%%" % s["win_pct"], "entry": money(entry),
            "target": money(target), "gain": number(100 * (target / entry - 1), lang, True) + "%",
            "stop": money(stop), "loss": number(100 * (stop / entry - 1), lang, True) + "%",
            "avg": number(s["expected_pct"], lang, True) + "%"}


def markdown(r, lang):
    t, out = TEXT[lang], []
    out.append("| " + " | ".join(["", t["asset"], t["chart"], t["win"], t["entry"], t["target"], t["stop"], t["avg"],
                                  t["status"], "TradingView"]) + " |")
    out.append("|" + "---|" * 10)
    for kind in ("swing", "intraday"):
        for s in r[kind]:
            c = cells(s, lang)
            out.append("| " + " | ".join([t[kind], "%s (%s)" % (s["name"].replace("|", "/"), s["symbol"]),
                                          spark([x[1] for x in levels(s)[3]]), c["win"], c["entry"],
                                          "%s (%s)" % (c["target"], c["gain"]), "%s (%s)" % (c["stop"], c["loss"]),
                                          c["avg"], status(s, t), "[%s](%s)" % (t["view"], s["tradingview"])]) + " |")
    return "\n".join(out) if r["swing"] or r["intraday"] else t["none"]


def svg(s, lang):
    t = TEXT[lang]
    entry, target, stop, closes, unit = levels(s)
    v = [x[1] for x in closes]
    lo, hi = min(v + [stop]), max(v + [target])
    right = 206.0  # the rest holds the labels
    y = lambda p: 8 + 80 * (hi - p) / ((hi - lo) or 1)
    pts = [[round(2 + (right - 8) * i / max(1, len(v) - 1), 1), round(y(p), 1),
            "%s: %s %s" % (d, number(p, lang), unit)] for i, (d, p) in enumerate(closes)]
    # labels keep 11 px between them even when the levels are close
    ty, ey, sy = y(target), y(entry), y(stop)
    ly = [min(ty, ey - 11), ey, max(sy, ey + 11)]
    names = {"en": ("Target", "Entry", "Stop"), "es": ("Objetivo", "Entrada", "Stop")}[lang]
    refs = "".join('<line class="ref" x1="0" x2="%g" y1="%.1f" y2="%.1f"/><text x="%g" y="%.1f">%s %s</text>'
                   % (right, a, a, right + 4, b + 3, n, number(p, lang))
                   for a, b, n, p in zip((ty, ey, sy), ly, names, (target, entry, stop)))
    line = " ".join("%g,%g" % (a, b) for a, b, _ in pts)
    return ('<svg viewBox="0 0 300 96" role="img" aria-label="%s" data-p="%s">%s<polyline class="px" points="%s"/>'
            '<circle class="dot" r="4" cx="%g" cy="%g"/></svg><div class="tip">%s</div>' % (
                html.escape("%s, %s" % (s["name"], t["chart"])), html.escape(json.dumps(pts)), refs, line,
                pts[-1][0], pts[-1][1], html.escape(pts[-1][2])))


def page(r, lang):
    t, body = TEXT[lang], []
    for kind in ("swing", "intraday"):
        if not r[kind]:
            continue
        rows = []
        for s in r[kind]:
            c = cells(s, lang)
            rows.append('<tr><td><b>%s</b><small>%s</small><a href="%s" target="_blank" rel="noopener">TradingView</a></td>'
                        '<td>%s</td><td class="n">%s</td><td class="n">%s</td><td class="n">%s<small>%s</small></td>'
                        '<td class="n">%s<small>%s</small></td><td class="n">%s</td><td>%s</td></tr>' % (
                            html.escape(s["name"]), html.escape(s["symbol"]), html.escape(s["tradingview"]), svg(s, lang),
                            c["win"], c["entry"], c["target"], c["gain"], c["stop"], c["loss"], c["avg"], status(s, t)))
        head = "".join("<th>%s</th>" % t[k] for k in ("asset", "chart", "win", "entry", "target", "stop", "avg", "status"))
        body.append('<h2>%s</h2><div class="wrap"><table><thead><tr>%s</tr></thead><tbody>%s</tbody></table></div>'
                    % (t[kind], head, "".join(rows)))
    return ('<!DOCTYPE html><html lang="%s"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width">'
            '<title>%s</title><style>%s</style></head><body><main><h1>%s</h1><p>%s</p>%s</main><script>%s</script></body></html>'
            % (lang, t["title"], CSS, t["title"], t["foot"] % r["as_of_utc"], "".join(body) or t["none"], JS))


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
