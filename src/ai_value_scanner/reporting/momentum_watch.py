"""Standalone HTML fragments for the supplementary momentum research view."""
from html import escape
import re

from ..decision.momentum_watch import industries, persistent, trace


def displayed_symbols(markdown):
    # Count actual daily evidence links, never the directory of available files.
    return set(re.findall(r'\]\((?:\./)?detailed/([^/()]+)\.md\)', markdown))


def table(headers, rows):
    head = ''.join(f'<th>{escape(h)}</th>' for h in headers)
    body = ''.join('<tr>' + ''.join(f'<td>{escape(str(c))}</td>' for c in row) + '</tr>'
                   for row in rows)
    return f'<table><thead><tr>{head}</tr></thead><tbody>{body}</tbody></table>'


WATCH_CARD_COUNT = 15
LABELS = {"BREAKOUT": "强势突破", "RECOVERY": "强势修复", "LEADER": "持续领涨"}


def observation(days, symbol):
    streak = 0
    for d in trace(days, symbol):
        if symbol not in d.watch:
            return "今日新入" if streak == 1 else f"连续 {streak} 日"
        streak += 1
    return f"已观察 {streak} 日"


def render_watch(days):
    d = days[0]
    count = len(d.watch)
    parts = ['<section id="momentum-watch" tabindex="-1"><h2>强势股观察 · Momentum Watch</h2>',
             f'<p>仅供人工复核强势走势，不代表买点。命中 {count} 只 · 原日报未展示 '
             f'{len(set(d.watch)-d.visible)} 只 · 优先复核未入榜 {len(d.capacity)} 只 · '
             f'A/B 数据不足 {d.gaps} 只。</p>']
    groups, _, _, _ = industries(days)
    if groups:
        parts.append('<p>行业走强 · ' + '　'.join(f'SIC {k} {len(h)}/{n}' for k,n,h,*_ in groups if h)
                     + '（强势 / 可评公司）</p>')
    if not count:
        return ''.join(parts) + '<p>本日无可展示标的。</p></section>'
    parts.append('<p>按 20 日涨幅、相对 QQQ 强度、质量分降序及代码升序。展开可见原阻断项。</p>'
                 '<div id="watch-controls" hidden><label><input type="checkbox"> 仅 A 级</label> '
                 '<select aria-label="筛选形态"><option value="">全部形态</option>' +
                 ''.join(f'<option value="{k}">{v}</option>' for k,v in LABELS.items()) +
                 '</select> <output></output></div>')
    for i, s in enumerate(d.watch, 1):
        r = d.rows[s]
        attr = f'data-shape="{r.shape}" data-grade="{r.grade}"'
        label = f'{i} · {s} · {r.grade} · {LABELS[r.shape]} · 20日 {r.r20:+.1%}'
        if r.entry == 'TREND_DAMAGED':
            label += ' ⚠ 趋势受损'
        note = observation(days, s) + (' · 原日报亦有展示' if s in d.extra else '')
        value = '未知' if r.valuation is None else f'{r.valuation:.2f}'
        metrics = f'SMA50 {r.sma:.2f}× · 60日 {r.r60:+.1%} · RS60 {r.rs:+.1%} · 质量 {r.quality:.3f} · 估值 {value}'
        risk = f'{r.entry} / {r.action} · 阻断项 ' + ('、'.join(r.blockers) or '无')
        if i <= WATCH_CARD_COUNT:
            parts.append(f'<details {attr}><summary><b>{escape(label)}</b> · {note}</summary>'
                         f'<p>{metrics}</p><p>{escape(risk)}</p></details>')
        else:
            if i == WATCH_CARD_COUNT + 1:
                parts.append(f'<details id="watch-rest"><summary>展开其余 {count - WATCH_CARD_COUNT} 只</summary>'
                             '<table><thead><tr><th>标的与形态</th><th>动量与质量</th><th>正式判定</th></tr></thead><tbody>')
            parts.append(f'<tr {attr}><td>{escape(label)} · {note}</td><td>{metrics}</td><td>{escape(risk)}</td></tr>')
    if count > WATCH_CARD_COUNT:
        parts.append('</tbody></table></details>')
    return ''.join(parts) + '</section>'


def audit_rows(days):
    d = days[0]
    cases = []
    for s in d.reference - d.daily - d.capacity:
        if s not in d.rows:
            continue
        r = d.rows[s]
        history = list(trace(days, s))
        missed = sum(s in a.reference and s not in a.visible for a in history[:5])
        hits = ' · '.join(f'{sum(s in a.watch for a in history[:n])}/{len(history[:n])}' for n in (5,10,20))
        first = next((a for a in reversed(history) if s in a.visible or s in a.watch), None)
        since = '未见'
        if first:
            start = first.closes[s]
            since = first.day
            if start and start > 0 and r.close:
                since += f' · 原始收盘 {r.close/start-1:+.1%}'
        status = '旧栏目' if s in d.extra else '观察栏新增' if s in d.watch else '仍未展示'
        if any(s in a.daily for a in history):
            status += ' · 曾入主榜'
        cases.append((missed, r.r20, s, (f'#{r.rank} {s} {r.grade} {r.r20:+.1%}', status,
                     f'{missed}/{min(5,len(history))}', hits, since, r.entry, '、'.join(r.blockers) or '无')))
    return [row for *_,row in sorted(cases, key=lambda x: (-x[0],-x[1],x[2]))[:15]]


def render_audit(days):
    d = days[0]
    counts = []
    for a in days[:5]:
        ref = a.reference
        counts.append([a.day, len(ref) or '无样本', *(len(ref & group) for group in
                       (a.daily, a.extra, set(a.watch[:10]), set(a.watch), set(a.watch)-a.visible,
                        ref-a.visible-set(a.watch)))])
    groups, small, unknown, missing = industries(days)
    sector = [(k, f'{len(h)}/{n} ({len(h)/n:.0%})', f'{mid:+.1%}', f'{diff*100:+.1f} pp',
               f'{new}/{total}' if total else '未知', '、'.join(h[:3])) for k,n,h,mid,diff,new,total in groups]
    persistence = (f'连续可比 5 日中至少 3 日入围且入围时均遗漏 · 原日报 {len(persistent(days))} 只，'
                   f'加观察栏后 {len(persistent(days,"watch"))} 只。') if len(days)>=5 else '不足 5 日，持续遗漏未知。'
    return ('<section id="watch-audit" tabindex="-1"><h2>周度遗漏审计</h2>'
            '<p>全池有效 20 日涨幅前 10% 中的 A/B，公司按代码去重。各栏有重合。</p>' +
            table(['日期','参照','主榜','旧补充','观察前10','观察全部','新增','仍遗漏'], counts) +
            f'<p>{persistence} 本日榜外非优先案例最多 15 只。命中为观察栏次数 / 可观察日，首次可见限窗口内，原始收盘变化未调整拆股。'
            f'缺少完整指标的参照股票 {len(d.reference-d.rows.keys())} 只。</p>' +
            table(['全池排名','展示','5日原遗漏','5/10/20日命中','首次可见','Entry','阻断项'], audit_rows(days)) +
            '<h2>行业集体走强</h2><p>按 SIC 前两位统计 A/B，每家取优先命中、涨幅最高的股类。'
            '5 日新增指窗口前未在栏中、窗口内出现的公司。</p>' +
            table(['SIC','强势占比','20日中位','相对全池','5日新增/可比','代表'], sector) +
            f'<p>无分类 {unknown} 家 · 缺 CIK {missing} 只 · 不足 5 家的组（SIC / 家数）' +
            '，'.join(f'{k}/{n}' for k,n in sorted(small.items())) + '</p></section>')
