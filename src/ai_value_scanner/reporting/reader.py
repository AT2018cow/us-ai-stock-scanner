"""Publish a portable, offline reading copy of validated production SIP reports."""
from __future__ import annotations

import fcntl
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
from tempfile import TemporaryDirectory
from urllib.parse import quote

from bs4 import BeautifulSoup
from markdown_it import MarkdownIt

from ..decision.model import ActionState, stock_decisions_from_jsonl
from ..decision.research_workflow import ResearchArchive, build_research_day, prior_session
from .publication import read_latest_publication, validate_publication_reports
from .review_brief import judgment


_TAGS = set("p h1 h2 h3 h4 h5 h6 ul ol li table thead tbody tr th td b strong em code pre "
            "blockquote br hr a details summary".split())
_MARKDOWN = MarkdownIt("commonmark", {"html": True}).enable("table")
_DAY = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")
_LOG = logging.getLogger(__name__)
_STYLE = """
*{box-sizing:border-box}body{margin:0 auto;padding:1.25rem;max-width:72rem;color:#21313d;
background:#fafbf9;font:1rem/1.65 "Source Sans 3","Noto Sans CJK SC",system-ui,sans-serif}nav{display:flex;gap:1.3rem;
flex-wrap:wrap;border-bottom:1px solid #bdc9c7;padding:.5rem 0}a{color:#075955}
h1,h2,h3{line-height:1.3}h2{margin-top:2rem}details{background:white;padding:.65rem 1rem;
border:1px solid #d5ddda;margin:.55rem 0}summary{cursor:pointer}
table{display:block;overflow:auto;border-collapse:collapse}th,td{padding:.3rem .65rem;
border:1px solid #c8d3d0;text-align:left}code{overflow-wrap:anywhere}li{margin:.24rem 0}
.latest{padding:1.2rem 1.5rem;background:#edf4ee;border-left:4px solid #24685b}
.latest h2{margin:0}.latest a{display:inline-block;padding:.45rem 1rem;margin:.1rem .4rem .1rem 0;
background:#215a50;color:white;border-radius:.3rem}.archive{padding-left:1.25rem}
"""


def _page(title: str, nav: str, body: str) -> str:
    return f"""<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>{escape(title)}</title><style>{_STYLE}</style></head><body>{nav}<main>{body}</main></body></html>
"""


def _body(markdown: str, links: dict[str, str], used_links: set[str]) -> str:
    # The reports mix Markdown with HTML disclosure lists. Preserve these and
    # their jump anchors without carrying active content into local HTML files.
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
        if tag.name != "a":
            continue
        if anchor := attrs.get("id"):
            tag["id"] = anchor
        href = attrs.get("href", "")
        path, sep, fragment = href.partition("#")
        if path.startswith("./"):
            path = path[2:]
        if path in links:
            tag["href"] = links[path] + sep + fragment
            used_links.add(path)
        elif not path and sep and fragment in anchors:
            tag["href"] = href
        elif href.startswith(("https://", "http://")):
            tag["href"] = href
        elif not tag.attrs:
            # Some archive revisions list section jumps even on days when the
            # section has no members. Keep the label as plain text.
            tag.unwrap()
    return str(document)


def _export_day(snapshot: Path, current: ResearchArchive, previous: ResearchArchive | None,
                history: Path, penalties: tuple[float, ...]) -> dict:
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
    links = {f"detailed/{s}.md": f"detailed/{s}.html" for s in symbols if Path(s).name == s}
    offline_link = (manifest.get("input_provenance") or {}).get("offline_review_link")
    if offline_link:
        for suffix in ("", "&mode=discovery"):
            links[offline_link + suffix] = f"../../review.html?day={day}{suffix}"
    used_links: set[str] = set()
    destination = history / day
    with TemporaryDirectory(dir=history, prefix=".render-") as temp:
        stage = Path(temp) / day
        (stage / "detailed").mkdir(parents=True)
        if manifest.get("short_research") and (snapshot / "short_candidates.csv").is_file():
            links["short_candidates.csv"] = "short_candidates.csv"

        def save(path: Path, title: str, source: str, mapping: dict[str, str], prefix: str,
                 symbol: str | None = None) -> None:
            workspace = f"{prefix}../../review.html?day={day}"
            query = f"&amp;symbol={quote(symbol, safe='')}" if symbol else ""
            nav = (f'<nav><a href="{prefix}../../index.html">报告首页</a>'
                   f'<a href="{prefix}daily.html">日报</a><a href="{prefix}weekly.html">周报</a>'
                   f'<a href="{workspace}{query}">{"复核这家公司" if symbol else "跟踪与个人复核"}</a>'
                   f'<a href="{workspace}&amp;mode=discovery">发现新机会</a>'
                   f'<span>正式 SIP · {day}</span></nav>')
            path.write_text(_page(f"{day} · {title}", nav, _body(source, mapping, used_links)), encoding="utf-8")

        save(stage / "daily.html", "日报", daily, links, "")
        save(stage / "weekly.html", "周报", weekly, links, "")
        if "short_candidates.csv" in used_links:
            (stage / "short_candidates.csv").write_bytes((snapshot / "short_candidates.csv").read_bytes())
        for rel in sorted(used_links):
            if not rel.startswith("detailed/"):
                continue
            source = (snapshot / rel).read_text(encoding="utf-8")
            save(stage / links[rel], Path(rel).stem, source,
                 {"../action_list.md": "../daily.html", "../weekly_review.md": "../weekly.html"}, "../", Path(rel).stem)

        research["detailSymbols"] = sorted(Path(p).stem for p in used_links if p.startswith("detailed/"))
        payload = json.dumps(research, ensure_ascii=True, allow_nan=False, separators=(",", ":")).replace("<", "\\u003c")
        (stage / "review-data.js").write_text(f"window.receiveResearchDay({payload});\n", encoding="utf-8")

        if not destination.exists():
            stage.rename(destination)
        else:
            # A retry (or an updated presentation) replaces only complete files
            # for the same immutable session, after all rendering has succeeded.
            (destination / "detailed").mkdir(exist_ok=True)
            for file in stage.rglob("*"):
                if file.is_file():
                    os.replace(file, destination / file.relative_to(stage))
    return research


def _index(output: Path, data: dict, first_readable: str | None) -> Path:
    day = data["day"]
    def links(token: str) -> str:
        return (f'<a href="history/{token}/daily.html">日报</a> · '
                f'<a href="history/{token}/weekly.html">周报</a>')

    rows = []
    for folder in sorted((output / "history").iterdir(), reverse=True):
        if (_DAY.fullmatch(folder.name) and folder.name < day
                and all((folder / name).is_file() for name in ("daily.html", "weekly.html"))):
            rows.append(f"<li>{folder.name}　{links(folder.name)}</li>")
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
    body = (f'<h1>选股报告</h1><section class="latest"><h2>最近发布 · {day}</h2>'
            f'<p>正式 SIP 收盘 · 美股交易日。首次可读时间（UTC） {escape(first_readable or "归档未记录")}。'
            '此离线副本显示导出时的最近发布。</p>'
            f'<p>{summary}</p><p>三项专题筛选{topic}。独立下行研究{downside}。</p>'
            f'<a href="review.html?day={day}">跟踪与个人复核</a>'
            f'<a href="review.html?day={day}&amp;mode=discovery">发现新机会</a>'
            f'<a href="history/{day}/daily.html">阅读日报</a>'
            f'<a href="history/{day}/weekly.html">阅读周报</a></section>')
    if rows:
        body += '<h2>历史报告</h2><ul class="archive">' + "".join(rows) + "</ul>"
    path = output / "index.html"
    with TemporaryDirectory(dir=output, prefix=".index-") as tmpdir:
        assets = files(__package__).joinpath("assets")
        dates = sorted((p.name for p in (output / "history").iterdir() if _DAY.fullmatch(p.name)
                        and p.name <= day and (p / "review-data.js").is_file()), reverse=True)
        options = "".join(f'<option value="{s}">{s}</option>' for s in dates)
        for name in ("review-workflow.js", "review.html"):
            content = assets.joinpath(name).read_text(encoding="utf-8")
            temp_asset = Path(tmpdir) / name
            temp_asset.write_text(content.replace("<!--SESSION_OPTIONS-->", options), encoding="utf-8")
            os.replace(temp_asset, output / name)
        temp = Path(tmpdir) / "index.html"
        temp.write_text(_page(f"选股报告 · {day}", "", body), encoding="utf-8")
        os.replace(temp, path)
    return path


def export_reading_reports(snapshot_root: Path, *, include_history: bool = False,
                           penalties: tuple[float, ...] = ()) -> Path:
    if any(not isfinite(p) or not 0 <= p <= 1 for p in penalties):
        raise ValueError("pre-earnings penalty must be between 0 and 1")
    root = snapshot_root.resolve()
    output = (root.parent if root.name == "decisions" else root) / "reports"
    history = output / "history"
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

        def export(token: str, archive: ResearchArchive) -> dict:
            previous = load_history(prior_session(token))
            return _export_day(root / token / "production", archive, previous, history, penalties)

        history.mkdir(parents=True, exist_ok=True)
        if include_history:
            for folder in sorted(root.iterdir()):
                if not _DAY.fullmatch(folder.name) or folder.name >= day:
                    continue
                if archive := load_history(folder.name):
                    export(folder.name, archive)
        current = load(day)
        if current is None or current.manifest_digest != latest["manifest_sha256"]:
            raise ValueError("latest snapshot identity changed during report export")
        return _index(output, export(day, current), latest.get("first_readable_at_utc"))
