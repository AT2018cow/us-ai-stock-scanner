"""Choose the homepage's session report using the same calendar as capture."""

from dataclasses import dataclass
from datetime import date, datetime, timedelta
from html import escape

from ..market_calendar import NYSE_TZ
from ..session_calendar import Phase, Venue, session_clock, trading_windows
from .session_review import PHASE_LABELS


@dataclass(frozen=True)
class SessionHomeReport:
    phase: str
    trade_date: date
    cutoff: datetime
    readable: datetime
    report_href: str
    review_digest: str | None

    def link(self) -> str:
        review = (f' <a href="review.html?snapshot={self.review_digest}&amp;mode=discovery">时段发现</a>'
                  if self.review_digest else "")
        return (f'<p>最近可读 · {self.trade_date} {PHASE_LABELS[self.phase]} · '
                f'行情截止 {_eastern(self.cutoff)} · 核验可读 {_eastern(self.readable)}</p>'
                f'<a href="{escape(self.report_href, quote=True)}">阅读时段报告</a>{review}')


def _eastern(stamp: datetime) -> str:
    return stamp.astimezone(NYSE_TZ).strftime("%m-%d %H:%M ET")


def _card(at: datetime, venue: Venue, reports: list[SessionHomeReport], delay: timedelta, refresh: timedelta) -> str:
    window = session_clock(at, venue).window
    recent = max((report for report in reports if report.readable <= at), key=lambda r: r.cutoff, default=None)
    if window is None or window.phase == Phase.MAINTENANCE:
        title = "行情维护时段" if window else "当前无该行情源的交易窗口"
        status = "正式收盘报告见下方。"
    else:
        title = f"当前时段 · {PHASE_LABELS[window.phase]}"
        current = recent and recent.trade_date == window.trade_date and recent.phase == window.phase
        if current:
            due = _next_due(window, recent.cutoff, delay, refresh)
            status = ("已更新" if at < due else "已有本时段报告，等待更新") + "。"
        else:
            first = window.start + timedelta(minutes=5) + delay
            second = first + timedelta(minutes=5)
            if at < first:
                status = f"等待首个五分钟窗，预计 {_eastern(first)} 后可采集。"
            elif at < second:
                status = f"等待第二个五分钟窗，预计 {_eastern(second)} 后可采集。"
            else:
                status = "首两个窗口已到计划取数时间，等待可核验的时段报告。"
    link = recent.link() if recent else "<p>暂无经过发布核验的时段报告。</p>"
    return f"<h2>{title}</h2><p>{status}</p>{link}"


def _next_due(window, cutoff: datetime, delay: timedelta, refresh: timedelta) -> datetime:
    periods = (cutoff - window.start) // refresh
    next_cutoff = window.start + (periods + 1) * refresh
    return min(window.end, next_cutoff) + delay


def render_session_home(reports: list[SessionHomeReport], *, exported_at: datetime, feed: str,
                        delay_minutes: int, refresh_minutes: int) -> str:
    venue = Venue.BOATS if feed == "boats" else Venue.NYSE_ARCA
    delay = timedelta(minutes=delay_minutes)
    refresh = timedelta(minutes=refresh_minutes)
    # Precompute status changes from the exchange calendar. The static site
    # can show the current window even between exports, without network access.
    expires = exported_at + timedelta(days=7)
    day = exported_at.astimezone(NYSE_TZ).date()
    changes = {exported_at}
    for offset in range(9):
        for w in trading_windows(day + timedelta(days=offset), venue):
            changes.update((w.start, w.end, w.start + delay + timedelta(minutes=5),
                            w.start + delay + timedelta(minutes=10)))
    for report in reports:
        changes.add(report.readable)
        window = session_clock(report.cutoff - timedelta(microseconds=1), venue).window
        if window is not None:
            changes.add(_next_due(window, report.cutoff, delay, refresh))
    initial = _card(exported_at, venue, reports, delay, refresh)
    templates = []
    previous = initial
    for at in sorted(t for t in changes if exported_at < t < expires):
        card = _card(at, venue, reports, delay, refresh)
        if card != previous:
            templates.append((at, card))
        previous = card
    last = max(reports, key=lambda r: r.cutoff, default=None)
    templates.append((expires, "<h2>时段状态待更新</h2><p>此副本的交易时段日历已过期。</p>"
                      + (last.link() if last else "")))
    timed = "".join(f'<template data-session-at="{at.isoformat()}">{card}</template>'
                    for at, card in [(exported_at, initial), *templates])
    return (f'<section class="latest" aria-label="{escape(feed.upper())} 时段报告推荐">'
            f'<div id="session-home">{initial}</div>'
            f'<p>{escape(feed.upper())} · 报告更新至导出时（{_eastern(exported_at)}）</p>'
            '<noscript><p>交易时段状态显示为导出时的状态。</p></noscript></section>'
            + timed + """<script>
(() => {
    const panel = document.getElementById('session-home');
    const states = Array.from(document.querySelectorAll('template[data-session-at]'),
        item => ({at: Date.parse(item.dataset.sessionAt), item}));
    let active = states[0];
    function refreshSession() {
        const now = Date.now();
        let current = states[0];
        for (const state of states) {
            if (state.at > now) break;
            current = state;
        }
        if (current !== active) {
            panel.replaceChildren(current.item.content.cloneNode(true));
            active = current;
        }
    }
    refreshSession();
    window.addEventListener('pageshow', refreshSession);
    document.addEventListener('visibilitychange', refreshSession);
    setInterval(refreshSession, 30000);
})();
</script>""")
