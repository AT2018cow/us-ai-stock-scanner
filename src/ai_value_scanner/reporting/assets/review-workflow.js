"use strict";

// Records are local annotations on an immutable issuer/session, never portfolio instructions.
const choices = {
  deep_dive: "深入研究",
  wait: "等待条件",
  reject: "放弃本次判断",
  watch: "加入自选",
  ack: "本期已复核",
  archive: "停止跟踪，保留记录",
};
const triggers = {
  filing: "下次定期申报",
  entry: "入场条件就绪",
  risk: "出现严重风险",
  cash: "经营现金流同比增速提高",
  change: "公司或入场判断变化",
};
const reasons = {
  retained_priority: "上期已在日报，本期仍优先复核",
  grace: "上期优先，本期软性降级，获一日宽限",
  new_priority_slot: "本期优先复核，获得留存后的空余名额",
  outside_capacity: "满足候选条件，当日报名额已分配",
  conditions_not_met: "未满足本期日报入选或留存条件",
  weekly_fallback: "无既有名单，沿用周报截取",
  priority_or_change: "优先或发生状态变化",
  archived_member: "归档确认在榜，具体路径待核验",
  unverified_position: "缺少可复算的选择上下文",
};
const statusLabels = {
  PASS: "通过",
  BLOCK: "未通过",
  WARN: "提示",
  UNKNOWN: "待核验",
  NOT_APPLICABLE: "不适用",
};
const parts = {
  valuation_context: "估值",
  profitability_cash: "盈利与经营现金",
  growth_stability: "增长稳定性",
  operating_red_flags: "经营风险",
  balance_sheet: "资产负债",
  capital_efficiency: "资本效率",
  dilution: "稀释",
};
const dayPattern = /^\d{4}-\d{2}-\d{2}$/;
const digestPattern = /^[a-f0-9]{64}$/;
const textFields = ["conclusion", "support", "source", "invalidate"];
const sessionLabels = { overnight: "夜盘", pre_market: "盘前", regular: "常规盘", post_market: "盘后" };
const sessionReasons = {
  not_in_session_scope: "不在本轮采集范围",
  session_quote_unavailable: "已查询，没有可用同步报价",
  market_only: "有归档行情，未登记评分覆盖",
  financial_evidence_pending: "财务证据待补",
  financial_provider_unavailable: "财务来源不可用",
  financial_issuer_unverified: "财务发行人待核验",
  daily_history_unavailable: "完成的 SIP 日线缺失",
  shares_unverified: "股份口径待核验",
  security_identity_unverified: "证券身份待核验",
  brokerage_overnight_halt: "券商夜盘停牌",
  brokerage_overnight_ineligible: "未获券商夜盘资格",
  quality_or_entry_not_eligible: "质量或入场未达到名单资格",
  outside_pool_discovery_unconfirmed: "原池外，未确认上行异动",
  beyond_attention_cap: "已评估，未进入本次名额",
  selected: "归档确认入榜",
  scored: "已完成评分",
};
const sessionOrigins = {
  official_shortlist: "最近正式榜内",
  official_pool: "原池榜外",
  outside_official_pool: "原池外",
  baseline_unknown: "最近正式身份待核验",
};
const securityIdPattern = /^[A-Za-z0-9:._-]{1,160}$/;
const validCutoff = (v) => typeof v === "string" &&
  /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:\d{2})$/.test(v) &&
  Number.isFinite(Date.parse(v));
const sameStream = (a, b) => Boolean(a && b && a.phase === b.phase && a.feed === b.feed && a.clockMode === b.clockMode);
function validSession(s) {
  return Boolean(s && Object.hasOwn(sessionLabels, s.phase) && ["sip", "boats"].includes(s.feed) &&
    ["recorded_capture", "historical_research"].includes(s.clockMode) && validCutoff(s.cutoff));
}
function comparableSessions(before, now) {
  return Boolean(sameStream(before?.session, now.session) && before.session.configDigest === now.session.configDigest &&
    before.calendarVersion === now.calendarVersion && before.discoveryVersion === now.discoveryVersion &&
    before.samplingMode === now.samplingMode && before.universeMode === now.universeMode && before.modeledDelay === now.modeledDelay &&
    JSON.stringify(before.policy) === JSON.stringify(now.policy) &&
    Date.parse(before.session.cutoff) < Date.parse(now.session.cutoff) &&
    (now.session.clockMode !== "recorded_capture" ||
      (validCutoff(before.readable) && validCutoff(now.readable) && Date.parse(before.readable) <= Date.parse(now.readable))));
}
function validDay(value) {
  if (typeof value !== "string" || !dayPattern.test(value)) return false;
  const utc = new Date(value + "T00:00:00Z");
  return Number.isFinite(utc.getTime()) && utc.toISOString().slice(0, 10) === value;
}
function validNote(n) {
  return (
    n &&
    n.version === 1 &&
    typeof n.id === "string" &&
    /^[a-zA-Z0-9-]{8,80}$/.test(n.id) &&
    typeof n.symbol === "string" &&
    /^[A-Z0-9][A-Z0-9.-]{0,31}$/.test(n.symbol) &&
    typeof n.cik === "string" &&
    /^\d{10}$/.test(n.cik) &&
    n.cik !== "0000000000" &&
    validDay(n.day) &&
    typeof n.digest === "string" &&
    digestPattern.test(n.digest) &&
    typeof n.at === "string" &&
    /^\d{4}-\d{2}-\d{2}T.*Z$/.test(n.at) &&
    Number.isFinite(Date.parse(n.at)) &&
    (n.session === undefined || (validSession(n.session) && typeof n.session.securityId === "string" &&
      securityIdPattern.test(n.session.securityId))) &&
    Object.hasOwn(choices, n.choice) &&
    Object.hasOwn(triggers, n.trigger) &&
    textFields.every((k) => typeof n[k] === "string" && n[k].length <= 3000)
  );
}
function latestNotes(events, day) {
  const latest = new Map();
  for (const event of events
    .filter((e) => e.session === undefined && e.day <= day)
    .sort((a, b) => a.day.localeCompare(b.day) || a.at.localeCompare(b.at) || a.id.localeCompare(b.id))) {
    latest.set(event.symbol + "/" + event.cik, event);
  }
  return [...latest.values()];
}
function viewNotes(events, data) {
  if (!data.session) return latestNotes(events, data.day);
  const latest = new Map();
  for (const note of events.filter((n) => sameStream(n.session, data.session) &&
    Date.parse(n.session.cutoff) <= Date.parse(data.session.cutoff)).sort((a, b) =>
      Date.parse(a.session.cutoff) - Date.parse(b.session.cutoff) || a.at.localeCompare(b.at) || a.id.localeCompare(b.id))) {
    latest.set(note.symbol + "/" + note.cik + "/" + note.session.securityId, note);
  }
  return [...latest.values()];
}
function sessionChange(before, now, from) {
  if (!before?.cik || !before.securityId || before.cik !== now.cik || before.securityId !== now.securityId)
    return { comparable: false };
  const oldParts = { ...before.operating, valuation_context: before.valuation }, parts = { ...now.operating, valuation_context: now.valuation };
  const changed = Object.fromEntries([...new Set([...Object.keys(oldParts), ...Object.keys(parts)])].sort()
    .filter((k) => oldParts[k] !== parts[k]).map((k) => [k, [oldParts[k], parts[k]]]));
  const filingComparable = Boolean(before.filing && now.filing), evidenceComparable = Boolean(before.financialDigest && now.financialDigest);
  const gateStates = (record) => (record.blockers || []).map((gate) => [gate.key, gate.status]).sort();
  return {
    comparable: true, from, parts: changed, filingComparable,
    newFiling: filingComparable && before.filing !== now.filing, evidenceComparable,
    financialEvidence: evidenceComparable && before.financialDigest !== now.financialDigest,
    grade: [before.grade, now.grade], entry: [before.entry, now.entry], action: [before.action, now.action],
    confidence: [before.confidence, now.confidence],
    coverage: JSON.stringify(before.coverageGaps) !== JSON.stringify(now.coverageGaps),
    risks: JSON.stringify([before.riskCodes, gateStates(before)]) !== JSON.stringify([now.riskCodes, gateStates(now)]),
  };
}
function changedPair(pair) {
  return Array.isArray(pair) && pair[0] !== pair[1];
}
function comparableCashGrowth(before, now) {
  return (
    Number.isFinite(now.cashGrowth) &&
    Number.isFinite(before.cashGrowth) &&
    ["positive_base", "both_negative"].includes(now.cashBasis) &&
    now.cashBasis === before.cashBasis
  );
}
function triggerEvents(note, before, now) {
  const events = [];
  if (now.hard && !before.hard) events.push("严重降级或留存条件失效");
  if (now.action === "AVOID" && before.action !== now.action) events.push("行动降为降低关注");
  if (now.entry === "TREND_DAMAGED" && before.entry !== now.entry) events.push("价格趋势受损");
  if (now.unavailable && !before.unavailable) events.push("关键数据不可用");
  if (now.coverageGaps.some((code) => !before.coverageGaps.includes(code))) events.push("新增财务证据缺口");
  if (before.entry === "ENTRY_READY" && now.entry !== before.entry) events.push("原先就绪的入场条件已失效");
  if (before.action === "PRIORITY_REVIEW" && now.action !== before.action)
    events.push("原先优先复核的条件已失效");
  if (note.trigger === "filing" && now.filing && before.filing && now.filing !== before.filing)
    events.push("新定期申报");
  if (
    note.trigger === "entry" &&
    !now.unavailable &&
    before.entry !== "ENTRY_READY" &&
    now.entry === "ENTRY_READY"
  )
    events.push("入场条件已确认");
  if (note.trigger === "cash" && comparableCashGrowth(before, now) && now.cashGrowth > before.cashGrowth)
    events.push("同口径经营现金流同比增速提高");
  const c = now.change;
  if (
    note.trigger === "change" &&
    c.comparable &&
    (changedPair(c.grade) ||
      changedPair(c.entry) ||
      changedPair(c.action) ||
      c.newFiling ||
      c.financialEvidence ||
      c.risks ||
      c.coverage)
  )
    events.push("研究判断的依据发生变化");
  return events;
}
function coverageIssue(note, before, now) {
  if (now.unavailable || before.unavailable) return "存在证据缺失的交易日";
  if (note.trigger === "filing" && (!before.filing || !now.filing)) return "定期申报身份不足";
  if (note.trigger === "cash" && !comparableCashGrowth(before, now))
    return "经营现金流同比缺失或比较基数发生变化";
  return "";
}
// Load each preceding session through its recorded manifest digest. Continued agreement of
// two endpoints alone cannot rule out an intervening trigger, identity change or data gap.
async function assessNote(note, current, load) {
  const notices = new Map();
  const issue = new Set();
  const currentStock = current.bySymbol.get(note.symbol);
  const remember = (key, day) => notices.set(key, day);
  if (!currentStock || currentStock.cik !== note.cik)
    return { note, notices, issue: ["本期未覆盖该证券或证券身份不一致"] };
  let cursor = current;
  while (cursor.day > note.day) {
    const prev =
      cursor.previousDigest && cursor.previousDay < cursor.day ? await load(cursor.previousDay) : null;
    if (!prev || prev.digest !== cursor.previousDigest) {
      issue.add("相邻快照缺失、版本变化或摘要不匹配");
      break;
    }
    const now = cursor.bySymbol.get(note.symbol),
      before = prev.bySymbol.get(note.symbol);
    if (!now || !before || before.cik !== note.cik || now.cik !== note.cik) {
      issue.add("期间未覆盖该证券或证券身份不一致");
      break;
    }
    for (const reason of triggerEvents(note, before, now)) remember(reason, cursor.day);
    const gap = coverageIssue(note, before, now);
    if (gap) issue.add(gap);
    cursor = prev;
  }
  if (cursor.day !== note.day || cursor.digest !== note.digest) {
    // The user's reference could not be bound to this chain. Do not ascribe observed changes to their note.
    notices.clear();
    issue.add("上次阅读快照未能核验");
    if (currentStock.hard) remember("本期可见严重风险，首次出现日期待核验", current.day);
    if (currentStock.unavailable) remember("本期关键数据不可用", current.day);
  }
  return { note, notices, issue: [...issue] };
}

async function assessSessionNote(note, current, load) {
  const result = { note, notices: new Map(), issue: [] };
  const r = current.bySymbol.get(note.symbol);
  if (!r || r.cik !== note.cik || r.securityId !== note.session.securityId) {
    result.issue.push("本时段未覆盖该证券，或发行人及股份身份不一致");
    return result;
  }
  if (note.digest === current.digest && note.session.cutoff === current.session.cutoff) return result;
  const anchor = await load(note.digest);
  if (!anchor || anchor.digest !== note.digest || anchor.day !== note.day
      || !sameStream(anchor.session, note.session) || anchor.session.cutoff !== note.session.cutoff
      || !comparableSessions(anchor, current)) {
    result.issue.push("上次时段快照不在当前导出，或时点、回执、配置不可比较");
    return result;
  }
  const before = anchor.bySymbol.get(note.symbol);
  const change = sessionChange(before, r, anchor.session.cutoff);
  if (!change.comparable) {
    result.issue.push("上次快照的发行人或股份身份无法核验");
    return result;
  }
  const currentRecord = { ...r, change };
  for (const why of triggerEvents(note, before, currentRecord)) result.notices.set(why, current.session.cutoff);
  const gap = coverageIssue(note, before, currentRecord);
  if (gap) result.issue.push(gap);
  return result;
}

function sessionComparisonLines(data) {
  // Earlier offline exports only carried the universe mode. Unknown old
  // projections must not be promoted into evidence of an actual publication.
  const frozen = ["frozen_sip_dataset_pit_watchlist", "frozen_sip_dataset_approximate_watchlist"].includes(data.universeMode) ||
    data.baselineKind === "frozen_daily";
  const reconstructed = data.universeMode === "reconstructed_sip_archive_and_predeclared_sample" ||
    data.baselineKind === "reconstructed_sip";
  const baseline = frozen ? "冻结 SIP 日级数据重建榜" : reconstructed ? "SIP 迁移归档重建榜" :
    data.baselineKind === "published" ? "当时已发布的最近正式名单" : "参考榜来源未核验";
  const lines = ["以下为同一时点的冻结名单。名单不代表成交或回报。"];
  if (frozen || reconstructed) lines.push("A 不是当时发布的正式榜。");
  if (data.baselineDay) lines.push("参考交易日 " + data.baselineDay);
  if (frozen) lines.push("只比较原池重排，不评估池外增量。");
  const groups = data.comparisons || {};
  const names = (items) => (items.length ? items.join("、") : "无");
  const defs = { A: baseline, B: "只更新原池", C: "含榜外发现" };
  for (const key of frozen ? ["A", "B"] : ["A", "B", "C"]) {
    const members = groups[key];
    lines.push(key + " · " + defs[key] + " · " + (Array.isArray(members)
      ? members.length + " 只 · " + names(members) : "原归档未记录"));
  }
  if (!frozen && Array.isArray(groups.B) && Array.isArray(groups.C)) {
    const b = new Set(groups.B), c = new Set(groups.C);
    lines.push("C 对 B 换入 " + names(groups.C.filter((s) => !b.has(s))) +
      "，换出 " + names(groups.B.filter((s) => !c.has(s))) + "。");
  }
  return lines;
}

if (typeof module !== "undefined" && module.exports)
  module.exports = { validNote, latestNotes, assessNote, viewNotes, assessSessionNote, sessionChange, sessionComparisonLines };
if (typeof document !== "undefined") startWorkbench();

function startWorkbench() {
  const el = (id) => document.getElementById(id);
  const node = (tag, text, parent) => {
    const e = document.createElement(tag);
    if (text !== undefined) e.textContent = text;
    if (parent) parent.append(e);
    return e;
  };
  const button = (text, action, parent) => {
    const b = node("button", text, parent);
    b.type = "button";
    b.onclick = action;
    return b;
  };
  const link = (text, href, parent) => {
    const a = node("a", text, parent);
    a.href = href;
    return a;
  };
  const message = (text) => {
    el("status").textContent = text;
  };
  const phases = {
    tracking: "跟踪日报",
    discovery: "发现新机会",
    changes: "全部变化",
    personal: "我的研究",
    scenarios: "比较高级设置",
  };
  const options = [...el("day").options];
  const days = new Set(options.filter((o) => !o.dataset.phase).map((o) => o.value));
  const sessions = new Map(options.filter((o) => o.dataset.phase && digestPattern.test(o.value) && validSession(o.dataset))
    .map((o) => [o.value, o.dataset]));
  const cache = new Map(),
    pending = new Map();
  window.receiveResearchDay = (data) => {
    if (!data || data.schemaVersion !== 1 || !digestPattern.test(data.digest) || !Array.isArray(data.records)) return;
    const meta = sessions.get(data.digest);
    if (data.session) {
      if (!validDay(data.day) || !validSession(data.session) || !sameStream(data.session, meta)
          || data.session.digest !== data.digest || data.session.configDigest !== meta.configDigest
          || data.session.cutoff !== meta.cutoff) return;
    } else if (!days.has(data.day)) return;
    data.bySymbol = new Map(data.records.map((r) => [r.symbol, r]));
    cache.set(data.session ? data.digest : data.day, data);
  };
  function load(day) {
    if (!days.has(day) && !sessions.has(day)) return Promise.resolve(null);
    if (cache.has(day)) return Promise.resolve(cache.get(day));
    if (pending.has(day)) return pending.get(day);
    const task = new Promise((resolve) => {
      const script = node("script");
      script.src = (sessions.has(day) ? "sessions/archive/" : "history/") + day + "/review-data.js";
      const finish = () => {
        pending.delete(day);
        script.remove();
        resolve(cache.get(day) || null);
      };
      script.onload = finish;
      script.onerror = finish;
      document.head.append(script);
    });
    pending.set(day, task);
    return task;
  }
  const ns = "scanner.review.v1/" + location.pathname + "/";
  const memory = new Map();
  let saved = true;
  function read(key) {
    try {
      return localStorage.getItem(ns + key);
    } catch {
      saved = false;
      return null;
    }
  }
  function write(key, value) {
    memory.set(key, value);
    try {
      localStorage.setItem(ns + key, value);
    } catch {
      saved = false;
    }
  }
  function events() {
    const all = new Map(memory);
    try {
      for (let i = 0; i < localStorage.length; i++) {
        const key = localStorage.key(i);
        if (key && key.startsWith(ns + "note/")) all.set(key.slice(ns.length), localStorage.getItem(key));
      }
    } catch {
      saved = false;
    }
    const rows = [];
    for (const [key, value] of all) {
      if (!key.startsWith("note/")) continue;
      try {
        const n = JSON.parse(value);
        if (validNote(n) && key === "note/" + n.id) rows.push(n);
      } catch {
        /* ignore unrelated/corrupt storage */
      }
    }
    return rows;
  }
  const params = new URLSearchParams(location.search);
  let mode = Object.hasOwn(phases, params.get("mode")) ? params.get("mode") : "tracking";
  let symbol = (params.get("symbol") || "").trim().toUpperCase(),
    data,
    assessments = [],
    request = 0,
    assessmentRequest = 0;
  function syncBudget() {
    const value = Number(read("budget"));
    el("budget").value = Number.isInteger(value) && value >= 1 && value <= 100 ? value : 5;
  }
  syncBudget();
  const session = params.get("snapshot") ?? params.get("day") ?? el("day").value;
  el("day").value = session;
  function urlState() {
    const q = new URLSearchParams(data.session ? { snapshot: data.digest, mode } : { day: data.day, mode });
    if (symbol) q.set("symbol", symbol);
    try {
      history.replaceState(null, "", "?" + q.toString());
    } catch {
      /* file readers can disallow history changes */
    }
  }
  const show = (value) => (value === undefined || value === null || value === "" ? "待核验" : String(value));
  const names = (list) => (list.length ? list.join("、") : "无");
  const reviewPath = (note) => note.session ? "review.html?snapshot=" + note.digest : "review.html?day=" + note.day;
  const archivePath = () => data.session ? "sessions/archive/" + data.digest + "/" : "history/" + data.day + "/";
  const sessionReason = (code) => sessionReasons[code] || show(code);
  const sessionSource = (item) => sessionLabels[item.session.phase] + " · " + item.session.feed.toUpperCase() +
    " · 截止 " + item.session.cutoff + (item.session.clockMode === "recorded_capture"
      ? " · 行情收齐 " + show(item.available) + " · 核验可读 " + show(item.readable)
        + " · 实际采集落后 " + show(item.observedDelay) + " 秒"
      : " · 历史回放，模拟延迟 " + show(item.modeledDelay) + " 秒");
  const identityMatches = (note, record) => record?.cik === note.cik &&
    (!note.session || note.session.securityId === record.securityId);
  const section = (parent, title) => {
    const d = node("details", undefined, parent);
    node("summary", title, d);
    return d;
  };
  function choose(s, focus = true) {
    symbol = s;
    el("symbol").value = s;
    urlState();
    detail();
    if (focus) el("security").focus();
  }
  function card(parent, s) {
    const r = data.bySymbol.get(s);
    if (!r) return;
    const b = button(s + " · " + r.judgment, () => choose(s), parent);
    b.className = "item";
    if (data.session) {
      node("small", (data.daily.includes(s) ? "时段榜内" : "时段榜外") + " · " +
        sessionReason(r.reason) + " · " + (sessionOrigins[data.universe[s]?.origin] || "历史身份待核验"), b);
      return;
    }
    const i = data.daily.indexOf(s),
      j = data.discovery.indexOf(s);
    node(
      "small",
      (mode === "discovery" && j >= 0 ? "发现 " + (j + 1) + "/" + data.discovery.length + " · " : "") +
        (i >= 0 ? "日报 " + (i + 1) + "/" + data.daily.length : "日报外") +
        " · 全池 #" +
        r.rank +
        " · " +
        (reasons[r.reason] || "路径待核验"),
      b
    );
  }
  function group(parent, title, symbols, fold = false) {
    const container = fold ? section(parent, title + "（" + symbols.length + "）") : parent;
    if (!fold) node("h3", title + "（" + symbols.length + "）", parent);
    if (!symbols.length) node("p", "无", container);
    else symbols.forEach((s) => card(container, s));
  }
  function renderAlerts() {
    const box = el("alerts");
    box.replaceChildren();
    const pendingReviews = assessments.filter((a) => a.notices.size || a.issue.length);
    if (pendingReviews.length) {
      const p = node("p", undefined, box);
      p.className = "notice";
      button(
        "我的研究有 " + pendingReviews.length + " 项触发或待核验（含日报外）",
        () => setMode("personal"),
        p
      );
    }
    if (!saved)
      node("p", "浏览器限制本地保存，当前标签页内可用。关闭前请导出个人记录。", box).className = "notice";
  }
  function setMode(m) {
    mode = m;
    if (data) {
      urlState();
      render();
    }
  }
  function sessionView(box) {
    node("p", sessionSource(data), box);
    if (mode === "scenarios") {
      for (const line of sessionComparisonLines(data)) node("p", line, box);
      node("small", "正式日报的留存及扣分敏感性比较只在正式快照中呈现。", box);
      return;
    }
    if (mode === "changes") {
      node("p", data.previousSnapshot
        ? "对照同源、同配置的已导出快照 " + data.previousSnapshot.session.cutoff + "。两点之间未逐窗核验。"
        : "当前导出没有可核验的同源、同配置上期时段快照。", box);
      if (!data.previousSnapshot) return;
      const changed = data.records.filter(({change: c}) => c.comparable &&
        (changedPair(c.entry) || changedPair(c.action) || changedPair(c.grade) || changedPair(c.confidence) ||
          Object.keys(c.parts).length || c.newFiling || c.financialEvidence || c.risks || c.coverage));
      group(box, "同一发行人与股份身份的判断变化", changed.map((r) => r.symbol));
      const unknown = data.records.filter((r) => !r.change.comparable && data.previousSnapshot.bySymbol.has(r.symbol));
      if (unknown.length) node("p", "两期同代码但身份或证据不可核验 " + names(unknown.map((r) => r.symbol)) + "。", box);
      return;
    }
    const budget = Number(el("budget").value);
    if (mode === "discovery") {
      node("p", "只列当前时段最近正式榜之外的实际归档线索。未确认放量或财务未补的线索不当作入榜。", box);
      const showLeads = (leads, parent) => {
        for (const clue of leads) {
          const b = button(clue.symbol + " · " + (clue.state === "confirmed" ? "已确认异动" : "研究线索") +
             " · " + (clue.direction === "down" ? "下行" : "上行"), () => choose(clue.symbol), parent);
          b.className = "item";
          node("small", (sessionOrigins[data.universe[clue.symbol]?.origin] || "历史身份待核验") +
             " · 相对 QQQ " + (Number.isFinite(clue.excess) ? (100 * clue.excess).toFixed(2) + "%" : "待核验") +
             " · 首见截止 " + show(clue.firstCutoff), b);
        }
      };
      if (!data.leads.length) node("p", "此归档无榜外异动线索。", box);
      showLeads(data.leads.slice(0, budget), box);
      if (data.leads.length > budget) showLeads(data.leads.slice(budget), section(box, "超出本次阅读预算"));
      group(box, "时段 Top-" + data.cap, data.daily, true);
    } else {
      node("p", "时段 Top-" + data.cap + " · 已评估候选 " + data.records.length + " 只，入榜 " + data.daily.length + " 只。", box);
      data.daily.slice(0, budget).forEach((s) => card(box, s));
      if (data.daily.length > budget) group(box, "超出本次阅读预算", data.daily.slice(budget), true);
    }
  }
  function render() {
    if (!data) return;
    document
      .querySelectorAll("[data-mode]")
      .forEach((b) => b.setAttribute("aria-pressed", String(b.dataset.mode === mode)));
    const box = el("list");
    box.replaceChildren();
    el("view-title").textContent = data.session && mode === "tracking" ? "时段跟踪" : phases[mode];
    renderAlerts();
    if (mode === "personal") {
      personal(box);
      return;
    }
    if (data.session) {
      sessionView(box);
      return;
    }
    if (mode === "scenarios") {
      scenarios(box);
      return;
    }
    if (mode === "changes") {
      node(
        "p",
        data.previousDigest
          ? "与 " + data.previousDay + " 的正式收盘比较。"
          : "上个交易日缺少同版本可比快照。",
        box
      );
      const changes = data.records.filter(
        (r) =>
          r.change.comparable &&
          (changedPair(r.change.entry) ||
            changedPair(r.change.action) ||
            changedPair(r.change.grade) ||
            changedPair(r.change.confidence) ||
            Object.keys(r.change.parts).length ||
            r.change.newFiling ||
            r.change.financialEvidence ||
            r.change.coverage ||
            r.change.risks)
      );
      const changedSymbols = new Set(changes.map((r) => r.symbol));
      group(
        box,
        "原日报内有变化",
        data.daily.filter((s) => changedSymbols.has(s))
      );
      const shared = changes.filter((r) => r.blockers.some((g) => g.key === "market_regime"));
      group(
        box,
        "共同的防御行情条件，展开查看每家公司的子条件",
        shared.map((r) => r.symbol),
        true
      );
      group(
        box,
        "同受防御条件影响且另有个股阻碍",
        shared.filter((r) => r.blockers.some((g) => g.key !== "market_regime")).map((r) => r.symbol),
        true
      );
      group(box, "全池新升优先复核", data.upgrades, true);
      group(
        box,
        "全池判断或证据变化",
        changes.map((r) => r.symbol),
        true
      );
      return;
    }
    const discovery = mode === "discovery",
      list = discovery ? data.discovery : data.daily;
    node(
      "p",
      discovery
        ? "使用与正式日报相同的 " +
            data.daily.length +
            " 个名额。换入 " +
            names(data.added) +
            "，移出本视图 " +
            names(data.moved) +
            "。"
        : "正式日报 " + data.daily.length + " 只 · 优先复核 " + data.priorityCount + " 只。",
      box
    );
    if (!data.previousDigest) node("p", "缺少可比上期，升级与变化待核验。", box);
    else if (discovery)
      node(
        "p",
        "全池 " +
          data.upgrades.length +
          " 次升级，其中 " +
          data.upgrades.filter((s) => list.includes(s)).length +
          " 次在此视图。",
        box
      );
    const count = Number(el("budget").value);
    list.slice(0, count).forEach((s) => card(box, s));
    if (list.length > count) group(box, "超出本次阅读预算", list.slice(count), true);
    if (discovery) group(box, "正式跟踪日报全名单", data.daily, true);
    group(box, "全部新升优先复核", data.upgrades, true);
  }
  function evidenceRow(parent, label, value) {
    node("dt", label, parent);
    node("dd", show(value), parent);
  }
  function detail() {
    const box = el("security");
    box.replaceChildren();
    if (!symbol) {
      node("h2", "公司判断", box);
      node("p", data.session ? "选择股票或按代码查本时段覆盖、入榜或待补原因。" : "选择名单中的公司，或输入代码查询整个候选池。", box);
      return;
    }
    const r = data.bySymbol.get(symbol);
    node("h2", symbol + (r ? " · " + r.name : ""), box);
    if (data.session) {
      const u = Object.hasOwn(data.universe, symbol) ? data.universe[symbol] : null;
      if (u) node("p", (sessionOrigins[u.origin] || "历史身份待核验") + " · " +
        [...new Set([u.coverage, u.admission].filter(Boolean).map(sessionReason))].join(" · "), box);
      else node("p", "本时段归档没有此代码的证据，不能据此判断是否符合策略。", box);
      const clue = data.leads.find((c) => c.symbol === symbol);
      if (clue) node("p", "相对 QQQ " + (Number.isFinite(clue.excess) ? (clue.excess * 100).toFixed(2) + "%" : "待核验") +
        " · 两窗成交额 " + show(clue.dollars) + " 美元 · 首见截止 " + show(clue.firstCutoff) + " · " + show(clue.reason), box);
      if (!r) return;
    }
    if (!r) {
      const x = data.exclusions.find((e) => e.symbol === symbol);
      node(
        "p",
        x
          ? "当期预筛排除 · " + x.stage + " · " + x.reason
          : data.completeUniverse
          ? "此代码不在当期归档的发现池。"
          : "归档缺少完整发现池，原因待核验。",
        box
      );
      if (x?.reason === "DOLLAR_VOLUME_BELOW_MIN")
        node(
          "p",
          "当期美元成交额 " +
            show(x.volume) +
            "，最低要求 " +
            show(data.prefilter.min_dollar_volume) +
            " 美元。",
          box
        );
      if (x?.reason === "PRICE_BELOW_MIN")
        node(
          "p",
          "当期股价 " + show(x.price) + "，最低要求 " + show(data.prefilter.min_price) + " 美元。",
          box
        );
      if (x?.reason === "SEC_MAPPING_MISSING") node("p", "当期缺少可用的 SEC 公司映射。", box);
      if (x?.reason === "ALPACA_ACTIVE_ASSET_MISSING") node("p", "当期有效可交易资产表中缺少该代码。", box);
      return;
    }
    node("p", r.judgment, box);
    const i = data.daily.indexOf(symbol);
    if (!data.session) node(
      "p",
      (i < 0 ? "日报外" : "日报 " + (i + 1) + "/" + data.daily.length) +
        " · 全池 #" +
        r.rank +
        " · " +
        (reasons[r.reason] || "路径待核验"),
      box
    );
    const change = r.change,
      dl = node("dl", undefined, box);
    const componentName = (k) => parts[k] || k;
    const delta = (k, v) => componentName(k) + " " + show(v[0]) + " → " + show(v[1]);
    const operating = Object.entries(change.parts || {}).filter(([k]) => k !== "valuation_context");
    evidenceRow(
      dl,
      "经营 · 财报 " + show(r.filingDate),
      change.comparable
        ? (operating.length ? operating.map(([k, v]) => delta(k, v)).join("，") : "经营分项未变") +
            (change.newFiling ? " · 新定期申报" : "") +
            (change.financialEvidence ? " · 财务输入摘要已变" : "") +
            (change.coverage ? " · 财务覆盖已变" : "") +
            (!change.filingComparable ? " · 申报对比待核验" : "")
        : "缺少同证券、相邻期间的比较依据"
    );
    evidenceRow(
      dl,
      "估值 · " + (data.session ? data.session.feed.toUpperCase() + " " + show(r.quoteAt) : "SIP " + show(r.marketDate)),
      (change.comparable
        ? (change.parts.valuation_context
            ? delta("valuation_context", change.parts.valuation_context)
            : "估值分项未变") + " · "
        : "") +
        (data.session ? "时段中间价 " + show(r.quote) : "收盘 " + show(r.close)) +
        "，调整口径市盈率 " +
        show(r.pe === null ? null : r.pe?.toFixed(2)) +
        " 倍"
    );
    evidenceRow(dl, "入场 · " + show(r.marketDate), change.comparable ? change.entry.join(" → ") : r.entry);
    if (change.comparable) {
      evidenceRow(
        dl,
        "综合判断 · 自 " + change.from,
        "质量 " +
          change.grade.join(" → ") +
          "，置信度 " +
          change.confidence.join(" → ") +
          "，行动 " +
          change.action.join(" → ")
      );
      if (
        Object.keys(change.parts).length === 1 &&
        change.parts.valuation_context &&
        change.filingComparable &&
        !change.newFiling
      )
        node("p", "同次申报中只有估值分项变化。价格与比较基准各自的影响须有独立输入才能归因。", box);
    }
    evidenceRow(dl, "证据缺口 / 风险", [...r.coverageGaps, ...r.risks].join(" · ") || "归档无已标记项");
    evidenceRow(dl, "确认或失效条件", r.trigger);
    node(
      "p",
      "经营判断在新申报、财务输入修订或证据缺失时重读。估值判断在价格或盈利口径改变时重算。" +
        (data.session ? "时段入场判断以当次证据为准，正式收盘状态另查。" : "入场判断按下一次正式收盘门检复核。"),
      box
    );
    for (const gate of r.actionBlockers)
      node("p", gate.label + " · " + show(gate.observed) + "，要求 " + gate.target, box);
    for (const gate of r.blockers) {
      if (gate.key === "market_regime" && r.marketLegs.length) continue;
      node(
        "p",
        gate.label +
          " · " +
          (statusLabels[gate.status] || gate.status) +
          " · " +
          show(gate.observed) +
          "，要求 " +
          gate.target,
        box
      );
    }
    if (r.marketLegs.length) {
      node("h3", "防御行情须同时满足", box);
      for (const g of r.marketLegs)
        node(
          "p",
          (g.metric === "return_20d" ? "20 日收益" : "60 日相对 QQQ 收益") +
            " · " +
            (Number.isFinite(g.observed) ? (100 * g.observed).toFixed(3) + "%" : "待核验") +
            "，要求 " +
            g.target +
            " · " +
            statusLabels[g.status] +
            " · " +
            show(g.date),
          box
        );
    }
    const audit = node("dl", undefined, section(box, "证据与快照"));
    evidenceRow(audit, "定期申报 accession", r.filing);
    evidenceRow(audit, "经营证据", r.qualityEvidence.join(" · ") || null);
    evidenceRow(
      audit,
      "经营分项",
      Object.entries(r.operating)
        .map(([k, v]) => componentName(k) + " " + show(v))
        .join("，") || null
    );
    evidenceRow(audit, "估值口径", r.valuationBasis);
    evidenceRow(audit, "证券 CIK / 策略", show(r.cik) + " / " + data.policy.map(show).join(" · "));
    if (data.session) evidenceRow(audit, "股份身份", r.securityId);
    evidenceRow(audit, "复核快照身份 SHA-256", data.digest);
    evidenceRow(audit, data.session ? "时段 manifest SHA-256" : "正式 manifest SHA-256", data.manifestDigest);
    evidenceRow(audit, "当期全池决策 SHA-256", data.decisionsDigest);
    if (data.detailSymbols.includes(symbol))
      link(
        "当期原始个股详报",
        archivePath() + "detailed/" + encodeURIComponent(symbol) + ".html",
        box
      );
    if (r.cik && (!data.session || r.securityId)) noteForm(box, r);
    else node("p", "缺少可核实的证券身份，无法建立跨期个人记录。", box);
  }
  function saveNote(fields) {
    const n = {
      ...fields,
      version: 1,
      id:
        globalThis.crypto?.randomUUID?.() ||
        Date.now().toString(36) + "-" + Math.random().toString(36).slice(2),
      at: new Date().toISOString(),
      day: data.day,
      digest: data.digest,
    };
    if (data.session)
      n.session = { phase: data.session.phase, feed: data.session.feed, clockMode: data.session.clockMode,
        cutoff: data.session.cutoff, securityId: fields.session?.securityId };
    if (!validNote(n)) {
      message("日期或证券身份无法核验。");
      return null;
    }
    write("note/" + n.id, JSON.stringify(n));
    return n;
  }
  function noteForm(box, r) {
    const previous = viewNotes(events(), data).find((n) => n.symbol === r.symbol && identityMatches(n, r));
    const form = node("form", undefined, box);
    const field = node("fieldset", undefined, form);
    node("legend", previous ? "更新我的判断" : "记录判断或加入自选", field);
    function select(labelName, options, value) {
      const label = node("label", labelName + " ", field);
      label.className = "field";
      const input = node("select", undefined, label);
      for (const [k, v] of Object.entries(options)) {
        const o = node("option", v, input);
        o.value = k;
      }
      input.value = value;
      return input;
    }
    const choice = select("本次结论", choices, previous?.choice || "wait");
    const trigger = select("下次再看", triggers, previous?.trigger || "filing");
    const inputs = {};
    for (const [k, title] of Object.entries({
      conclusion: "简短结论",
      support: "支持证据",
      source: "证据来源（如申报编号或报告段落）",
      invalidate: "推翻判断的条件",
    })) {
      const label = node("label", title, field);
      label.className = "field";
      inputs[k] = node("textarea", undefined, label);
      inputs[k].name = k;
      inputs[k].maxLength = 3000;
      inputs[k].value = previous?.[k] || "";
    }
    const save = node("button", "保存本期记录", field);
    save.type = "submit";
    if (previous)
      node(
        "p",
        "上次记录 " + previous.day + " · " + choices[previous.choice] + " · " + triggers[previous.trigger],
        field
      );
    form.onsubmit = async (e) => {
      e.preventDefault();
      const n = {
        symbol: r.symbol,
        cik: r.cik,
        choice: choice.value,
        trigger: trigger.value,
        ...(data.session ? { session: { securityId: r.securityId } } : {}),
      };
      for (const k of textFields) n[k] = inputs[k].value.trim();
      if (["deep_dive", "wait", "reject"].includes(n.choice) && textFields.some((k) => !n[k])) {
        message("请填写结论、支持证据、来源和失效条件。仅添加自选或确认本期已读可直接保存。");
        return;
      }
      const record = saveNote(n);
      if (!record) return;
      await refresh();
      message(
        saved
          ? "已保存 " + record.symbol + " 在 " + record.day + " 的个人记录。"
          : "已保留在当前页内，请导出备份。"
      );
    };
  }
  function personal(box) {
    node("p", "每家公司按最后一次复核及当时的证券身份跟踪。已读且条件未变时保留在自选中。", box);
    if (data.session)
      node("p", "此处追踪同一时段、行情源和时钟模式。提醒只比较所保存与当前的两份快照，不推断中间何时触发。正式收盘提醒独立。", box);
    const market = assessments.filter(
      (a) =>
        a.notices.size && data.bySymbol.get(a.note.symbol)?.blockers.some((g) => g.key === "market_regime")
    );
    if (market.length > 1) {
      const shared = section(box, "共同的防御行情条件（" + market.length + " 家）");
      for (const a of market) card(shared, a.note.symbol);
    }
    for (const a of assessments) {
      const { note, notices, issue } = a;
      const d = section(
        box,
        note.symbol +
          " · " +
          (notices.size
            ? "条件已触发"
            : issue.length
            ? "待核验"
            : note.digest === data.digest
            ? "本期已复核"
            : "等待中")
      );
      if (notices.size || issue.length) d.open = true;
      node(
        "p",
        "上次复核 " +
          (note.session ? note.session.cutoff : note.day) +
          " · CIK " +
          note.cik +
          " · " +
          choices[note.choice] +
          " · " +
          triggers[note.trigger],
        d
      );
      for (const [what, when] of notices) node("p", when + " · " + what, d);
      if (issue.length) node("p", issue.join("，"), d);
      if (note.conclusion) node("p", note.conclusion, d);
      if (note.support) node("p", "依据 " + note.support + " · 来源 " + note.source, d);
      if (note.invalidate) node("p", "失效条件 " + note.invalidate, d);
      if (identityMatches(note, data.bySymbol.get(note.symbol)))
        button("查看本期 " + note.symbol, () => choose(note.symbol), d);
      button(
        "停止跟踪，保留记录",
        async () => {
          if (!saveNote({ ...note, choice: "archive" })) return;
          await refreshAssessments();
          message(
            saved
              ? "已停止跟踪 " + note.symbol + "（CIK " + note.cik + "）。"
              : "已在当前页停止跟踪，请导出备份。"
          );
        },
        d
      );
      if (note.session ? sessions.has(note.digest) : days.has(note.day))
        link(
          " 打开上次快照",
          reviewPath(note) + "&symbol=" + encodeURIComponent(note.symbol),
          d
        );
    }
    if (!assessments.length)
      node("p", "截至本期没有跟踪中的证券。打开任一覆盖股票，选择“加入自选”即可开始跟踪。", box);
    const historyRows = events()
      .filter((n) => n.day <= data.day && (!data.session || !n.session ||
        Date.parse(n.session.cutoff) <= Date.parse(data.session.cutoff)))
      .sort((a, b) => b.day.localeCompare(a.day) || b.at.localeCompare(a.at));
    const historyBox = section(box, "截至本期的记录历史（" + historyRows.length + "）");
    for (const n of historyRows) {
      const line = node(
        "p",
        (n.session ? n.session.cutoff + " · " + sessionLabels[n.session.phase] + " " + n.session.feed.toUpperCase() : n.day + " · 正式") +
          " · " +
          n.symbol +
          " · CIK " +
          n.cik +
          " · " +
          choices[n.choice] +
          " · " +
          (n.conclusion || "已读") +
          " · " +
          n.at,
        historyBox
      );
      if (n.session ? sessions.has(n.digest) : days.has(n.day))
        link(" 打开记录所引用的快照", reviewPath(n) + "&symbol=" + encodeURIComponent(n.symbol), line);
    }
    const backup = section(box, "备份与恢复个人记录");
    node(
      "p",
      "备份含本机全部日期的个人笔记和阅读预算。导入按记录 ID 合并，移动或分享公开报告时请单独保管。",
      backup
    );
    button(
      "导出 JSON",
      () => {
        const blob = new Blob(
          [JSON.stringify({ version: 1, budget: Number(el("budget").value), events: events() }, null, 2)],
          { type: "application/json" }
        );
        const url = URL.createObjectURL(blob),
          a = node("a");
        a.href = url;
        a.download = "scanner-personal-review.json";
        a.click();
        setTimeout(() => URL.revokeObjectURL(url), 1000);
      },
      backup
    );
    const label = node("label", " 导入 JSON ", backup),
      input = node("input", undefined, label);
    input.type = "file";
    input.accept = ".json,application/json";
    input.onchange = async () => {
      try {
        const file = input.files[0];
        if (!file || file.size > 16 * 1024 * 1024) throw new Error("请选择 16 MB 以内的备份文件");
        const source = JSON.parse(await file.text());
        if (
          source.version !== 1 ||
          !Array.isArray(source.events) ||
          !source.events.every(validNote) ||
          !Number.isInteger(source.budget) ||
          source.budget < 1 ||
          source.budget > 100
        )
          throw new Error("备份字段无效");
        const seen = new Map(events().map((n) => [n.id, n]));
        const keys = [
          "version",
          "id",
          "at",
          "day",
          "digest",
          "symbol",
          "cik",
          "choice",
          "trigger",
          ...textFields,
        ];
        const add = [];
        for (const n of source.events) {
          const prior = seen.get(n.id);
          if (prior && (keys.some((k) => prior[k] !== n[k]) ||
            ["phase", "feed", "clockMode", "cutoff", "securityId"].some((k) => prior.session?.[k] !== n.session?.[k])))
            throw new Error("同一记录 ID 的内容冲突");
          if (!prior) {
            seen.set(n.id, n);
            add.push(n);
          }
        }
        for (const n of add) write("note/" + n.id, JSON.stringify(n));
        write("budget", String(source.budget));
        el("budget").value = source.budget;
        await refreshAssessments();
        message("已合并 " + add.length + " 条新记录。" + (saved ? "" : "浏览器限制保存，请重新导出。"));
      } catch (e) {
        message("导入失败 · " + e.message);
      }
    };
  }
  function scenarios(box) {
    node("p", "阅读预算和自选只决定先读什么。下列比较使用本期归档的全池决策。", box);
    const dl = node("dl", undefined, box);
    evidenceRow(
      dl,
      "候选准入 · SIP 全市场",
      "最低价 " +
        show(data.prefilter.min_price) +
        " 美元，最低美元成交额 " +
        show(data.prefilter.min_dollar_volume) +
        "。来自当期候选池清单。"
    );
    evidenceRow(
      dl,
      "专题筛选 · Momentum",
      "momentum_min_return_20d 作用于专题，按所属 channel_profiles 使用。历史快照未保存的通道阈值应查当期配置。"
    );
    if (data.momentumByChannel)
      evidenceRow(
        dl,
        "当期各通道最低 20 日收益",
        Object.entries(data.momentumByChannel)
          .map(([k, v]) => k + " " + (Number.isFinite(v) ? (v * 100).toFixed(1) + "%" : "待核验"))
          .join("，")
      );
    evidenceRow(dl, "Company Quality · 财务与估值", "查看公司判断中的分项、置信度、日期和证据缺口。");
    evidenceRow(
      dl,
      "Entry · 价格与大盘",
      "查看当期门检的观察值、阈值及状态；防御行情有两项同时成立的额外条件。"
    );
    evidenceRow(
      dl,
      "日报名额 · 留存与排序",
      "先保留仍优先或可宽限的上期成员，再给本期优先候选分配剩余名额。"
    );
    node("h3", "财报窗口风险的排序扣分", box);
    if (!data.scenarios.length) node("p", "本期不能完整重现原排序和原名单，比较待核验。", box);
    else {
      const label = node("label", "比较扣分（联合得分单位） ", box),
        pick = node("select", undefined, label);
      for (const [i, s] of data.scenarios.entries()) {
        const o = node("option", String(s.penalty) + (i === 0 ? " · 生产基线" : ""), pick);
        o.value = i;
      }
      const panel = node("div", undefined, box);
      const update = () => {
        const s = data.scenarios[Number(pick.value)];
        panel.replaceChildren();
        node("p", "全池 " + s.pool + " 只 · 全池名次变化 " + s.rankChanged + " 只 · 名额 " + s.cap, panel);
        node("p", "换入 " + names(s.added) + "；换出 " + names(s.removed), panel);
        node(
          "p",
          "若仅优先且就绪占位，其余留现金，基线空位 " +
            s.cashBefore +
            "/" +
            s.cap +
            "，候选 " +
            s.cashAfter +
            "/" +
            s.cap +
            "。",
          panel
        );
        if (!data.capRecorded) node("small", "旧档按日报、周报中较长的实际名单设定本次比较名额。", panel);
        node("p", "原名单 " + names(s.before), panel);
        node("p", "候选名单 " + names(s.after), panel);
        node(
          "small",
          "只调整同一行动层内的排序。这里比较当期名额影响。收益评价需要单独的价格标签与成本。",
          panel
        );
      };
      pick.onchange = update;
      update();
    }
    if (data.day > "2026-11-06") {
      const s = section(box, "已冻结的三个策略实验 · 2016–2026");
      node(
        "p",
        "相同 118 个月度评价日、Top-15 等槽位；就绪且优先才占位，空位现金，单边成本 15bp。生产基线 60 日净收益 3.096%，120 日 6.340%。",
        s
      );
      node(
        "p",
        "A 放宽强趋势回踩（Entry），60 日 3.000%，120 日 6.638%。2017-12-29 换入 IPGP、OLED、SSD，换出 GOOG、ON、QLYS。",
        s
      );
      node("p", "B 限制过度延伸（Entry），60 日 1.893%，120 日 3.949%。平均部署由 88.76% 降至 72.26%。", s);
      node("p", "C 现金流与增长排序（同层名额），60 日 3.100%，120 日 6.216%。三者均未通过收益推广标准。", s);
      node(
        "small",
        "证据文件 docs/value_pullback_optimization_20261106/ 下的 report.md、casebook.csv、summary_by_horizon.csv。早期使用近似候选池。",
        s
      );
    }
  }
  async function refreshAssessments() {
    const item = data;
    if (!item) return;
    const n = ++assessmentRequest;
    const activeNotes = viewNotes(events(), item).filter((note) => note.choice !== "archive");
    const assess = item.session ? assessSessionNote : assessNote;
    const results = await Promise.all(activeNotes.map((note) => assess(note, item, load)));
    if (n !== assessmentRequest || item !== data) return;
    assessments = results;
    render();
  }
  async function refresh() {
    const n = ++request,
      selected = el("day").value,
      item = await load(selected);
    if (n !== request) return;
    if (!item) {
      data = null;
      el("list").replaceChildren();
      el("security").replaceChildren();
      el("alerts").replaceChildren();
      el("source-links").replaceChildren();
      el("view-title").textContent = "无法读取 " + (selected || session);
      message("请在上方选择本机已导出的交易日，或检查 reports 目录是否完整。");
      return;
    }
    if (item.session) {
      const candidate = [...sessions.entries()].filter(([, s]) => sameStream(s, item.session) &&
        s.configDigest === item.session.configDigest && Date.parse(s.cutoff) < Date.parse(item.session.cutoff))
        .sort(([, a], [, b]) => Date.parse(b.cutoff) - Date.parse(a.cutoff))[0];
      const previous = candidate ? await load(candidate[0]) : null;
      if (n !== request) return;
      item.previousSnapshot = comparableSessions(previous, item) ? previous : null;
      for (const r of item.records) {
        r.change = sessionChange(item.previousSnapshot?.bySymbol.get(r.symbol), r, item.previousSnapshot?.session.cutoff);
      }
    }
    data = item;
    assessments = [];
    message("");
    urlState();
    const links = el("source-links");
    links.replaceChildren();
    link("原日报", archivePath() + "daily.html", links);
    if (!data.session || data.weeklyAvailable) {
      links.append(" · ");
      link("原周报", archivePath() + "weekly.html", links);
    }
    render();
    detail();
    await refreshAssessments();
  }
  el("budget").onchange = () => {
    const v = Number(el("budget").value);
    if (!Number.isInteger(v) || v < 1 || v > 100) {
      el("budget").value = Number(read("budget")) || 5;
      message("阅读预算须为 1–100 的整数。");
      return;
    }
    write("budget", String(v));
    render();
  };
  el("day").onchange = refresh;
  el("search").onsubmit = (e) => {
    e.preventDefault();
    if (data) choose(el("symbol").value.trim().toUpperCase());
  };
  document.querySelectorAll("[data-mode]").forEach((b) => (b.onclick = () => setMode(b.dataset.mode)));
  window.addEventListener("storage", (e) => {
    if (!e.key || e.key === ns + "budget") syncBudget();
    if (!e.key || e.key === ns + "budget" || e.key.startsWith(ns + "note/")) refreshAssessments();
  });
  refresh();
}
