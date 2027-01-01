"""Publish a portable, offline reading copy of validated production SIP reports."""
from __future__ import annotations

import fcntl
from datetime import datetime, timedelta, timezone
from functools import lru_cache
from hashlib import sha256
from html import escape
from importlib.resources import files
import json
import logging
from math import isfinite
import os
from pathlib import Path
import re
import shutil
from tempfile import TemporaryDirectory, mkdtemp
from typing import Callable

from bs4 import BeautifulSoup, NavigableString, Tag
from markdown_it import MarkdownIt

from ..decision.model import ActionState, stock_decisions_from_jsonl
from ..decision.research_workflow import ResearchArchive, build_research_day, prior_session
from .publication import read_latest_publication, validate_publication_reports
from .reading_lists import take_reports
from .review_brief import judgment
from . import daily_snapshot, trend_review


_TAGS = set("p h1 h2 h3 h4 h5 h6 ul ol li table thead tbody tr th td b strong em code pre "
            "blockquote br hr a details summary".split())
_MARKDOWN = MarkdownIt("commonmark", {"html": True}).enable("table")
_DAY = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")
_LOG = logging.getLogger(__name__)
_DARK_COLORS = """color-scheme:dark;--page:#141a1e;--text:#e1ebea;--panel:#1c2529;
--border:#3b4b4e;--link:#9ce6d7;--accent:#84d6be;--callout:#203531;
--callout-link:#a9e4d4;--callout-link-text:#132c26"""
_STYLE = """
html:not([data-theme]),html[data-theme="light"]{color-scheme:light;--page:#fafbf9;--text:#21313d;--panel:#fff;--border:#bdc9c7;
--link:#075955;--accent:#24685b;--callout:#edf4ee;--callout-link:#215a50;--callout-link-text:#fff}
*{box-sizing:border-box}html{background:var(--page);color:var(--text)}
body{margin:0 auto;padding:1.25rem;max-width:72rem;font:1rem/1.65 "Source Sans 3","Noto Sans CJK SC",system-ui,sans-serif}
body.portable-report{padding:0;max-width:none;overflow:hidden}
.report-scroll{height:100vh;height:100dvh;overflow:auto;overscroll-behavior:contain;-webkit-overflow-scrolling:touch}
.report-content{max-width:72rem;margin-inline:auto;padding:clamp(.75rem,3vw,1.25rem)}
.report-anchor{display:block;scroll-margin-block-start:.5rem}
nav{display:flex;gap:.75rem;flex-wrap:wrap;border-bottom:1px solid var(--border);padding:.5rem 0}
a{color:var(--link)}
h1,h2,h3{line-height:1.3;overflow-wrap:anywhere}h2{margin-top:2rem}
details{background:var(--panel);padding:.65rem clamp(.5rem,2vw,1rem);
border:1px solid var(--border);margin:.55rem 0}summary{cursor:pointer}
.inline-report>summary,.inline-csv>summary{color:var(--link);font-weight:600}
.inline-report h1{font-size:1.35rem}.inline-report h2{font-size:1.15rem}
button[data-jump]{font:inherit;color:var(--link);background:var(--panel);border:1px solid var(--border);
border-radius:.3rem;padding:.05rem .4rem;margin:.12rem 0;cursor:pointer;text-align:left;max-width:100%}
:focus-visible{outline:2px solid var(--accent);outline-offset:2px}
table{display:block;overflow:auto;border-collapse:collapse}th,td{padding:.3rem .65rem;
border:1px solid var(--border);text-align:left}th{background:var(--callout)}
pre{overflow:auto}code{overflow-wrap:anywhere}li{margin:.24rem 0}
.latest{padding:1.2rem 1.5rem;background:var(--callout);border-left:4px solid var(--accent)}
.latest + .latest{margin-top:1rem}
.latest h2{margin:0}.latest a{display:inline-block;padding:.45rem 1rem;margin:.1rem .4rem .1rem 0;
background:var(--callout-link);color:var(--callout-link-text);border-radius:.3rem}.archive{padding-left:1.25rem}
""" + f"""
@media (prefers-color-scheme: dark) {{html:not([data-theme="light"]){{{_DARK_COLORS}}}}}
html[data-theme="dark"]{{{_DARK_COLORS}}}
"""
_JUMPS = """
(() => {
    const report = document.getElementById('report-scroll');
    const filters = document.getElementById('watch-controls');
    if (filters) {
        filters.hidden = false;
        filters.addEventListener('change', () => {
            const grade = filters.querySelector('input').checked;
            const shape = filters.querySelector('select').value;
            let visible = 0;
            report.querySelectorAll('[data-shape]').forEach(row => {
                row.hidden = (grade && row.dataset.grade !== 'A') || (!!shape && row.dataset.shape !== shape);
                if (!row.hidden) visible++;
            });
            filters.querySelector('output').textContent = visible + ' 只';
            const rest = document.getElementById('watch-rest');
            if (rest) {
                rest.hidden = !rest.querySelector('tr[data-shape]:not([hidden])');
                rest.open = !rest.hidden && !!(grade || shape);
            }
        });
    }
    const links = [...report.querySelectorAll('button[data-from]')];
    function describeLinks() {
        for (const link of links) {
            const target = document.getElementById(link.dataset.jump);
            if (!link.dataset.title) link.dataset.title = link.textContent;
            link.textContent = target.hidden ? 'Clear filters & view · ' + link.dataset.title : link.dataset.title;
        }
    }
    if (filters && links.length) filters.addEventListener('change', describeLinks);
    let back;
    function remember(link, target) {
        if (back) back.remove();
        const position = report.scrollTop;
        const opened = new Set(report.querySelectorAll('details[open]'));
        const grade = filters?.querySelector('input');
        const shape = filters?.querySelector('select');
        const savedGrade = grade?.checked, savedShape = shape?.value;
        if (target.hidden && filters) {
            grade.checked = false;
            shape.value = '';
            filters.dispatchEvent(new Event('change'));
        }
        back = document.createElement('button');
        back.type = 'button';
        back.className = 'return-link';
        back.textContent = '← Back to ' + link.dataset.from;
        back.onclick = () => {
            back.remove();
            if (filters) {
                grade.checked = savedGrade;
                shape.value = savedShape;
                filters.dispatchEvent(new Event('change'));
            }
            report.querySelectorAll('details').forEach(fold => fold.open = opened.has(fold));
            link.focus({preventScroll: true});
            report.scrollTop = position;
        };
        target.querySelector('.expand').prepend(back);
    }
    report.addEventListener('click', event => {
        const button = event.target.closest('button[data-jump]');
        if (!button) return;
        const target = document.getElementById(button.dataset.jump);
        if (!target) return;
        if (button.dataset.from) remember(button, target);
        for (let fold = target.closest('details'); fold; fold = fold.parentElement.closest('details')) {
            fold.open = true;
        }
        if (target.tagName === 'A' && target.id.startsWith('card-')) {
            const card = (target.closest('p') || target).nextElementSibling;
            if (card?.tagName === 'DETAILS') card.open = true;
        }
        target.focus({preventScroll: true});
        target.scrollIntoView({block: 'start', inline: 'nearest'});
    });
    report.querySelectorAll('button[data-jump]').forEach(button => { button.hidden = false; });
})();
"""


def _page(title: str, body: str, *, report_context: str = "", english: bool = False, extra_style: str = "") -> str:
    if report_context:
        jumps = _JUMPS
        if english:
            # The compact overflow uses the same expandable rows as the first 15.
            jumps = jumps.replace("tr[data-shape]", "[data-shape]").replace("' 只'", "' matches'")
        region = "Report content" if english else "报告正文"
        body_class = ' class="portable-report"'
        content = (f'<main id="report-scroll" class="report-scroll" tabindex="0" aria-label="{region}">'
                   f'<div class="report-content"><nav><span>{escape(report_context)}</span></nav>{body}</div></main>'
                   f'<script>{jumps}</script>')
    else:
        body_class = ""
        content = f"<main>{body}</main>"
    lang = "en" if english else "zh-CN"
    style = _STYLE + (daily_snapshot.STYLE if english else "") + extra_style
    return f"""<!doctype html>
<html lang="{lang}" data-theme="dark"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>{escape(title)}</title><style>{style}</style></head><body{body_class}>{content}</body></html>
"""


def _remove_link(link: Tag) -> None:
    parent = link.parent
    before, after = link.previous_sibling, link.next_sibling
    if isinstance(before, NavigableString) and before.rstrip().endswith("·"):
        before.replace_with(before.rstrip()[:-1].rstrip())
    elif isinstance(after, NavigableString) and after.lstrip().startswith("·"):
        after.replace_with(after.lstrip()[1:].lstrip())
    link.decompose()
    if parent.name in {"p", "li"} and parent.find() is None and not parent.get_text(strip=True):
        parent.decompose()


def _body(markdown: str, *, id_prefix: str = "", load_detail: Callable[[str], str | None] | None = None,
          short_csv: str | None = None, company_view: Callable | None = None) -> BeautifulSoup:
    # Keep only allowed markup and attributes from the archived Markdown.
    # Navigation controls and expandable attachments are generated here.
    document = BeautifulSoup(_MARKDOWN.render(markdown), "html.parser")
    for element in document.find_all(["script", "style"]):
        element.decompose()
    anchors = {tag["id"] for tag in document.find_all("a", id=True)}
    for tag in document.find_all(True):
        if tag.name not in _TAGS:
            tag.unwrap()
            continue
        attrs = tag.attrs
        tag.attrs = {}
        if tag.name == "details" and "open" in attrs:
            tag["open"] = ""
        if tag.name == "a":
            if anchor := attrs.get("id"):
                tag["id"] = id_prefix + anchor
                tag["class"] = "report-anchor"
                tag["tabindex"] = "-1"
            if href := attrs.get("href"):
                tag["href"] = href
    detail_count = 0
    for link in document.select("a[href]"):
        href = link["href"]
        path, sep, fragment = href.partition("#")
        if not path and sep:
            if fragment in anchors:
                link.name = "button"
                del link["href"]
                link["type"] = "button"
                link["data-jump"] = id_prefix + fragment
                link["hidden"] = ""
            else:
                link.unwrap()
            continue
        if href.startswith(("https://", "http://")):
            continue
        relative = path.removeprefix("./")
        if short_csv is not None and relative == "short_candidates.csv":
            disclosure = document.new_tag("details", attrs={"class": "inline-csv"})
            summary = document.new_tag("summary", string="Short candidates CSV")
            content = document.new_tag("pre", string=short_csv)
            disclosure.extend([summary, content])
            if paragraph := link.find_parent("p"):
                label = link.get_text(strip=True)
                if paragraph.get_text(strip=True) in {label, f"CSV:{label}"}:
                    paragraph.replace_with(disclosure)
                else:
                    paragraph.insert_after(disclosure)
                    _remove_link(link)
            else:
                link.replace_with(disclosure)
        elif load_detail is not None and (source := load_detail(relative)) is not None:
            detail_count += 1
            disclosure = document.new_tag("details", attrs={"class": "inline-report"})
            summary = document.new_tag("summary", string=f"Full Report · {Path(relative).stem}")
            disclosure.append(summary)
            prefix = Path(relative).stem if company_view else detail_count
            detail = _body(source, id_prefix=f"full-{prefix}-")
            if company_view:
                detail = BeautifulSoup(company_view(Path(relative).stem, detail), "html.parser")
            disclosure.extend(list(detail.contents))
            if paragraph := link.find_parent("p"):
                paragraph.insert_after(disclosure)
            elif container := link.find_parent(["li", "td", "th"]):
                container.append(disclosure)
            else:
                link.insert_after(disclosure)
            if link.get_text(strip=True) == Path(relative).stem:
                link.unwrap()
            else:
                _remove_link(link)
        else:
            if relative.split("?", 1)[0] in {
                "../action_list.md", "../weekly_review.md",
                "../../reports/review.html", "../../../reports/review.html",
            }:
                _remove_link(link)
            else:
                link.unwrap()
    return document


def render_portable_report(
    title: str, markdown: str, *, context: str, load_detail: Callable[[str], str | None] | None = None,
    short_csv: str | None = None,
) -> str:
    """Render a standalone report with the same detail and scrolling contract."""
    return _page(title, str(_body(markdown, load_detail=load_detail, short_csv=short_csv)), report_context=context)


def _export_day(snapshot: Path, current: ResearchArchive, previous: ResearchArchive | None,
                history: Path, penalties: tuple[float, ...], dates, sessions) -> dict:
    day = snapshot.parent.name
    manifest = current.manifest
    daily = (snapshot / "action_list.md").read_text(encoding="utf-8")
    weekly = (snapshot / "weekly_review.md").read_text(encoding="utf-8")
    # Only ship evidence linked by the validated lists. Extra files in an
    # archive can be local operator notes unrelated to the publication.
    symbols = {item.symbol for item in current.decisions}
    research = build_research_day(current, previous, penalties)
    by_symbol = {d.symbol: d for d in current.decisions}
    for record in research["records"]:
        change = record["change"]
        prior_action = ActionState(change["action"][0]) if change["comparable"] else None
        record["judgment"] = judgment(by_symbol[record["symbol"]], prior_action=prior_action)
    detail_paths = {f"detailed/{s}.md" for s in symbols if Path(s).name == s}
    detail_sources: dict[str, str] = {}

    def load_detail(relative: str) -> str | None:
        if relative not in detail_paths:
            return None
        if relative not in detail_sources:
            detail_sources[relative] = (snapshot / relative).read_text(encoding="utf-8")
        return detail_sources[relative]

    csv_path = snapshot / "short_candidates.csv"
    short_csv = csv_path.read_bytes() if manifest.get("short_research") and csv_path.is_file() else None
    stage = history / day
    (stage / "detailed").mkdir(parents=True)

    def save(path: Path, title: str, body: BeautifulSoup | str, *, english=False, extra_style="") -> None:
        context = f"SIP Close · {day}" if english else f"正式 SIP · {day} · {title}"
        page = _page(f"{day} · {title}", str(body), report_context=context, english=english, extra_style=extra_style)
        path.write_text(page, encoding="utf-8")

    csv_text = short_csv.decode("utf-8") if short_csv is not None else None

    def company_view(symbol, archive):
        return daily_snapshot.company(by_symbol[symbol], archive)

    original = _body(daily, load_detail=load_detail, short_csv=csv_text, company_view=company_view)
    weekly_doc = _body(weekly, load_detail=load_detail, short_csv=csv_text, company_view=company_view)
    reports = take_reports(original, weekly_doc)
    save(stage / "daily.html", "Daily Snapshot",
         daily_snapshot.snapshot(current, sessions[0].view, original, research["records"],
                                 reports, sessions[0].downside), english=True)

    save(stage / "weekly.html", "Trend Review", trend_review.render(current, dates, sessions, weekly_doc, reports),
         english=True, extra_style=trend_review.STYLE)
    if short_csv is not None:
        (stage / "short_candidates.csv").write_bytes(short_csv)
    for relative, source in sorted(detail_sources.items()):
        path = Path(relative)
        save(stage / path.with_suffix(".html"), path.stem, company_view(path.stem, _body(source)), english=True)

    research["detailSymbols"] = sorted(Path(p).stem for p in detail_sources)
    payload = json.dumps(research, ensure_ascii=True, allow_nan=False, separators=(",", ":")).replace("<", "\\u003c")
    (stage / "review-data.js").write_text(f"window.receiveResearchDay({payload});\n", encoding="utf-8")
    return research


def _stage_session_section(stage: Path, root: Path, output: Path, *, feed: str, exported_at: datetime,
                           delay_minutes: int, refresh_minutes: int) -> tuple[str, str, dict]:
    from ..session_calendar import Venue, session_clock
    from ..session_replay import _time
    from .session import read_session_publication_receipt, read_session_report, session_publications
    from .session_home import SessionHomeReport, render_session_home
    from .session_review import PHASE_LABELS, load_session_review, review_option

    options = {}
    archive_root = output / "sessions" / "archive"
    if not archive_root.is_symlink():
        for folder in archive_root.glob("*"):
            try:
                if not folder.is_symlink() and (folder / "review-data.js").is_file():
                    options[folder.name] = review_option(json.loads((folder / "review-option.json").read_bytes()), folder.name)
            except (OSError, ValueError, TypeError, KeyError, AttributeError):
                continue
    notices = '<p>以下为带截止时间的时段研究。正式最近发布见上方。</p>'
    recommended = []
    try:
        copies = []
        phases = set()
        for snapshot, manifest in session_publications(root, ignore_invalid=True):
            phase = manifest.get("phase")
            if phase not in PHASE_LABELS:
                continue
            try:
                html = read_session_report(snapshot)
                weekly = (read_session_report(snapshot, report="weekly.html")
                          if "weekly.html" in manifest["files_sha256"] else None)
                if manifest.get("clock_mode") == "recorded_capture":
                    delay = f"实际采集落后 {float(manifest['observed_delay_seconds']):.1f} 秒"
                else:
                    delay = f"模拟延迟 {int(manifest['clock_delay_seconds'])} 秒"
            except (OSError, ValueError, TypeError, KeyError, AttributeError) as exc:
                _LOG.warning("Omitting unreadable session report: %s", exc)
                continue
            key = None
            try:
                review, details = load_session_review(root, snapshot, manifest)
                key = review["digest"]
                option = review["session"]
                target = stage / "sessions" / "archive" / key
                target.mkdir(parents=True)
                encoded = json.dumps(review, ensure_ascii=True, allow_nan=False, separators=(",", ":")).replace("<", "\\u003c")
                (target / "review-data.js").write_text(f"window.receiveResearchDay({encoded});\n", encoding="utf-8")
                (target / "review-option.json").write_text(json.dumps(option), encoding="utf-8")
                (target / "daily.html").write_bytes(html)
                if weekly is not None:
                    (target / "weekly.html").write_bytes(weekly)
                for name, body in details.items():
                    file = target / name
                    file.parent.mkdir(exist_ok=True)
                    file.write_bytes(body)
                options[key] = option
            except (OSError, ValueError, TypeError, KeyError, AttributeError) as exc:
                if key is not None:
                    shutil.rmtree(stage / "sessions" / "archive" / key, ignore_errors=True)
                    key = None
                _LOG.warning("Omitting unavailable session review while keeping the standalone report: %s", exc)
            if manifest.get("clock_mode") == "recorded_capture" and manifest["feed"] == feed:
                try:
                    cutoff = _time(manifest["cutoff_utc"])
                    window = session_clock(cutoff - timedelta(microseconds=1),
                                           Venue.BOATS if feed == "boats" else Venue.NYSE_ARCA).window
                    if window is None or window.phase != phase or window.trade_date.isoformat() != manifest["trade_date"]:
                        raise ValueError("session report does not match the exchange calendar")
                    receipt = read_session_publication_receipt(root, snapshot)
                    readable = _time(receipt["verified_readable_at_utc"])
                    if cutoff <= readable <= exported_at:
                        digest = receipt["pointer"]["manifest_sha256"]
                        href = f"sessions/archive/{key}/daily.html" if key else f"sessions/verified/{digest}.html"
                        if not key:
                            target = stage / href
                            target.parent.mkdir(parents=True, exist_ok=True)
                            target.write_bytes(html)
                        recommended.append(SessionHomeReport(phase, window.trade_date, cutoff, readable, href, key))
                except (OSError, ValueError, TypeError, KeyError, AttributeError) as exc:
                    _LOG.warning("Omitting session report from the automatic recommendation: %s", exc)
            if phase not in phases:
                phases.add(phase)
                copies.append((html, weekly, phase, manifest["cutoff_utc"], manifest["feed"], delay, len(manifest["shortlist"]), key))
    except (OSError, ValueError, TypeError, KeyError, AttributeError) as exc:
        _LOG.warning("Omitting unavailable session research during official report export: %s", exc)
        return "", '<section><h2>分时段研究</h2><p>分时段报告暂不可核验。</p></section>', options
    home = render_session_home(recommended, exported_at=exported_at, feed=feed,
                               delay_minutes=delay_minutes, refresh_minutes=refresh_minutes)
    if not copies:
        return home, '<section><h2>分时段研究</h2><p>当前没有已校验的时段报告。</p></section>', options
    directory = stage / "sessions"
    directory.mkdir(exist_ok=True)
    rows = []
    for html, weekly, phase, cutoff, feed, delay, count, key in copies:
        (directory / f"{phase}.html").write_bytes(html)
        weekly_link = ""
        if weekly is not None:
            (directory / f"{phase}_weekly.html").write_bytes(weekly)
            weekly_link = f' · <a href="sessions/{phase}_weekly.html">本周进展</a>'
        review_link = (f' · <a href="review.html?snapshot={key}">时段复核</a> · '
                       f'<a href="review.html?snapshot={key}&amp;mode=discovery">时段发现</a>' if key else "")
        rows.append(f'<li><a href="sessions/{phase}.html">{PHASE_LABELS[phase]}报告</a> · '
                    f'截止 {escape(cutoff)} · {escape(feed.upper())} · {escape(delay)} · {count} 只入榜'
                    f'{weekly_link}{review_link}</li>')
    return home, "<section><h2>分时段研究</h2>" + notices + "<ul>" + "".join(rows) + "</ul></section>", options


def _stage_index(
    stage: Path, output: Path, data: dict, first_readable: str | None, *, session_root: Path | None = None,
    session_feed: str = "sip", session_delay_minutes: int = 20, session_refresh_minutes: int = 5,
) -> None:
    day = data["day"]
    def links(token: str) -> str:
        return (f'<a href="history/{token}/daily.html">日报</a> · '
                f'<a href="history/{token}/weekly.html">周报</a>')

    folders = {p.name: p for p in (output / "history").glob("*") if _DAY.fullmatch(p.name)}
    folders.update((p.name, p) for p in (stage / "history").iterdir())
    rows = [f"<li>{date}　{links(date)}</li>" for date, folder in sorted(folders.items(), reverse=True)
            if date < day and all((folder / name).is_file() for name in ("daily.html", "weekly.html"))]
    def names(items):
        return "、".join(escape(s) for s in items) or "无"

    summary = f'日报 {len(data["daily"])} 只，其中 {data["priorityCount"]} 只优先复核。全池优先复核 {data["poolPriority"]} 只。'
    if data["previousDigest"]:
        summary += (f' 上期 {data["previousDay"]} 日报有 {data["previousPriorityCount"]} 只优先复核。'
                    f' 按代码比较，新进 {names(data["newMembers"])}，退出 {names(data["departed"])}。'
                    f' 同证券全池新增优先复核 {len(data["upgrades"])} 只。')
        if data["identityUnknown"]:
            summary += f' 两期同代码但身份待核验 {names(data["identityUnknown"])}。'
        if data["configChanged"]:
            summary += ' 两期配置指纹有变化。'
    else:
        summary += ' 上个交易日缺少可比归档，变化待核验。'
    topic = {True: "因大盘条件暂停", False: "已完成"}.get(data["topicPaused"], "当期资料不足")
    if data["topicPaused"] is False:
        topic += f'（低估值 {data["topicCounts"]["low_value"]}、动量 {data["topicCounts"]["momentum"]}、行业趋势 {data["topicCounts"]["industry_trend"]}）'
    downside = {"ready": f'有 {data["downsideCount"]} 只候选', "no_candidates": "已筛选，候选为零",
                "unavailable": "数据不可用", "disabled": "已关闭"}.get(data["downside"], "当期未记录")
    body = (f'<section class="latest"><h2>最近发布 · {day}</h2>'
            f'<p>正式 SIP 收盘 · 美股交易日。首次可读时间（UTC） {escape(first_readable or "归档未记录")}。'
            '此离线副本显示导出时的最近发布。</p>'
            f'<p>{summary}</p><p>三项专题筛选{topic}。独立下行研究{downside}。</p>'
            f'<a href="review.html?day={day}">跟踪与个人复核</a>'
            f'<a href="review.html?day={day}&amp;mode=discovery">发现新机会</a>'
            f'<a href="history/{day}/daily.html">阅读日报</a>'
            f'<a href="history/{day}/weekly.html">阅读周报</a></section>')
    sessions = {}
    if session_root is not None:
        home, section, sessions = _stage_session_section(
            stage, session_root, output, exported_at=datetime.now(timezone.utc), feed=session_feed,
            delay_minutes=session_delay_minutes, refresh_minutes=session_refresh_minutes,
        )
        body = home + body + section
    if rows:
        body += '<h2>历史报告</h2><ul class="archive">' + "".join(rows) + "</ul>"
    assets = files(__package__).joinpath("assets")
    dates = sorted((date for date, folder in folders.items() if date <= day
                    and (folder / "review-data.js").is_file()), reverse=True)
    options = "".join(f'<option value="{s}">{s}</option>' for s in dates)
    session_options = ""
    if sessions:
        from .session_review import PHASE_LABELS
        session_options = '<optgroup label="时段研究">' + "".join(
            f'<option value="{key}" data-phase="{item["phase"]}" data-feed="{item["feed"]}" '
            f'data-clock-mode="{item["clockMode"]}" data-cutoff="{escape(item["cutoff"], quote=True)}" '
            f'data-config-digest="{item["configDigest"]}">{PHASE_LABELS[item["phase"]]} · '
            f'{escape(item["cutoff"])} · {item["feed"].upper()} · '
            f'{"实际接收" if item["clockMode"] == "recorded_capture" else "历史回放"}</option>'
            for key, item in sorted(sessions.items(), key=lambda kv: datetime.fromisoformat(kv[1]["cutoff"]), reverse=True)
        ) + '</optgroup>'
    for name in ("review-workflow.js", "review.html"):
        content = assets.joinpath(name).read_text(encoding="utf-8")
        (stage / name).write_text(content.replace("<!--SESSION_OPTIONS-->", options)
                                 .replace("<!--RESEARCH_SESSION_OPTIONS-->", session_options), encoding="utf-8")
    (stage / "index.html").write_text(_page(f"选股报告 · {day}", "<h1>选股报告</h1>" + body), encoding="utf-8")


def _install_export(stage: Path, output: Path) -> None:
    """Install staged files with the homepage last and undo a failed install."""
    paths = sorted(p.relative_to(stage) for p in stage.rglob("*") if p.is_file())
    index = Path("index.html")
    paths.remove(index)
    paths.append(index)
    backups = Path(mkdtemp(dir=output, prefix=".reading-backup-"))
    installed: list[Path] = []
    created_dirs: set[Path] = set()
    keep_backups = False
    try:
        for relative in paths:
            target = output / relative
            if target.exists() or target.is_symlink():
                saved = backups / relative
                saved.parent.mkdir(parents=True, exist_ok=True)
                try:
                    os.link(target, saved, follow_symlinks=False)
                except OSError:
                    shutil.copy2(target, saved, follow_symlinks=False)
        for relative in paths:
            target = output / relative
            parent = target.parent
            while parent != output and not parent.exists():
                created_dirs.add(parent)
                parent = parent.parent
            target.parent.mkdir(parents=True, exist_ok=True)
            os.replace(stage / relative, target)
            installed.append(relative)
    except BaseException:
        try:
            for relative in reversed(installed):
                saved = backups / relative
                if saved.exists() or saved.is_symlink():
                    os.replace(saved, output / relative)
                else:
                    (output / relative).unlink()
        except OSError as exc:
            keep_backups = True
            raise OSError(f"Could not restore the prior reading export; remaining backups in {backups}") from exc
        for folder in sorted(created_dirs, key=lambda path: len(path.parts), reverse=True):
            try:
                folder.rmdir()
            except OSError:
                pass  # A concurrently created file may now use the directory.
        raise
    finally:
        if not keep_backups:
            shutil.rmtree(backups, ignore_errors=True)


def export_reading_reports(snapshot_root: Path, *, include_history: bool = False,
                           penalties: tuple[float, ...] = (), session_root: Path | None = None) -> Path:
    if any(not isfinite(p) or not 0 <= p <= 1 for p in penalties):
        raise ValueError("pre-earnings penalty must be between 0 and 1")
    root = snapshot_root.resolve()
    output_root = root.parent if root.name == "decisions" else root
    output = output_root / "reports"
    session_feed, session_delay_minutes, session_refresh_minutes = "sip", 20, 5
    if session_root is None:
        from ..session_settings import SETTINGS_FILENAME, load_session_settings

        path = output_root / SETTINGS_FILENAME
        if path.is_file():
            try:
                settings = load_session_settings(path)
                session_root = settings.report_root
                session_feed = settings.feed
                session_delay_minutes = settings.delay_minutes
                session_refresh_minutes = settings.refresh_minutes
            except (OSError, ValueError) as exc:
                _LOG.warning("Skipping session recommendation due to invalid settings: %s", exc)
    with (root / ".latest_production.lock").open("a") as lock:
        # Share the writer's lock so a retry cannot install yesterday's index
        # after a newer publication. Select the pointer again under the lock.
        fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
        latest = read_latest_publication(root, "production")
        day = latest["decision_date"]

        def load(token: str) -> ResearchArchive | None:
            archive = root / token / "production"
            path = archive / "run_manifest.json"
            if not path.is_file():
                return None
            if not archive.resolve().is_relative_to(root):
                raise ValueError(f"Archive path outside the snapshot root for {token}")
            raw = path.read_bytes()
            manifest = json.loads(raw)
            if not isinstance(manifest, dict):
                raise ValueError("snapshot manifest must be a JSON object")
            inputs = manifest.get("input_provenance")
            if inputs is None:
                return None
            if not isinstance(inputs, dict):
                raise ValueError("snapshot input_provenance must be an object")
            if inputs.get("market_data_mode") != "sip_eod":
                return None
            if manifest.get("decision_date") != token or manifest.get("strategy_style") != "production":
                raise ValueError(f"Archive identity mismatch in {archive}")
            if token != day:
                validate_publication_reports(archive, manifest, require_sip=True)
            decisions = (archive / "decisions.jsonl").read_bytes()
            ledger = archive / "universe_exclusions.jsonl"
            exclusions = ledger.read_bytes() if ledger.is_file() else b""
            hashes = [sha256(value).hexdigest() for value in (raw, decisions, exclusions)]
            identity = sha256(":".join(hashes).encode("ascii")).hexdigest()
            return ResearchArchive(manifest, stock_decisions_from_jsonl(decisions.decode("utf-8")),
                                   identity, hashes[0], hashes[1], tuple(
                                       json.loads(line) for line in exclusions.splitlines() if line.strip()))

        @lru_cache(maxsize=3)
        def load_history(token: str) -> ResearchArchive | None:
            try:
                return load(token)
            except (OSError, ValueError, TypeError, KeyError, AttributeError) as exc:
                _LOG.warning("Omitting unavailable production archive for %s: %s", token, exc)
                return None

        current = load(day)
        if current is None or current.manifest_digest != latest["manifest_sha256"]:
            raise ValueError("latest snapshot identity changed during report export")
        output.mkdir(parents=True, exist_ok=True)
        with TemporaryDirectory(dir=output, prefix=".render-") as temp:
            stage = Path(temp)

            summaries = {}

            def export(token: str, archive: ResearchArchive) -> dict:
                previous = load_history(prior_session(token))

                def lookup(session_date):
                    if session_date not in summaries:
                        item = archive if session_date == token else load_history(session_date)
                        summaries[session_date] = trend_review.summarize(
                            item, root / session_date / "production") if item else None
                    return summaries[session_date]

                dates, sessions = trend_review.period(token, lookup)
                return _export_day(root / token / "production", archive, previous,
                                   stage / "history", penalties, dates, sessions)

            if include_history:
                for folder in sorted(root.iterdir()):
                    if _DAY.fullmatch(folder.name) and folder.name < day and (archive := load_history(folder.name)):
                        export(folder.name, archive)
            data = export(day, current)
            _stage_index(stage, output, data, latest.get("first_readable_at_utc"), session_root=session_root,
                         session_feed=session_feed, session_delay_minutes=session_delay_minutes,
                         session_refresh_minutes=session_refresh_minutes)
            _install_export(stage, output)
        return output / "index.html"
