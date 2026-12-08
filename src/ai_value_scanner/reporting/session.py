"""Isolated, immutable session shortlist and portable report publication."""

from collections import Counter
import hashlib
import fcntl
import json
import os
import re
from datetime import datetime, timezone
from html import escape
from pathlib import Path
from tempfile import NamedTemporaryFile, TemporaryDirectory

from ..decision.discovery import TICKER_PATTERN
from ..market_calendar import NYSE_TZ
from ..decision.model import stock_decisions_to_jsonl
from ..research.short_research_v1 import short_candidates_csv, short_research_json, unavailable_short_research_result
from ..research.session_downside import freeze_session_downside_cohort
from ..session_phase_handoff import HANDOFF_VERSION, bind_prior_events, earlier_phases, handoff_sha256, prior_phase_start
from ..session_replay import _time
from ..session_selection import SESSION_SELECTION_VERSION, SessionSelection, discovery_funnel
from ..research.session_baseline import DATASET_CLOCK
from .decision import render_action_list_v2, render_detailed_report_v2
from .reader import render_portable_report
from .revisions import MEDIUM_FINANCIAL_RENDERER_REVISION, REPORT_RENDERER_REVISION
from .short_research import render_short_snapshot_section, render_unavailable_short_snapshot_section
from .snapshot import resolve_git_commit_sha

PUBLICATION_RECEIPT = "session_publication_readback_v1"


def _json(value: dict) -> str:
    return json.dumps(value, indent=2, ensure_ascii=False, sort_keys=True, allow_nan=False) + "\n"


def _source_digest() -> str:
    package = Path(__file__).resolve().parents[1]
    digest = hashlib.sha256()
    for source in sorted(package.rglob("*.py")):
        digest.update(str(source.relative_to(package)).encode() + b"\0")
        digest.update(hashlib.sha256(source.read_bytes()).digest())
    return digest.hexdigest()


def _session_pointer_name(payload: dict) -> str:
    clock_key = "capture" if payload["clock_mode"] == "recorded_capture" else payload["clock_delay_seconds"]
    if payload.get("offline_replay"):
        return f"latest_{payload['feed']}_{payload['phase']}_replay_{payload['discovery_version']}.json"
    return f"latest_{payload['feed']}_{payload['phase']}_{clock_key}.json"


def _sync_directory(path: Path) -> None:
    directory = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(directory)
    finally:
        os.close(directory)


def _advance_research_pointer(root: Path, destination: Path, identity: dict) -> None:
    path = root / _session_pointer_name(identity)
    with (root / f".{path.stem}.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        target = str(destination.relative_to(root))
        superseded = []
        if path.is_file():
            prior_target, prior = read_session_pointer(root, path)
            if prior["clock_mode"] == "recorded_capture":
                _write_readback(root, path, kind="recovered_current_pointer")
            prior_clock, clock = _time(prior["cutoff_utc"]), _time(identity["cutoff_utc"])
            if prior_clock > clock:
                return
            if prior_clock == clock:
                superseded = prior.get("superseded_snapshots", [])
                if (prior_target == destination or not identity.get("revision_reason")
                        or target in superseded):
                    return
                superseded = [*superseded, str(prior_target.relative_to(root))]
        pointer = {
            **identity,
            "snapshot": target,
            "manifest_sha256": hashlib.sha256((destination / "run_manifest.json").read_bytes()).hexdigest(),
            "first_readable_at_utc": datetime.now(timezone.utc).isoformat(),
            "superseded_snapshots": superseded,
        }
        with NamedTemporaryFile(dir=root, mode="w", encoding="utf-8", delete=False) as tmp:
            temp = Path(tmp.name)
            try:
                tmp.write(_json(pointer))
                if identity["clock_mode"] == "recorded_capture":
                    tmp.flush()
                    os.fsync(tmp.fileno())
                tmp.close()
                os.replace(temp, path)
            finally:
                temp.unlink(missing_ok=True)
        if identity["clock_mode"] == "recorded_capture":
            _write_readback(root, path, kind="publisher_readback")


def read_session_report(snapshot: Path, *, report: str = "daily.html") -> bytes:
    manifest = json.loads((snapshot / "run_manifest.json").read_text(encoding="utf-8"))
    if not isinstance(manifest, dict) or manifest.get("contract") != SESSION_SELECTION_VERSION:
        raise ValueError("unknown session report contract")
    if report not in {"daily.html", "weekly.html"}:
        raise ValueError("unknown session report")
    html = (snapshot / report).read_bytes()
    if hashlib.sha256(html).hexdigest() != manifest.get("files_sha256", {}).get(report):
        raise ValueError("session report checksum mismatch")
    return html


def _read_pointer_payload(root: Path, payload: dict) -> tuple[Path, dict]:
    if not isinstance(payload, dict) or not isinstance(payload.get("snapshot"), str):
        raise ValueError("malformed session research pointer")
    target = root / payload["snapshot"]
    if not target.resolve().is_relative_to(root.resolve()) or target.is_symlink():
        raise ValueError("session research pointer points outside its root")
    raw = (target / "run_manifest.json").read_bytes()
    manifest = json.loads(raw)
    if (not isinstance(manifest, dict) or hashlib.sha256(raw).hexdigest() != payload.get("manifest_sha256")
            or manifest.get("contract") != SESSION_SELECTION_VERSION
            or any(k != "files_sha256" and payload.get(k) != v for k, v in manifest.items())):
        raise ValueError("session research pointer identity mismatch")
    read_session_report(target)
    published = payload.get("first_readable_at_utc")
    if (published is not None and manifest["clock_mode"] == "recorded_capture"
            and _time(published) < _time(manifest["cutoff_utc"])):
        raise ValueError("publication clock precedes the report cutoff")
    lineage = payload.get("superseded_snapshots", [])
    if not isinstance(lineage, list) or any(not isinstance(name, str) for name in lineage):
        raise ValueError("malformed session research revision lineage")
    return target, {**manifest, "first_readable_at_utc": published, "superseded_snapshots": lineage}


def read_session_pointer(root: Path, pointer: Path) -> tuple[Path, dict]:
    payload = json.loads(pointer.read_bytes())
    result = _read_pointer_payload(root, payload)
    if pointer.name != _session_pointer_name(payload):
        raise ValueError("session pointer file does not match its feed, phase and clock")
    return result


def _readback_path(root: Path, manifest_sha256: str) -> Path:
    if not re.fullmatch(r"[a-f0-9]{64}", manifest_sha256):
        raise ValueError("invalid published manifest digest")
    return root / "publication_history" / f"{manifest_sha256}.json"


def _read_publication_receipt(root: Path, path: Path) -> tuple[Path, dict]:
    raw = path.read_bytes()
    receipt = json.loads(raw)
    if (not isinstance(receipt, dict) or receipt.get("contract") != PUBLICATION_RECEIPT
            or receipt.get("readback_kind") not in {"publisher_readback", "recovered_current_pointer"}
            or not isinstance(receipt.get("pointer"), dict)):
        raise ValueError("invalid session publication receipt")
    pointer = receipt["pointer"]
    target, manifest = _read_pointer_payload(root, pointer)
    if (path != _readback_path(root, pointer["manifest_sha256"])
            or manifest["clock_mode"] != "recorded_capture"
            or not manifest["first_readable_at_utc"]
            or _time(receipt.get("verified_readable_at_utc")) < _time(manifest["first_readable_at_utc"])):
        raise ValueError("publication receipt clock or identity mismatch")
    return target, {**receipt, "receipt_sha256": hashlib.sha256(raw).hexdigest()}


def _write_readback(root: Path, pointer_path: Path, *, kind: str) -> dict | None:
    """The caller holds the pointer lock. Never record a proposed pointer."""
    _, published = read_session_pointer(root, pointer_path)
    if (published["clock_mode"] != "recorded_capture" or not published["first_readable_at_utc"]
            or published.get("offline_replay")):
        return None
    pointer = json.loads(pointer_path.read_bytes())
    path = _readback_path(root, pointer["manifest_sha256"])
    if path.is_file():
        _, existing = _read_publication_receipt(root, path)
        if existing["pointer"] != pointer:
            raise ValueError("existing publication receipt is bound to another pointer")
        return existing
    item = {"contract": PUBLICATION_RECEIPT, "pointer": pointer, "readback_kind": kind,
            "verified_readable_at_utc": datetime.now(timezone.utc).isoformat()}
    if _time(item["verified_readable_at_utc"]) < _time(published["first_readable_at_utc"]):
        raise ValueError("clock moved backwards before publication readback")
    path.parent.mkdir(exist_ok=True)
    with NamedTemporaryFile(dir=path.parent, mode="w", encoding="utf-8") as file:
        file.write(_json(item))
        file.flush()
        os.fsync(file.fileno())
        os.link(file.name, path)
    _sync_directory(path.parent)
    _sync_directory(root)
    return _read_publication_receipt(root, path)[1]


def ensure_session_publication_receipt(root: Path, pointer: Path, expected_snapshot: Path) -> dict:
    """Recover a receipt for an already published target without dating it back."""
    if pointer.parent.resolve() != root.resolve() or not re.fullmatch(r"latest_(sip|boats)_[a-z_]+_capture", pointer.stem):
        raise ValueError("not a recorded session pointer")
    with (root / f".{pointer.stem}.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        current, _ = read_session_pointer(root, pointer)
        if current.resolve() != expected_snapshot.resolve():
            raise ValueError("current session publication changed before receipt recovery")
        receipt = _write_readback(root, pointer, kind="recovered_current_pointer")
        if receipt is None:
            raise ValueError("publication lacks a verified readable clock")
        return receipt


def read_session_publication_receipt(root: Path, snapshot: Path) -> dict:
    """Verify the actual readable timestamp for a current or superseded capture."""
    if not snapshot.resolve().is_relative_to(root.resolve()):
        raise ValueError("session snapshot lies outside the publication root")
    raw = (snapshot / "run_manifest.json").read_bytes()
    if json.loads(raw).get("offline_replay"):
        raise ValueError("an offline replay has no actual publication receipt")
    path = _readback_path(root, hashlib.sha256(raw).hexdigest())
    target, receipt = _read_publication_receipt(root, path)
    if target.resolve() != snapshot.resolve():
        raise ValueError("publication receipt belongs to a different snapshot")
    return receipt


def session_publications(root: Path, *, feed: str | None = None, capture_only: bool = False,
                         include_offline_replays: bool = False, ignore_invalid: bool = False,
                         on_invalid=None) -> tuple[tuple[Path, dict], ...]:
    """Read current publication pointers, with offline research available by explicit opt-in."""
    published = []
    for pointer in sorted(root.glob("latest_*.json")):
        if (feed and not pointer.name.startswith(f"latest_{feed}_")
                or capture_only and not pointer.name.endswith("_capture.json")
                or not include_offline_replays and "_replay_" in pointer.name):
            continue
        try:
            target, manifest = read_session_pointer(root, pointer)
            if manifest.get("offline_replay") and (capture_only or not include_offline_replays):
                continue
            published.append((_time(manifest["cutoff_utc"]), target, manifest))
        except (OSError, ValueError, TypeError, KeyError, AttributeError) as exc:
            if not ignore_invalid:
                raise
            if on_invalid is not None:
                on_invalid(pointer, exc)
    return tuple((path, manifest) for _, path, manifest in sorted(published, reverse=True, key=lambda item: item[0]))


def latest_session_research(root: Path, *, on_invalid=None) -> tuple[Path, dict]:
    """Read the most recent published research cutoff with a verified target."""
    published = session_publications(root, ignore_invalid=True, on_invalid=on_invalid)
    if not published:
        raise FileNotFoundError(f"no published session research in {root}")
    return published[0]


def collect_phase_handoff(root: Path, history: dict, *, available: datetime, security_ids: dict[str, str]) -> dict | None:
    """Freeze the latest eligible earlier publications as they were actually readable."""
    previous = earlier_phases(history["phase_at_start"])
    if not previous:
        return None
    trade_date, feed = history["trade_date_at_start"], history["feed"]
    current_cutoff = _time(history["end"])
    candidates = {phase: [] for phase in previous}
    journal = root / "publication_history"
    bad = int(journal.is_symlink())
    for path in (sorted(journal.glob("*.json")) if not bad else ()):
        try:
            if path.is_symlink():
                raise ValueError("unexpected symlink in phase publication history")
            record = json.loads(path.read_bytes())
            pointer = record["pointer"]
            if (pointer.get("feed") != feed or pointer.get("trade_date") != trade_date
                    or pointer.get("phase") not in previous or pointer.get("clock_mode") != "recorded_capture"):
                continue
            cutoff, verified = _time(pointer["cutoff_utc"]), _time(record["verified_readable_at_utc"])
            if cutoff < current_cutoff and cutoff <= verified <= available:
                candidates[pointer["phase"]].append((cutoff, verified, path))
        except (OSError, ValueError, TypeError, KeyError, AttributeError):
            bad += 1
    reports = []
    for phase in previous:
        for cutoff, verified, path in sorted(candidates[phase], reverse=True):
            try:
                target, proof = _read_publication_receipt(root, path)
                pointer = proof["pointer"]
                if (pointer["phase"], pointer["trade_date"], pointer["feed"], _time(pointer["cutoff_utc"]),
                        _time(proof["verified_readable_at_utc"])) != (phase, trade_date, feed, cutoff, verified):
                    raise ValueError("prior phase readback changed during verification")
                event_path = target / "trigger_history.json"
                if event_path.is_symlink():
                    raise ValueError("unexpected symlink in phase trigger history")
                event_raw = event_path.read_bytes()
                event_sha = hashlib.sha256(event_raw).hexdigest()
                manifest_raw = (target / "run_manifest.json").read_bytes()
                manifest = json.loads(manifest_raw)
                if (hashlib.sha256(manifest_raw).hexdigest() != pointer["manifest_sha256"]
                        or manifest["files_sha256"].get("trigger_history.json") != event_sha):
                    raise ValueError("prior phase trigger history differs from its manifest")
                start = prior_phase_start(feed, phase, trade_date, cutoff)
                status, events, excluded = bind_prior_events(json.loads(event_raw), security_ids, start=start,
                                                              cutoff=cutoff, verified=verified)
                reports.append({"phase": phase, "cutoff_utc": cutoff.isoformat(),
                                "verified_readable_at_utc": verified.isoformat(), "history_status": status,
                                "manifest_sha256": pointer["manifest_sha256"],
                                "publication_receipt_sha256": proof["receipt_sha256"],
                                "trigger_history_sha256": event_sha, "excluded_symbols": excluded,
                                "transitions": events})
                break
            except (OSError, ValueError, TypeError, KeyError, AttributeError):
                bad += 1
    return {"contract": HANDOFF_VERSION, "feed": feed, "trade_date": trade_date,
            "phase": history["phase_at_start"], "available_at_utc": available.isoformat(),
            "invalid_receipts": bad, "reports": reports}


def _phase_handoff_section(handoff: dict | None) -> str:
    if handoff is None:
        return ""
    parts = ["## 本交易日上时段异动记录", "这些是同源、同一证券的已发布历史，不算本时段新信号，不参与当前排名。"]
    if not handoff["reports"]:
        parts.append("在本轮行情收齐前没有同日同源、可核验的上时段报告。不能据此判断上时段没有异动。")
    labels = {"overnight": "夜盘", "pre_market": "盘前", "regular": "常规盘"}
    states = {"confirmed": "已确认", "research_lead": "研究线索", "no_signal": "已不满足", "unavailable": "证据不足"}
    for report in handoff["reports"]:
        name = labels[report["phase"]]
        parts.append(f"### {name} · 行情截止 {_signal_clock(report['cutoff_utc'])} · "
                     f"核验可读 {_signal_clock(report['verified_readable_at_utc'])}")
        if report["history_status"] != "ready":
            parts.append("原报告没有可核验的连续触发历史。")
            continue
        by_symbol = {}
        for item in report["transitions"]:
            by_symbol.setdefault(item["symbol"], []).append(item)
        if not by_symbol:
            parts.append("原报告中没有可与本轮证券身份绑定的触发记录。")
        else:
            lines = []
            for symbol, events in sorted(by_symbol.items())[:20]:
                first, last = events[0], events[-1]
                lines.append(f"- {symbol} · {name}首次 {_signal_clock(first['cutoff_utc'])} · "
                             f"{name}最后状态 {states[last['state']]} · {_signal_clock(last['cutoff_utc'])}")
            parts.append("\n".join(lines))
            if len(by_symbol) > 20:
                parts.append(f"另有 {len(by_symbol) - 20} 只。完整转变保存在本次快照证据。")
        if report["excluded_symbols"]:
            parts.append(f"{report['excluded_symbols']} 只不属于本轮同一证券或本轮采集范围，未承接。")
    if handoff["invalid_receipts"]:
        parts.append("部分归档无法校验，未显示其记录。")
    return "\n\n".join(parts) + "\n\n"


def _archived_topics(topics: dict) -> str:
    title = "\n## 最近正式收盘专题\n\n"
    pool = topics["source_lists"].get("research_pool")
    names = [symbol for symbol in pool if isinstance(symbol, str) and TICKER_PATTERN.fullmatch(symbol)] if isinstance(pool, list) else []
    pool_note = (f"- 研究池 · {len(names)} 只" + (f" · {', '.join(names)}" if names else "") + "\n" if isinstance(pool, list) else "")
    if topics["status"] == "unavailable":
        return title + "前次正式收盘的专题状态不可核验。\n\n" + pool_note
    intro = f"沿用 {escape(topics['session'] or '日期未知')} 正式收盘归档，不随时段报价重排。"
    if topics["status"] == "paused":
        return f"{title}{intro} 正式专题当时暂停，研究池独立。\n\n{pool_note}"
    lines = []
    for key, label in (("low_value", "低估值"), ("momentum", "动量"), ("industry_trend", "行业趋势"),
                       ("research_pool", "研究池")):
        names = topics["source_lists"].get(key)
        if not isinstance(names, list):
            continue
        visible = [symbol for symbol in names if isinstance(symbol, str) and TICKER_PATTERN.fullmatch(symbol)]
        lines.append(f"- {label} · {len(visible)} 只" + (f" · {', '.join(visible)}" if visible else ""))
    return f"{title}{intro}\n\n" + "\n".join(lines) + "\n"


def _session_topics_section(topics: dict | None) -> str:
    if topics is None:
        return ""
    scope = topics["scope"]
    parts = ["## 本时段专题与研究池", "独立研究，不进入多头 Top-15 排名。只有当前时段的完整可比范围才出新榜。",
             f"主题底单 {scope['theme_names']} 只，核验采集 {scope['matched_capture']} 只。"]
    if "quoted_theme_names" in scope:
        parts.append(f"本轮有同步报价 {scope['quoted_theme_names']} 只，通过价格与流动性预筛 {scope['eligible_theme_names']} 只。")
    labels = {"low_value": "低估值", "momentum": "动量", "industry_trend": "行业趋势", "research_pool": "研究池"}
    meanings = {"paused": "沿用正式暂停", "unavailable": "输入不足，未重算",
                "no_candidates": "已评估，无入选", "recomputed": "已按时段证据重算"}
    lines = []
    for topic, label in labels.items():
        result = topics["lists"][topic]
        names = ", ".join(result["symbols"])
        lines.append(f"- {label} · {meanings[result['status']]}" + (f" · {names}" if names else ""))
    return "\n\n" + "\n\n".join([*parts, "\n".join(lines)]) + "\n"


def _signal_clock(value: str) -> str:
    return _time(value).astimezone(NYSE_TZ).strftime("%m-%d %H:%M ET")


def _lead_text(row: dict, admission: str, lifecycle: dict | None, cutoff: str) -> str:
    def percentage(value: float | None) -> str:
        return f"{value:+.2%}" if value is not None else "未知"

    volume = f"{row['volume_multiple']:.2f}×" if row["volume_multiple"] is not None else "历史不足"
    side = "上行" if row["direction"] == "up" else "下行"
    gap = row.get("opening_gap")
    reasons = ""
    if gap and row["discovery_branches"]["opening_gap"]["state"] in ("confirmed", "research_lead"):
        reasons = (f" · 开场跳空相对 QQQ {percentage(gap['opening_excess'])}"
                   f" · 前段锚点 {_signal_clock(gap['stock_anchor_at_utc'])}"
                   f" · 间隔 {gap['anchor_gap_seconds'] / 60:.1f} 分钟")
        if row["discovery_branches"]["within_phase"]["state"] in ("confirmed", "research_lead"):
            reasons += " · 时段内异动"
    age = ""
    if lifecycle:
        first, last = lifecycle["first"], lifecycle["last"]
        labels = {"first_seen": "新出现", "returned": "重新满足", "reversed": "方向反转",
                  "confirmed": "转为确认", "weakened": "转为研究线索"}
        label = labels.get(last["change"], "仍有效") if last["cutoff_utc"] == cutoff else "仍有效"
        age = f" · {label} · 首见截止 {_signal_clock(first['cutoff_utc'])}"
    return (f"- {row['symbol']} · {side} · 本时段 {percentage(row['phase_return'])}"
            f" · 相对最近完成收盘 {percentage(row['close_return'])} · 相对 QQQ {percentage(row['excess'])}"
            f" · 窗口成交额 USD {row['dollars']:,.0f} · 价差 {row['spread']:.2%} · 量能 {volume}"
            f" · {row['state']} · {admission}{age}{reasons}")


def write_session_report(root: Path, selection: SessionSelection, *, config_sha256: str,
                         revision_reason: str | None = None, offline_replay: bool = False) -> Path:
    """Write the identified historical replay to a separate session directory."""
    market = selection.market
    day, phase = market["trade_date"], market["phase"]
    if "decisions" in root.resolve().parts:
        raise ValueError("session replay must use an isolated output root")
    if not re.fullmatch(r"[a-f0-9]{64}", config_sha256):
        raise ValueError("missing session config identity")
    baseline_evidence = selection.baseline_evidence or {}
    frozen_reference = baseline_evidence.get("clock") == DATASET_CLOCK
    if frozen_reference and config_sha256 != baseline_evidence["effective_config_sha256"]:
        raise ValueError("session report config differs from the frozen dataset reference")
    if revision_reason is not None and not revision_reason.strip():
        raise ValueError("a report revision reason cannot be blank")
    renderer_revision = (MEDIUM_FINANCIAL_RENDERER_REVISION if any(
        decision.medium_review is not None or decision.financial_review is not None for decision in selection.decisions
    ) else REPORT_RENDERER_REVISION)
    identity = {
        "contract": SESSION_SELECTION_VERSION,
        "market_sha256": market["input_sha256"],
        "cross_section_sha256": selection.input_sha256,
        "config_sha256": config_sha256,
        "trade_date": day, "phase": phase,
        "cutoff_utc": market["cutoff_utc"], "clock_mode": market["mode"],
        "clock_delay_seconds": market["modeled_delay_seconds"],
        "observed_delay_seconds": market.get("observed_delay_seconds"),
        "calendar_version": market["calendar_version"], "discovery_version": market["policy_version"],
        "report_renderer_revision": renderer_revision,
        "code_sha": resolve_git_commit_sha(), "source_sha256": _source_digest(),
        "feed": market["feed"], "baseline_trade_date": selection.baseline_session,
        "attention_cap": selection.attention_cap,
        "universe_mode": selection.universe_mode, "modeled_scope": market["mode"],
        "sampling_mode": market["sampling_mode"],
        "official_comparison_members": list(selection.baseline_symbols),
        "repriced_comparison_members": [decision.symbol for decision in selection.repriced_baseline],
        "shortlist": [decision.symbol for decision in selection.shortlist],
        **({"offline_replay": True} if offline_replay else {}),
        **({"trigger_observations": True} if "observations" in (selection.trigger_history or {}) else {}),
        **({key: market[key] for key in ("prior_market_sha256", "discovery_thresholds") if key in market}),
        **({"baseline_evidence": selection.baseline_evidence} if selection.baseline_evidence is not None else {}),
        **({"enrichment_receipt": selection.enrichment_receipt} if selection.enrichment_receipt is not None else {}),
        **({"volume_input": selection.volume_input} if selection.volume_input is not None else {}),
        **({"phase_handoff_sha256": handoff_sha256(selection.phase_handoff)} if selection.phase_handoff is not None else {}),
        **({"downside_scope": selection.downside_scope} if selection.downside_scope is not None else {}),
        **({"scope_plan_sha256": market["scope_plan_sha256"]} if "scope_plan_sha256" in market else {}),
        **({"revision_reason": revision_reason.strip()} if revision_reason is not None else {}),
    }
    digest = hashlib.sha256(_json(identity).encode()).hexdigest()
    parent = root / day / phase
    parent.mkdir(parents=True, exist_ok=True)
    destination = parent / digest
    title = f"时段 Top-{selection.attention_cap} · 已评估候选"
    captured = market["mode"] == "recorded_capture"
    context = f"{'延迟行情记录' if captured else '历史研究'} · {day} · {phase} · {market['feed']}"
    detail = {f"detailed/{decision.symbol}.md": render_detailed_report_v2(decision, renderer_revision=renderer_revision)
              for decision in selection.decisions}
    for symbol, card in selection.risk_cards.items():
        percent = card["quote_vs_completed_close"]
        relative = f"{percent:+.2%}" if percent is not None else "未知"
        opening = card["regular_open_price"]
        opening = f"{opening:.2f}" if opening is not None else "暂无已核实成交"
        parts = [
            "\n## 时段价格与波段复核\n",
            f"时段中间价 {card['quote_price']:.2f} · {card['feed'].upper()} · {card['quote_at_utc']}",
            f"相对 {card['close_session']} 已完成收盘 {relative} · 当日常规开盘 {opening}",
        ]
        if evidence := card["regular_open_evidence"]:
            parts.append(f"挂牌交易所开盘成交 · SIP {evidence['venue']}/{evidence['tape']} · {evidence['event_at_utc']}")
        if evidence := card.get("closing_auction_evidence"):
            parts.append(f"挂牌交易所收盘竞价成交 {evidence['price']:.2f} · SIP {evidence['venue']}/{evidence['tape']} · "
                         f"{evidence['event_at_utc']}。此成交单列，不替代正式日线收盘价。")
        for pattern, values in card["patterns"].items():
            if not values:
                continue
            ratio = values.get("reward_risk")
            parts.append(f"- {pattern} · 风险距离 {values['risk']:.2f} · 收益风险比 "
                         f"{f'{ratio:.2f}' if ratio is not None else '未知'} · {values['status']}")
        detail[f"detailed/{symbol}.md"] += "\n\n" + "\n\n".join(parts) + "\n"
    for row in market["rows"] if "peer_movements" in market else ():
        symbol = row["symbol"]
        key = f"detailed/{symbol}.md"
        if key not in detail:
            continue
        intervals = row.get("interval_returns", {})
        peers = market["peer_movements"].get(symbol, {})
        lines = ["\n## 时段相对强弱\n"]
        for kind, values in intervals.items():
            peer = peers[kind]
            group_return = peer["peer_return"]
            comparison = (f"同行 {group_return:+.2%} · 个股减同行 {peer['stock_minus_peer']:+.2%}"
                          if group_return is not None else "同行证据不足")
            label = "开场跳空锚点" if kind == "opening_gap" else "时段内锚点"
            lines.append(f"- {label} · {market['feed'].upper()} · 个股 {values['stock']:+.2%}"
                         f" · QQQ {values['qqq']:+.2%} · {comparison}"
                         f"（{peer['comparable_issuers']}/{peer['reference_issuers']} 家）"
                         f" · {_signal_clock(values['stock_start_utc'])} 至 {_signal_clock(values['stock_stop_utc'])}")
        if not intervals:
            lines.append("缺少同时间的有效行情。")
        detail[key] += "\n" + "\n".join(lines) + "\n"
    if captured:
        time_note = (f"行情收齐 {market['available_at_utc']} · "
                     f"实际采集落后 {market['observed_delay_seconds']:.1f} 秒。")
    else:
        time_note = (f"模拟可读 {market['simulated_available_at_utc']} · "
                     f"模型延迟 {market['modeled_delay_seconds']} 秒。")
    sampling_note = ("> 固定时点抽样，只包含时段开场报价和截面前十分钟，不是连续异动监控。\n"
                     if market["sampling_mode"] == "fixed_clock_anchor_and_tail" else "")
    baseline_coverage = Counter(selection.coverage.get(s, "not_in_session_scope") for s in selection.baseline_symbols)
    baseline_label = ("冻结日级参考榜" if frozen_reference else
                      "SIP 迁移归档参考榜" if selection.baseline_evidence else "正式榜")
    comparison_note = (
        f"> {baseline_label} {len(selection.baseline_symbols)} 只，"
        f"本时点完成评分 {baseline_coverage['scored']} 只。\n"
        if selection.baseline_symbols else ""
    )
    if frozen_reference:
        archive_note = (f"> 对照来自冻结 SIP 日级特征，不是曾发布的正式榜。旧池口径 {baseline_evidence['watchlist_kind']}，"
                        f"市场状态 {baseline_evidence['baseline_regime']}。只比较原池重排，不评估池外增量。\n")
    elif selection.baseline_evidence:
        archive_note = (
            f"> 对照仅为 SIP 归档重建。名单生成于 {selection.baseline_evidence['generated_at_utc']}，"
            "没有可核验的正式首次可读回执。与已实际发布的对照分开统计。\n"
        )
    else:
        archive_note = ""
    covered = [row for row in market["rows"] if row["symbol"] in selection.coverage]
    with_quote = sum(row["current_quote"] is not None for row in covered)
    header = (
        ("> 离线重放 · 可用时间取自原始证据或历史模型。\n" if offline_replay else "") +
        f"> 行情截止 {market['cutoff_utc']} · {time_note}\n"
        f"> 候选范围 {selection.universe_mode}。\n"
        f"{sampling_note}{archive_note}"
        f"{comparison_note}"
        f"> 底单 {len(selection.coverage)} 只 · 本轮采集 {len(covered)} 只（不含 QQQ） · "
        f"同步可用报价 {with_quote} 只 · 已评分 {len(selection.decisions)} 只 · "
        f"入榜 {len(selection.shortlist)} 只 · {'归档' if selection.baseline_evidence else '正式'}"
        f"对照日 {selection.baseline_session or '未知'}。\n\n"
    )
    leads = [
        row
        for row in covered if row["state"] in {"confirmed", "research_lead"}
    ]
    lifecycle = selection.trigger_history or {"status": "single_cutoff", "reason": "continuous_prefix_not_supplied"}
    tracked = lifecycle.get("tracked", {})
    lead_notes = "\n".join(_lead_text(row, selection.admission[row["symbol"]], tracked.get(row["symbol"]),
                                     market["cutoff_utc"]) for row in leads)
    lead_section = "## 时段异动线索\n\n" + (lead_notes or "本窗口已采集范围内无合格异动线索。") + "\n\n"
    if "discovery_thresholds" in market:
        funnel = discovery_funnel(selection)
        preview = [row for row in covered
                   if (row.get("opening_gap") or {}).get("first_window_state") == "pending_second_window"]
        lead_section += "### 发现与准入覆盖\n\n"
        windows = market["window_coverage"]
        if windows["completed_prefix_windows"] is not None:
            lead_section += f"开场连续 {windows['completed_prefix_windows']} 窗。"
        lead_section += f"已采集范围内 {windows['symbols_with_any_print']} 只有成交。\n\n"
        for origin, counts in funnel.items():
            lead_section += (f"- {origin} · 已采集 {counts['queried']} · 同步报价 {counts['quoted']}"
                             f" · 相对强弱越线 {counts['price_gate']} · 通过流动性 {counts['liquidity']}"
                             f" · 有可比量能 {counts['comparable_volume']} · 确认 {counts['confirmed']}"
                             f" · 财务可评 {counts['scored']} · 统一资格 {counts['eligible']}"
                             f" · 入榜 {counts['selected']}。\n")
        lead_section += "\n### 首窗跳空预览记录\n\n"
        if not any(row.get("opening_gap") for row in covered):
            lead_section += "本截面缺少可用于确认开场跳空的前段报价或竞价证据，段内异动仍独立分析。\n\n"
        if preview:
            lead_section += "\n".join(
                f"- {row['symbol']} · 首窗待第二窗确认 · "
                f"{_signal_clock(row['opening_gap']['first_window_available_at_utc'])} · "
                f"两窗当前状态 {row['discovery_branches']['opening_gap']['state']}"
                for row in sorted(preview, key=lambda row: row["symbol"])
            ) + "\n\n"
        else:
            lead_section += "无可核的首窗跳空提示。\n\n"
    if lifecycle["status"] != "ready":
        lead_section += "未核验连续时段证据，不能判断这是否是首次出现。\n\n"
    else:
        disappeared = [(name, item["last"]) for name, item in tracked.items()
                       if not item["active"] and name in selection.coverage]
        if disappeared:
            lead_section += "### 此前线索现已不满足\n\n"
            for name, last in sorted(disappeared, key=lambda item: (item[1]["cutoff_utc"], item[0]), reverse=True)[:20]:
                label = "当前证据不足" if last["change"] == "evidence_lost" else "已不满足"
                lead_section += f"- {name} · {label} · {_signal_clock(last['cutoff_utc'])} · {last['reason']}\n"
            lead_section += "\n"
    short = selection.short_research
    short_section = None
    downside_cohort = None
    if short.enabled:
        try:
            if selection.downside_scope is not None:
                downside_cohort = freeze_session_downside_cohort(short, market, selection.downside_scope)
            short_section = render_short_snapshot_section(short, renderer_revision=renderer_revision)
        except Exception:
            downside_cohort = None
            short = unavailable_short_research_result(
                ("SESSION_DOWNSIDE_RENDER_FAILED",), signal_date=day, market_data_feed=market["feed"],
            )
            short_section = render_unavailable_short_snapshot_section(short, renderer_revision=renderer_revision)
    attachments = ""
    if short.enabled:
        attachments = ("\n## 下行研究的数据口径\n\n时段走势与估值配合最近完成的 SIP 日量。"
                       "完整行情请求不代表每只都有报价或财报。券源未核验时保持未知。\n")
        if scope := selection.downside_scope:
            attachments += (f"该时段范围 {scope['eligible']} 只，实际采集 {scope['captured']} 只，"
                            f"身份核验 {scope['matching_ids']} 只，同步可用报价 {scope['quoted']} 只。\n")
    csv_text = short_candidates_csv(short) if short.enabled else None
    topics = _archived_topics(selection.official_topics)
    topic_section = _session_topics_section(selection.session_topics)
    action_list = header + render_action_list_v2(
        selection.shortlist, all_decisions=selection.decisions, title=title, cadence="session",
        short_research=short, short_section=short_section, followed_stocks=selection.followed or None,
        followed_unavailable=selection.followed_issue, renderer_revision=renderer_revision,
    ) + topics + topic_section + attachments + "\n" + lead_section + _phase_handoff_section(selection.phase_handoff)
    weekly_title = "本周研究进展 · 时段观察"
    weekly = header + "> 周线形态仅引用已经完成的常规交易周。以下名单反映本时点候选状态。\n\n" + render_action_list_v2(
        selection.shortlist, all_decisions=selection.decisions, title=weekly_title, cadence="weekly",
        short_research=short, short_section=short_section, followed_stocks=selection.followed or None,
        followed_unavailable=selection.followed_issue, renderer_revision=renderer_revision,
    ) + topics + topic_section
    with TemporaryDirectory(dir=parent) as staging_dir:
        stage = Path(staging_dir) / "snapshot"
        (stage / "detailed").mkdir(parents=True)
        (stage / "action_list.md").write_text(action_list, encoding="utf-8")
        (stage / "weekly_review.md").write_text(weekly, encoding="utf-8")
        for relative, markdown in detail.items():
            file = stage / relative
            file.write_text(markdown, encoding="utf-8")
            file.with_suffix(".html").write_text(render_portable_report(
                file.stem, markdown, context=context,
            ), encoding="utf-8")
        (stage / "daily.html").write_text(render_portable_report(
            title, action_list, context=context, load_detail=detail.get, short_csv=csv_text,
        ), encoding="utf-8")
        (stage / "weekly.html").write_text(render_portable_report(
            weekly_title, weekly, context=context, load_detail=detail.get, short_csv=csv_text,
        ), encoding="utf-8")
        if short.enabled:
            (stage / "short_research.json").write_text(short_research_json(short), encoding="utf-8")
            (stage / "short_candidates.csv").write_text(csv_text, encoding="utf-8")
            if downside_cohort is not None:
                (stage / "session_downside_cohort.json").write_text(_json(downside_cohort), encoding="utf-8")
        (stage / "session_review.json").write_text(_json({
            "capability_status": selection.review_status, "risk_cards": selection.risk_cards,
            "followed": selection.followed, "followed_unavailable": selection.followed_issue,
            "archived_official_topics": selection.official_topics,
        }), encoding="utf-8")
        if selection.session_topics is not None:
            (stage / "session_topics.json").write_text(_json(selection.session_topics), encoding="utf-8")
        (stage / "decisions.jsonl").write_text(stock_decisions_to_jsonl(selection.decisions), encoding="utf-8")
        (stage / "market.json").write_text(_json(market), encoding="utf-8")
        (stage / "trigger_history.json").write_text(_json(lifecycle), encoding="utf-8")
        if selection.phase_handoff is not None:
            (stage / "phase_handoff.json").write_text(_json(selection.phase_handoff), encoding="utf-8")
        if selection.discovery_comparison is not None:
            (stage / "discovery_comparison.json").write_text(_json(selection.discovery_comparison), encoding="utf-8")
        (stage / "coverage.json").write_text(_json({
            "coverage": selection.coverage, "origins": selection.origins, "admission": selection.admission,
            "official_baseline_coverage": dict(baseline_coverage),
            **({"discovery_funnel": funnel} if "discovery_thresholds" in market else {}),
        }), encoding="utf-8")
        files = {str(file.relative_to(stage)): hashlib.sha256(file.read_bytes()).hexdigest()
                 for file in sorted(stage.rglob("*")) if file.is_file()}
        manifest = _json({**identity, "files_sha256": files})
        (stage / "run_manifest.json").write_text(manifest, encoding="utf-8")
        try:
            os.rename(stage, destination)
        except OSError:
            if (not destination.is_dir() or (destination / "run_manifest.json").read_text() != manifest
                    or any(hashlib.sha256((destination / rel).read_bytes()).hexdigest() != checksum
                           for rel, checksum in files.items())):
                raise
    _advance_research_pointer(root, destination, identity)
    return destination
