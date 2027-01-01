"""English reading views of a single sealed SIP session. Never select or rerank."""
from html import escape
from itertools import groupby

from bs4 import BeautifulSoup

from .momentum_watch import WATCH_CARD_COUNT

SHAPES = {"BREAKOUT": "Breakout", "RECOVERY": "Recovery", "LEADER": "Sustained leader"}
STATES = {"HOLD_MONITOR": "Hold / Monitor", "ENTRY_READY": "Entry ready"}


def label(key):
    return STATES.get(key, key.replace("_", " ").title())


def score(value):
    return "N/A" if value is None else f"{value:.2f}"


def jump(target, title):
    return f'<button type="button" hidden data-jump="{escape(target)}">{escape(title)}</button>'


def readable(text):
    for state in ("ENTRY_READY", "WATCH_PULLBACK", "WATCH_BREAKOUT", "HOLD_MONITOR",
                  "PRIORITY_REVIEW", "TREND_DAMAGED", "INSUFFICIENT_DATA"):
        text = text.replace(state, label(state))
    return escape(text)


def support(item):
    if isinstance(item.value, (float, int)):
        if item.metric in {"net_margin", "fcf_margin", "operating_margin", "revenue_yoy",
                           "adjusted_net_income_yoy", "operating_cash_flow_yoy", "fcf_yield"}:
            return f"{escape(item.label)} · {item.value:.1%}"
        if item.metric in {"ocf_to_net_income", "interest_coverage", "current_ratio"}:
            return f"{escape(item.label)} · {item.value:.2f}×"
    return readable(item.message or item.label)


def observation(gate):
    # Preserve precise sealed evidence alongside rounded explanations on failed gates.
    value = gate.raw_observed if gate.raw_observed is not None else gate.observed
    if not isinstance(value, (float, int)):
        return ""
    if gate.gate_key in {"ret20_band", "ret60_trend", "rs60_qqq", "drawdown_cap", "volatility_cap"}:
        return f" ({value * 100:.9g}%)"
    if gate.gate_key in {"sma50_band", "sma200_trend", "ma_alignment"}:
        return f" ({value:.9g}×)"
    return ""


def checks(d):
    gates = d.entry.gate_results
    issues = [f"<li><b>{escape(g.gate_label)}{observation(g)}</b> · {readable(g.reason)}</li>"
              for g in gates if g.blocking or g.status in {"WARN", "UNKNOWN"}]
    if issues:
        return '<ul class="issues">' + "".join(issues) + "</ul>"
    return "<p>No blocking entry checks.</p>" if gates else "<p>Entry checks unavailable.</p>"


def evidence(d):
    def items(title, reasons, formatter):
        if not reasons:
            return ""
        return f"<h4>{title}</h4><ul>" + "".join(
            f"<li>{formatter(r)}</li>" for r in reasons) + "</ul>"

    q = d.quality
    gates = {g.gate_key: g for g in d.entry.gate_results}
    price = []
    for key, name, fmt in (("sma50_band", "SMA50", ".3f"), ("ret20_band", "20D", "+.1%"),
                           ("ret60_trend", "60D", "+.1%")):
        g = gates.get(key)
        if g and isinstance(g.observed, (int, float)):
            price.append(f"{name} {g.observed:{fmt}}" + ("×" if key == "sma50_band" else ""))
    market = " · ".join(price) or "Price indicators unavailable"
    return (items("Support", q.positives[:3], support) +
            items("Risks & missing data", q.risks + q.missing + d.entry.risks,
                  lambda r: readable(r.message or r.label)) +
            f'<h4>Financial quality & valuation</h4><p>Quality {score(q.score)} · '
            f'Valuation {score(q.component_scores.get("valuation_context"))} · '
            f'Filing {escape(q.data_asof or "unavailable")}</p>'
            f'<h4>Price & entry</h4><p>{label(d.entry.state.value)} · Entry score {score(d.entry.score)}</p><p>{market}</p>' +
            checks(d) + f'<h4>Next review</h4><p>{readable(d.review_trigger or "No trigger recorded.")}</p>')


def company(d, archive):
    """Keep archived tables, optional modules and provenance in a native disclosure."""
    for li in archive.select("li"):
        if li.parent and li.get_text(strip=True).startswith(
            ("Ready age", "Previous action:", "State change:", "State change reason:", "previous_action_cik:")
        ):
            li.decompose()
    return (f'<article class="company"><h1>{escape(d.symbol)} · Company Report</h1>'
            f'<p>{escape(d.company_name or d.symbol)}</p>'
            f'<strong>{label(d.action_state.value)} · Grade {d.quality.grade.value}</strong>'
            f'{evidence(d)}<details><summary>Scorecard, checks &amp; original evidence</summary>'
            f'{archive}</details></article>')


def panel_start(title, count=None, *, key="", note="", level=2):
    """A native, independently expandable report section."""
    ident = f' id="{key}"' if key else ""
    badge = f" <small>{escape(str(count))}</small>" if count is not None else ""
    caption = f'<span class="caption">{escape(note)}</span>' if note else ""
    return (f'<details class="report-panel"{ident}><summary>'
            f'<h{level}>{escape(title)}{badge}{caption}</h{level}></summary>')


def momentum(screen, decisions):
    count = len(screen.watch)
    parts = [panel_start("Momentum Watch", count, key="momentum-watch",
                         note="For research only. Not an entry signal.")]
    if screen.gaps:
        parts.append(f'<p class="alert">{screen.gaps} A/B excluded · incomplete data</p>')
    if not count:
        return "".join(parts) + '<p>No matches with sufficient evidence.</p></details>'
    parts.append('<div id="watch-controls" hidden><label><input type="checkbox"> A only</label>'
                 '<select aria-label="Momentum pattern"><option value="">All patterns</option>' +
                 ''.join(f'<option value="{k}">{v}</option>' for k, v in SHAPES.items()) +
                 '</select><output></output></div>'
                 '<div class="row legend"><span>#</span><span>Symbol</span><span>Grade</span>'
                 '<span>Pattern</span><span>Valuation</span><span>20D</span></div>')
    for i, symbol in enumerate(screen.watch, 1):
        r = screen.rows[symbol]
        if i == WATCH_CARD_COUNT + 1:
            parts.append(f'<details id="watch-rest"><summary>Show remaining {count - WATCH_CARD_COUNT}</summary>')
        shape = SHAPES[r.shape]
        if r.entry == "TREND_DAMAGED":
            shape += " · Trend damaged"
        close = f"${r.close:,.2f}" if r.close is not None else "N/A"
        parts.append(
            f'<details class="listing" data-shape="{r.shape}" data-grade="{r.grade}">'
            f'<summary class="row"><span>{i:02}</span><b>{escape(symbol)}</b><span>{r.grade}</span>'
            f'<span>{shape}</span><span><i>Val </i>{score(r.valuation)}</span>'
            f'<strong><i>20D </i>{r.r20:+.1%}</strong></summary>'
            f'<div class="expand">Close {close} · Quality {score(r.quality)} · SMA50 {r.sma:.3f}×'
            f'<p>60D {r.r60:+.1%} · vs QQQ {r.rs*100:+.1f} pp</p>'
            f'<p>Entry · {label(r.entry)} &nbsp; Action · {label(r.action)}</p>'
            f'{checks(decisions[symbol])}</div></details>')
    if count > WATCH_CARD_COUNT:
        parts.append('</details>')
    return ''.join(parts) + '</details>'


def market_label(records, decisions):
    # marketLegs includes the restored confirmation checks for older SIP archives.
    if any(row["marketLegs"] for row in records) or any(
        risk.code == "defensive_market_regime" for d in decisions for risk in d.entry.risks
    ):
        return "Defensive"
    if any(g.gate_key == "market_regime" and g.status == "PASS"
           for d in decisions for g in d.entry.gate_results):
        return "Supportive"
    return "Unknown"


def snapshot(current, screen, original, records):
    decisions = {d.symbol: d for d in current.decisions}
    selected = [decisions[s] for s in current.daily]
    market = market_label(records, current.decisions)
    parts = [f'<header id="top" tabindex="-1"><h1>Daily Snapshot</h1>'
             f'<p>{len(decisions):,} stocks · {market} market · {len(selected)} on list</p></header>']
    if current.manifest.get("input_provenance", {}).get("stale_market_data_fallback_used"):
        parts.append('<p class="alert">Stale market data fallback used. Check dates before review.</p>')
    parts.append(momentum(screen, decisions))
    parts.append(panel_start("Action List", len(selected), key="actions"))
    if not selected:
        parts.append("<p>No stocks on the formal list.</p>")
    reports = {node.summary.get_text().removeprefix("Full Report · "): node
               for node in original.select("details.inline-report")}
    reasons = {r["symbol"]: r["reason"] for r in records}
    for state, group in groupby(enumerate(selected, 1), key=lambda pair: pair[1].action_state.value):
        group = list(group)
        parts.append(f'<details class="action-group" open><summary>{label(state)} · {len(group)}</summary>')
        for i, d in group:
            grace = reasons.get(d.symbol) == "grace"
            status = label(d.entry.state.value) + (" · Grace retention" if grace else "")
            parts.append(f'<details class="listing" id="card-{i}" tabindex="-1">'
                         f'<summary class="row formal"><span>{i:02}</span><b>{escape(d.symbol)}</b>'
                         f'<span>{d.quality.grade.value}</span><span>{status}</span>'
                         f'<strong>Entry {score(d.entry.score)}</strong></summary>'
                         f'<div class="expand"><b>{escape(d.company_name or d.symbol)}</b>'
                         f'{evidence(d)}{reports.get(d.symbol, "")}</div></details>')
        parts.append("</details>")
    parts.append("</details>")
    status = ""
    extras = []
    downside = []
    for fold in original.find_all("details", recursive=False):
        title = fold.summary.get_text(strip=True) if fold.summary else ""
        if title.startswith(("Downside Research", "Short Research")):
            status = title.partition("·")[2].strip()
            downside.extend(str(node) for node in fold.contents if node is not fold.summary)
        elif fold.get("class") == ["inline-csv"]:
            downside.append(str(fold))
        elif title.startswith(("Topic Screens", "Growth Leaders", "Secondary Radar")):
            extras.append(str(fold))
    # Earlier SIP layouts used headings with adjacent lists rather than folds.
    for heading in original.find_all("h2", recursive=False):
        title = heading.get_text(strip=True)
        if not title.startswith(("Growth Compounder Leaders", "Secondary Radar",
                                 "Short Research", "Downside Research", "Topic Screens")):
            continue
        nodes = []
        for sibling in heading.find_next_siblings():
            if sibling.name == "h2":
                break
            if sibling.name == "p" and sibling.find("a", id=True):
                break
            nodes.append(str(sibling))
        if title.startswith(("Short Research", "Downside Research")):
            downside.extend(nodes)
        else:
            extras.append(f"<details><summary>{escape(title)}</summary>{''.join(nodes)}</details>")
    if not downside and (attachment := original.select_one("details.inline-csv")):
        downside.append(str(attachment))
    parts.append(panel_start("Downside Research", key="downside",
                             note=status or ("No archived screen" if not downside else "")))
    parts.extend(downside or ["<p>No archived downside screen available.</p>"])
    parts.append("</details>")
    if extras:
        parts.extend([panel_start("Additional Research", len(extras)), *extras, "</details>"])
    parts.append(panel_start("Coverage & methodology") +
                 '<p>Momentum Watch ranks eligible A/B names outside the daily list and priority review '
                 'by 20-day return, 60-day strength vs QQQ, quality and symbol. '
                 'N/A indicates unavailable evidence. Scores are on a 0–1 scale.</p>'
                 f'<p>{len(screen.capacity)} priority names outside the daily list.</p>')
    header = original.select_one("h1 + ul")
    for li in header.find_all("li", recursive=False) if header else ():
        if li.get_text(strip=True).startswith(("Pool & Concentration", "Quality-Integrity", "Market data")):
            parts.append(f'<p>{escape(li.get_text(" ", strip=True))}</p>')
    parts.append('</details>' + jump("top", "Back to top"))
    return BeautifulSoup("".join(parts), "html.parser")


STYLE = """
.report-content{max-width:60rem;line-height:1.5;font-variant-numeric:tabular-nums;overflow-wrap:anywhere}
.report-content nav,.note,.row span,header p{color:var(--muted)}
html{--muted:#a6b9c2;--warn:#f6c977}
html[data-theme=light]{--muted:#435662;--warn:#844600}
nav{font-size:.78rem;letter-spacing:.09em;text-transform:uppercase;border:none}
h1{font-size:1.65rem;margin:.2rem 0;letter-spacing:-.035em}
h2{font-size:1.26rem;letter-spacing:-.02em;margin:1.4rem 0 .4rem}
h2 small{color:var(--accent);margin-left:.25rem;font-size:.85em}
h3,h4{font-size:.92rem;margin:1.25rem 0 .3rem;color:var(--link)}
p,ul{margin:.35rem 0 .75rem}ul{padding-left:1.3rem}
header p,.note,.alert,#watch-controls{font-size:.86rem}
.alert,.issues b{color:var(--warn)}
#watch-controls:not([hidden]){display:flex;align-items:center;gap:.45rem;flex-wrap:wrap}
select{font:inherit;background:var(--panel);color:var(--text);padding:.35rem;border:1px solid var(--border);border-radius:.35rem}
input{accent-color:var(--accent)}#watch-controls{margin:.6rem 0}
details{border-radius:.5rem}
details.report-panel{padding:0 .8rem;margin:.55rem 0}
.report-content:has(> #actions):not(:has(> details[open]))>button[data-jump="top"]{display:none}
.report-panel>summary{display:flex;align-items:center;justify-content:space-between;gap:.6rem;padding:.8rem 0}
.report-panel>summary::-webkit-details-marker{display:none}
.report-panel>summary::after{content:"+";color:var(--link);font-size:1.15rem}
.report-panel[open]>summary::after{content:"−"}
.report-panel>summary:is(:hover,:focus-visible) h2,.report-panel>summary:is(:hover,:focus-visible) h3{color:var(--link)}
details.report-panel>summary :is(h2,h3){font-size:1.04rem;color:var(--text);margin:0;border:none;padding:0}
.report-panel small{color:var(--accent);margin-left:.28rem}
.report-panel .caption{display:block;font-size:.78rem;font-weight:400;color:var(--muted);letter-spacing:normal}
.action-group{background:var(--page);padding:.45rem;border:none}
.action-group>summary{color:var(--link);font-weight:600;padding:.25rem}
details.listing{margin:0;border:none;border-top:1px solid var(--border);border-radius:0;padding:0;background:none}
.row{display:grid;grid-template-columns:2rem 1fr 1fr 2fr 1fr 1fr 1rem;align-items:center;
gap:.45rem;font-size:.93rem;padding:.8rem .25rem}
.row.formal{grid-template-columns:2rem 1fr 1fr 3fr 1.4fr 1rem}
.row::-webkit-details-marker{display:none}
.row::after{content:"+";text-align:center;color:var(--link)}
[open]>.row::after{content:"−"}
.row i,.legend::after{display:none}
.row:not(.legend) span:nth-child(3){color:var(--link);background:var(--callout);font-weight:600;
font-size:.78rem;justify-self:start;text-align:center;min-width:1.55rem;border-radius:.32rem;padding:.08rem .22rem}
.row span:nth-child(5),.row strong,.legend span:last-child{text-align:right}
.row strong{color:var(--accent)}.row.formal strong{color:var(--text)}
.row.legend{font-size:.78rem;padding-block:.5rem}
.listing[open],summary.row:hover{background:var(--panel)}
.expand,.company{padding:.3rem .8rem 1rem;font-size:.93rem}
.company{background:var(--page);border-radius:.6rem}
.company h1{font-size:1.4rem}
[hidden]{display:none!important}
@media(max-width:640px){
.row.legend{display:none}
.row,.row.formal{grid-template-columns:1.45rem minmax(3.3rem,max-content) 1fr auto 1rem;gap:.12rem .45rem;padding:.53rem 0}
.row i{display:inline;font-style:normal;font-size:.76rem;color:var(--muted)}
.row span:first-child{font-size:.75rem}
.row span:nth-child(4){grid-column:2/4;grid-row:2;font-size:.8rem}
.row span:nth-child(5){grid-column:4;grid-row:2;font-size:.8rem}
.row strong{grid-column:4;grid-row:1}.row::after{grid-column:5;grid-row:1/3}
.row.formal span:nth-child(4){grid-column:2/5}
.expand,.company,details.inline-report{padding-inline:.45rem}
h2{margin-top:1rem}nav{padding-block:.22rem}.alert,.note{margin-block:.26rem}
}
"""
