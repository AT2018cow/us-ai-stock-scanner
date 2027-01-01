"""English reading views of a single sealed SIP session. Never select or rerank."""
from html import escape
from itertools import groupby

from bs4 import BeautifulSoup

from ..decision.attention import decision_metric_value
from ..decision.review import issuer_cik
from .momentum_watch import WATCH_CARD_COUNT
from .reading_lists import daily_lists, restore_extra_reports, take_reports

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


WATCH = "Momentum Watch"
ACTION = "Action List"
OUTSIDE = "Off-List Priority"
GROWTH = "Growth Leaders"
SECONDARY = "Secondary Watch"
WEEK = "Official weekly review"
PREFIX = {WATCH: "watch", ACTION: "card", OUTSIDE: "outside", GROWTH: "growth",
          SECONDARY: "secondary", WEEK: "week"}


def positions(lists):
    result = {}
    for name, members in lists.items():
        for i, symbol in enumerate(members, 1):
            result.setdefault(symbol, {})[name] = i
    return result


def exclusion_check(gate):
    metric = gate.get("metric")
    label_text = {
        "relative_strength_60d_qqq": "Defensive confirmation · RS60 vs QQQ",
        "return_20d": "Defensive confirmation · 20D return",
    }.get(metric, gate.get("label") or metric or "Check")
    value = gate.get("observed")
    if value is None:
        observed = "N/A"
    elif isinstance(value, (int, float)) and not isinstance(value, bool):
        if metric in {"relative_strength_60d_qqq", "return_20d"} or gate.get("key") in {
            "ret20_band", "ret60_trend", "rs60_qqq", "drawdown_cap", "volatility_cap",
        }:
            observed = f"{value:.2%}"
        elif gate.get("key") in {"sma50_band", "sma200_trend", "ma_alignment"}:
            observed = f"{value:.4f}×"
        else:
            observed = f"{value:.3f}"
    else:
        observed = readable(str(value))
    target = gate.get("target")
    required = readable(str(target)) if target is not None else "N/A"
    status = " · Unknown" if gate.get("status") == "UNKNOWN" else ""
    return f"{escape(label_text)}{status} {observed} (required {required})"


def why_outside(d, record, trusted_cap):
    if d.action_state.value == "PRIORITY_REVIEW":
        reason = ("Shortlist capacity reached" if trusted_cap and record.get("reason") == "outside_capacity"
                  else "Qualified for Priority Review · Selection reason unavailable")
        return f"<p>Why outside Action List · {reason}</p>"
    issues = [exclusion_check(g) for g in record.get("actionBlockers", [])]
    issues.extend(exclusion_check(g) for g in record.get("marketLegs", [])
                  if g["status"] in {"BLOCK", "UNKNOWN"})
    issues.extend(exclusion_check(g) for g in record.get("blockers", []))
    summary = ' · '.join(issues[:3]) or 'Reason unavailable'
    result = f'<p>Why not Priority Review · {summary}</p>'
    if issues[3:]:
        more = ''.join(f'<li>{issue}</li>' for issue in issues[3:])
        result += (f'<details><summary>Additional checks ({len(issues)-3})</summary>'
                   f'<ul>{more}</ul></details>')
    return result


def card(d, name, ranks, reports, *, row=None, record=None, trusted_cap=False, verified=(), memberships=()):
    record = record or {}
    symbol = escape(d.symbol)
    i = ranks[name]
    primary = next(iter(ranks))
    q = d.quality
    gate = next((g for g in d.entry.gate_results if g.gate_key == "ret20_band"), None)
    value = gate.raw_observed if gate and gate.raw_observed is not None else getattr(gate, "observed", None)
    change = f"{value:+.1%}" if isinstance(value, (float, int)) else "N/A"
    tags = [f"{other} #{rank}" for other, rank in ranks.items() if other != name]
    attrs = ""
    why = []
    if row:
        tags.insert(0, SHAPES[row.shape])
        attrs = f' data-shape="{row.shape}" data-grade="{row.grade}"'
        close = f"${row.close:,.2f}" if row.close is not None else "N/A"
        why.append(f"20D {change} · RS60 vs QQQ {row.rs*100:+.1f} pp · Close {close} · "
                   f"SMA50 {row.sma:.3f}× · 60D {row.r60:+.1%}")
    elif name == ACTION:
        why.append({"grace": "Grace retention", "retained_priority": "Retained priority",
                    "new_priority_slot": "New priority"}.get(record.get("reason"), "Official daily selection"))
        if record.get("reason") == "grace":
            tags.insert(0, "Grace retention")
    elif name == OUTSIDE:
        why.append("Priority Review outside the daily shortlist")
    elif name == SECONDARY:
        why.append("Archived B-grade, Entry ready group" if name in verified else "Archived selection")
    elif name == WEEK:
        why.append("Official weekly selection")
    elif name == GROWTH and name not in verified:
        why.append("Archived selection")
    if GROWTH in ranks and GROWTH in verified:
        rev = decision_metric_value(d, "revenue_yoy")
        facts = (f"Revenue growth {rev:+.1%} · " if rev is not None else "") + f"Quality {score(q.score)}"
        why.append(f"<p>Also in Growth #{ranks[GROWTH]} · {facts}</p>" if name != GROWTH else facts)
    tags.extend(memberships)
    if any(item.code == "pre_earnings_window_risk" for item in q.risks):
        tags.append("Earnings risk")
    if q.grade.value == "UNRATED":
        tags.append("Quality unavailable")
    if d.entry.market_asof != d.decision_date:
        tags.append("Check market date")
    if name != WEEK and OUTSIDE not in ranks and ACTION not in ranks:
        why.append("<p>Outside daily list</p>")
    if name not in (ACTION, WEEK):
        why.append(why_outside(d, record, trusted_cap))
    if primary == name:
        body = evidence(d) + str(reports.get(d.symbol, '<p>Full report unavailable</p>'))
    else:
        place = f"{primary} · #{ranks[primary]}"
        target = f"{PREFIX[primary]}-{ranks[primary]}"
        body = (f'<p>Evidence · {escape(d.symbol)} · {place}</p>'
                f'<button type="button" hidden data-jump="{target}" data-from="{name}">View in {place}</button>')
    cls = "listing weekly-stock" if name == WEEK else "listing"
    badge = f'<small>{" · ".join(tags)}</small>' if tags else ""
    return (f'<details class="{cls}" id="{PREFIX[name]}-{i}" tabindex="-1"{attrs}>'
            f'<summary class="row"><span aria-label="List rank {i}">{i:02}</span><b>{symbol}</b><span>{q.grade.value}</span>'
            f'<span>Val {score(q.component_scores.get("valuation_context"))}</span>'
            f'<span>Entry {score(d.entry.score)}</span><strong>20D {change}</strong>'
            f'<span>{label(d.entry.state.value)}</span>{badge}</summary>'
            f'<div class="expand"><p>Formal action · {label(d.action_state.value)} · Overall rank #{d.priority}</p>'
            f'<div>{"Why on list" if name in (ACTION, WEEK) else "Why here"} · {"".join(why)}</div>'
            f'{body}</div></details>')


def cards(name, symbols, render_card):
    parts = []
    for i, symbol in enumerate(symbols):
        if i == WATCH_CARD_COUNT:
            parts.append(f'<details id="{PREFIX[name]}-rest"><summary>Show remaining '
                         f'{len(symbols)-i}</summary>')
        parts.append(render_card(name, symbol))
    if len(symbols) > WATCH_CARD_COUNT:
        parts.append('</details>')
    return ''.join(parts)


def momentum(screen, decisions, render_card=None):
    count = len(screen.watch)
    parts = [panel_start(WATCH, f"{count} stocks", key="momentum-watch",
                         note="For research only. Not an entry signal.")]
    if screen.gaps:
        parts.append(f'<p class="alert">{screen.gaps} A/B excluded · incomplete data</p>')
    if not count:
        return "".join(parts) + '<p>No matches with sufficient evidence.</p></details>'
    parts.append('<p class="note">20D return, then strength vs QQQ and quality</p>'
                 '<div id="watch-controls" hidden><label><input type="checkbox"> A only</label>'
                 '<select aria-label="Momentum pattern"><option value="">All patterns</option>' +
                 ''.join(f'<option value="{k}">{v}</option>' for k, v in SHAPES.items()) +
                 '</select><output></output></div>')
    if render_card is None:
        ranks = positions({WATCH: screen.watch})

        def render_card(name, symbol):
            return card(decisions[symbol], name, ranks[symbol], {}, row=screen.rows[symbol])
    return ''.join(parts) + cards(WATCH, screen.watch, render_card) + '</details>'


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


def research_tags(d, topics, downside):
    tags = []
    if topics and set(d.source_lists).intersection(("low_value", "industry_trend", "momentum")):
        tags.append("Topic Screens")
    cik = issuer_cik(d.provenance.get("cik"))
    if cik and downside and downside.get(d.symbol) == cik:
        tags.append("Downside Research")
    return tags


def snapshot(current, screen, original, records, reports=None, short_members=None):
    if reports is None:
        reports = take_reports(original)
    decisions = {d.symbol: d for d in current.decisions}
    lists, verified, extras, status, downside = daily_lists(current, screen, original, decisions)
    topics = any(fold.summary.get_text(strip=True).startswith("Topic Screens· Completed")
                 for fold in extras)
    ranks = positions(lists)
    restore_extra_reports([*extras, *downside], reports, set(ranks))
    by_symbol = {r["symbol"]: r for r in records}
    cap = current.manifest.get("input_provenance", {}).get("decision_attention_cap")
    trusted = type(cap) is int and cap >= max(1, len(current.daily), len(current.manifest["weekly_symbols"]))

    def render_card(name, symbol):
        return card(decisions[symbol], name, ranks[symbol], reports, record=by_symbol[symbol],
                    memberships=research_tags(decisions[symbol], topics, short_members),
                    trusted_cap=trusted, verified=verified, row=screen.rows[symbol] if name == WATCH else None)

    market = market_label(records, current.decisions)
    parts = [f'<header id="top" tabindex="-1"><h1>Daily Snapshot</h1>'
             f'<p>{len(decisions):,} stocks · {market} market · {len(current.daily)} on list</p>'
             '<p>Action List is the official shortlist. Research views can overlap.</p></header>']
    if current.manifest.get("input_provenance", {}).get("stale_market_data_fallback_used"):
        parts.append('<p class="alert">Stale market data fallback used. Check dates before review.</p>')
    parts.append(momentum(screen, decisions, render_card))
    parts.append(panel_start(ACTION, f"{len(current.daily)} stocks", key="actions",
                             note="Official shortlist order with retention rules"))
    if not current.daily:
        parts.append("<p>No stocks on the formal list.</p>")
    for state, group in groupby(current.daily, key=lambda s: decisions[s].action_state.value):
        group = list(group)
        parts.append(f'<details class="action-group" open><summary>{label(state)} · {len(group)}</summary>')
        parts.extend(render_card(ACTION, s) for s in group)
        parts.append("</details>")
    parts.append("</details>")
    parts.append(panel_start(OUTSIDE, f"{len(lists[OUTSIDE])} stocks", key="off-list",
                             note="Priority Review outside the daily shortlist · Overall priority order"))
    parts.append(cards(OUTSIDE, lists[OUTSIDE], render_card) + "</details>")
    research = []
    for name, order in [(GROWTH, "Quality, revenue growth and strength vs QQQ"),
                        (SECONDARY, "Overall priority within the archived B-ready group")]:
        if name not in lists:
            continue
        members = lists[name]
        group = panel_start(name, f"{len(members)} stocks", key=PREFIX[name], level=3,
                            note=order if name in verified else "Archived order")
        for other in (WATCH, OUTSIDE):
            count = len(set(members).intersection(lists[other]))
            if count:
                group += f'<p>{count} also in {other} · {len(members)-count} outside {other}</p>'
                break
        research.append(group + cards(name, members, render_card) + '</details>')
    research.extend(map(str, extras))
    count = f"{len(research)} screens" if research else "Unavailable"
    parts.extend([panel_start("Research Watch", count, key="research"),
                  *(research or ['<p>Unavailable</p>']), "</details>"])
    parts.append(panel_start("Downside Research", key="downside",
                             note=status or ("No archived screen" if not downside else "")))
    parts.extend(map(str, downside) if downside else ["<p>No archived downside screen available.</p>"])
    parts.append("</details>")
    parts.append(panel_start("Coverage & methodology") +
                 '<p>List rank is local to each list. Overall rank is the archived pool priority. '
                 'Off-List Priority includes all qualifying stocks outside the daily list, including '
                 'names absent from the original report. Counts overlap across research views.</p>'
                 '<p>Momentum Watch excludes daily members and Priority Review. Sort by 20D return, '
                 '60D strength vs QQQ and quality descending, then symbol ascending. '
                 'N/A indicates unavailable evidence. Scores are on a 0–1 scale.</p>')
    if GROWTH in verified:
        parts.append('<p>Growth order · Quality + 0.5 × clip(Revenue YoY, 0, 1) + '
                     '0.5 × clip(RS60 vs QQQ, 0, 1) − earnings penalty (0.06 in the pre-earnings window). '
                     'Compare at six decimals, then quality and entry scores descending, then symbol ascending.</p>')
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
.row{display:grid;grid-template-columns:2rem 1fr 2rem 1fr 1.2fr 1.4fr 2fr 1rem;align-items:center;
gap:.24rem .5rem;font-size:.91rem;padding:.8rem .25rem;list-style:none}
.row::-webkit-details-marker{display:none}
.row::after{content:"+";grid-column:-2;grid-row:1;text-align:center;color:var(--link)}
[open]>.row::after{content:"−"}
.row span:nth-child(3){color:var(--link);background:var(--callout);font-weight:600;
font-size:.78rem;text-align:center;border-radius:.32rem;padding:.08rem .22rem}
.row strong{color:var(--text)}
.row small{grid-column:2/-1;color:var(--link);margin:0;font-size:.78rem;font-weight:500}
.return-link{font:inherit;color:var(--link);background:var(--page);border:1px solid var(--border);
border-radius:.4rem;padding:.4rem;cursor:pointer}
.listing[open],summary.row:hover{background:var(--panel)}
.expand,.company{padding:.3rem .8rem 1rem;font-size:.93rem}
.company{background:var(--page);border-radius:.6rem}
.company h1{font-size:1.4rem}
[hidden]{display:none!important}
@media(max-width:760px){
.row{grid-template-columns:1.4rem minmax(0,1fr) 1.8rem 2.6rem minmax(0,1.6fr) 1rem;
gap:.2rem .32rem;font-size:.83rem;padding:.6rem 0}
.row span:first-child{font-size:.74rem}
.row span:nth-child(4),.row span:nth-child(5),.row span:nth-child(7){grid-row:2;font-size:.76rem;letter-spacing:-.02em}
.row span:nth-child(4){grid-column:1/3}
.row span:nth-child(5){grid-column:3/5}
.row span:nth-child(7){grid-column:5/7;text-align:right}
.row strong{grid-column:4/6;grid-row:1;text-align:right}
.row small{grid-column:1/-1}
.expand,.company,details.inline-report{padding-inline:.45rem}
h2{margin-top:1rem}nav{padding-block:.22rem}.alert,.note{margin-block:.26rem}
}
"""
