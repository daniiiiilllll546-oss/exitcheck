"""HTML pages. Answer first: what the bag is marked at, and what selling it would actually pay."""
from html import escape

TONE = {"CLEAN": "no", "COSTLY": "warn", "WIDE": "yes", "UNKNOWN": "unk", "FROZEN": "yes"}
WORD = {"CLEAN": "Clean exit", "COSTLY": "Costly exit", "WIDE": "Wide gap", "UNKNOWN": "Unknown", "FROZEN": "Frozen"}

CSS = """
:root{--ink:#17213a;--panel:#212d4b;--line:#34426a;--text:#eef2f8;--mute:#9aa8c7;
--yes:#ff6a45;--no:#5ed3a4;--warn:#ffb93e;--unk:#9aa8c7}
*{box-sizing:border-box;margin:0;padding:0}
body{background:var(--ink);color:var(--text);font:18px/1.45 "Avenir Next",system-ui,sans-serif;padding:40px 52px}
main{max-width:1176px;margin:0 auto}
h1,h2,.big,.pill,.sym,.n{font-family:"Avenir Next Condensed","Arial Narrow",sans-serif;font-weight:800}
.addr{color:var(--mute);font-size:16px;letter-spacing:.02em}
.answer{display:grid;grid-template-columns:1fr 1fr auto;gap:28px;align-items:end;margin:18px 0 8px}
.answer p{color:var(--mute);font-size:17px}
.big{font-size:84px;line-height:1;display:block}
.big.get{color:var(--no)}
.gapbox{background:var(--yes);color:var(--ink);border-radius:10px;padding:16px 22px;text-align:right}
.gapbox.warn{background:var(--warn)}.gapbox.no{background:var(--no)}.gapbox.unk{background:var(--unk)}
.gapbox .n{font-size:54px;line-height:1;display:block}
.note{color:var(--mute);font-size:16px;margin-top:6px}
h2{font-size:30px;margin:34px 0 14px}
.card{background:var(--panel);border-radius:10px;padding:20px 22px;margin-bottom:14px;display:grid;
grid-template-columns:220px 1fr 1fr 1.6fr;gap:22px;align-items:center}
.sym{font-size:40px;line-height:1}
.pill{display:inline-block;margin-top:8px;font-size:20px;padding:5px 11px;border-radius:6px;color:var(--ink);background:var(--unk)}
.pill.yes{background:var(--yes)}.pill.no{background:var(--no)}.pill.warn{background:var(--warn)}
.card .n{font-size:44px;line-height:1;display:block}
.card .n.get{color:var(--no)}.card .n.unk{color:var(--unk)}
.card small{color:var(--mute);font-size:14px;display:block}
.why{list-style:none;font-size:15px;line-height:1.4}
.why li{padding:3px 0;border-bottom:1px solid var(--line)}
.why li:last-child{border:0}
.why .bad{color:var(--yes)}.why .ok{color:var(--no)}
.src{grid-column:1/-1;font-size:13px;color:var(--mute)}
.src a{color:var(--text);margin-right:14px}
.skip{display:grid;grid-template-columns:repeat(4,1fr);gap:12px;margin-top:10px}
.skip div{border-top:2px solid var(--line);padding-top:10px}
.skip .n{font-size:40px;display:block}
footer{margin-top:30px;color:var(--mute);font-size:14px}
.tiles{display:grid;grid-template-columns:repeat(4,1fr);gap:12px;margin-top:22px}
.tile{border-radius:10px;padding:18px;min-height:150px;display:flex;flex-direction:column;justify-content:space-between;background:var(--panel)}
.tile .n{font-size:72px;line-height:1}
.tile.no .n{color:var(--no)}.tile.yes .n{color:var(--yes)}.tile.warn .n{color:var(--warn)}
table{width:100%;border-collapse:collapse;margin-top:12px;font-size:16px}
td,th{padding:9px 12px 9px 0;border-top:2px solid var(--line);text-align:left}
th{color:var(--mute);font-weight:600}
h1{font-size:60px;line-height:1}
@media(max-width:900px){body{padding:24px 18px}.answer,.card,.skip,.tiles{grid-template-columns:1fr}.big{font-size:56px}}
"""


def shell(title, body):
    return ("<!doctype html><html lang=en><head><meta charset=utf-8>"
            "<meta name=viewport content='width=device-width,initial-scale=1'>"
            "<title>%s</title><style>%s</style></head><body><main>%s</main></body></html>") % (escape(title), CSS, body)


def money(v):
    if v is None:
        return "?"
    return "$" + (format(round(v), ",d") if abs(v) >= 100 else "%.2f" % v)


def gap_tone(gap):
    if gap is None:
        return "unk"
    return "no" if gap < 0.02 else "warn" if gap < 0.10 else "yes"


def card(h):
    tone = TONE.get(h["status"], "unk")
    if h["sim"] == "ok":
        proof = "<li class=ok>Sell simulated OK on Solana: clears the %s minimum.</li>" % money(h.get("min_out"))
    else:
        proof = "<li class=bad>Not confirmed: %s</li>" % escape(h["sim"])
    est = ("<li>ESTIMATE from pool reserves, not a quote: %s before fees.</li>" % money(h["estimate"])
           if h.get("estimate") is not None else "")
    why = "".join("<li>%s</li>" % escape(w) for w in h["why"])
    gap = "" if h.get("gap") is None else "<small>gap %.1f%%</small>" % (100 * h["gap"])
    links = "".join("<a href='%s'>%s</a>" % (escape(u, quote=True), escape(k)) for k, u in h["links"].items() if u)
    sell = ("<span class='n get'>%s</span>" % money(h["executable"]) if h.get("executable") is not None
            else "<span class='n unk'>Unknown</span>")
    return ("<div class=card><div><span class=sym>%s</span><span class='pill %s'>%s</span></div>"
            "<div><small>CoinGecko mark</small><span class=n>%s</span></div>"
            "<div><small>Selling it all gets</small>%s%s</div>"
            "<ul class=why>%s%s%s</ul><div class=src>Sources: %s</div></div>") % (
        escape(h["symbol"]), tone, WORD.get(h["status"], h["status"]), money(h["mark"]), sell, gap,
        proof, est, why, links)


def report_page(r):
    c = r["counts"]
    diff = r["mark_total"] - r["exec_total"]
    gap = diff / r["mark_total"] if r["mark_total"] else None
    gap_text = "?" if gap is None else ("-%.1f%%" % (100 * gap) if gap >= 0 else "+%.1f%%" % (-100 * gap))
    body = (
        "<div class=addr>Wallet %s &middot; %s</div>"
        "<div class=answer><div><p>CoinGecko marks it at</p><span class=big>%s</span></div>"
        "<div><p>Selling now would get</p><span class='big get'>%s</span></div>"
        "<div class='gapbox %s'><span class=n>%s</span>%s lost to the exit</div></div>"
        "<p class=note>Across %d holding%s whose sale was quoted and simulated. %s</p>"
        "<h2>Holding by holding</h2>%s"
        "<h2>Not checked</h2><div class=skip>"
        "<div><span class=n>%d</span>under the %s dust floor (%s)</div>"
        "<div><span class=n>%d</span>past the holding cap (%s)</div>"
        "<div><span class=n>%d</span>with no CoinGecko price</div>"
        "<div><span class=n>%d</span>USDC, already cash</div></div>"
        "<footer>Mark value: %s. Sell value: Jupiter quote into USDC, unsigned transaction run through Solana "
        "simulateTransaction. Nothing signed or sent. Unknown means the check could not finish, not that the token "
        "cannot be sold. Not advice. Data provided by <a href='https://www.coingecko.com/en/api' style='color:inherit'>CoinGecko</a>.%s</footer>"
    ) % (escape(r["wallet"]), escape(r["at"]), money(r["mark_total"]), money(r["exec_total"]), gap_tone(gap), gap_text,
         "" if gap is None else " " + money(abs(diff)),
         r["proven"], "" if r["proven"] == 1 else "s",
         "%d more (%s at mark) could not be confirmed." % (r["unknown"], money(r["unknown_mark"])) if r["unknown"] else "",
         "".join(card(h) for h in r["holdings"]) or "<p>Nothing to check.</p>",
         c["dust"], money(c["dust_floor"]), money(c["dust_usd"]), c["capped"], money(c["capped_usd"]), c["unpriced"], c["cash"],
         escape(r["provider"]), "<br>Failed requests: " + escape(", ".join(r["errors"])) if r["errors"] else "")
    return shell("exitcheck %s" % r["wallet"], body)


def scorecard_page(g):
    t = g["tally"]
    graded = t["hit"] + t["false alarm"] + t["missed"] + t["quiet"]
    rows = "".join(
        "<tr><td>%s</td><td>%s</td><td>%s</td><td>%s</td><td>%s</td><td>%s</td></tr>" % (
            escape(r["at"]), escape(r["subject"]), escape(r.get("symbol") or "?"), "alert" if r["alert"] else "",
            "?" if r.get("change") is None else "%+.1f%%" % (100 * r["change"]), escape(r["result"]))
        for r in sorted(g["rows"], key=lambda r: (not r["alert"], r["at"]), reverse=False)[:40])
    body = (
        "<div class=addr>exitcheck scorecard &middot; graded %s</div>"
        "<h1>%d alert%s logged. %d graded so far.</h1>"
        "<p class=note>An alert is right when the pool price fell %d%% or more within %d minutes. Every observation "
        "without an alert is graded too, so drops the watch missed are counted. Observations from %s to %s.</p>"
        "<div class=tiles><div class='tile no'><span class=n>%d</span>Alerts followed by a drop</div>"
        "<div class='tile warn'><span class=n>%d</span>Alerts with no drop</div>"
        "<div class='tile yes'><span class=n>%d</span>Drops with no alert</div>"
        "<div class=tile><span class=n>%d</span>Pending (too recent)</div></div>"
        "<p class=note>Quiet and correct: %d. No price data: %d.</p>"
        "<h2>Observations</h2><table><tr><th>When (UTC)</th><th>Subject</th><th>Token</th><th></th><th>Price after</th><th>Result</th></tr>%s</table>"
        "<footer>Prices: CoinGecko pool OHLCV, 5-minute candles. Data provided by CoinGecko. Small samples prove little; "
        "the counts above are everything logged, nothing left out.</footer>"
    ) % (escape(g["at"]), g["alerts"], "" if g["alerts"] == 1 else "s", graded, round(100 * g["drop"]), g["horizon"],
         escape(g["first"] or "?"), escape(g["last"] or "?"), t["hit"], t["false alarm"], t["missed"], t["pending"],
         t["quiet"], t["no data"], rows or "<tr><td colspan=6>Nothing logged yet. Run watch first.</td></tr>")
    return shell("exitcheck scorecard", body)
