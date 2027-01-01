"""List positions in a single archived daily report. No selection policy here."""
import logging
import re
from copy import deepcopy

from ..decision.view_model import build_snapshot_view_model
from .revisions import COMPATIBLE_RENDERER_REVISIONS


def sections(doc):
    """Read both native folds and earlier headings with adjacent content."""
    for node in doc.find_all(["details", "h2"], recursive=False):
        if node.name == "details":
            if node.summary:
                yield node.summary.get_text(strip=True), node
            continue
        title = node.get_text(strip=True)
        if not title.startswith(("Growth Compounder", "Secondary Radar", "Short Research",
                                 "Downside Research", "Topic Screens")):
            continue
        fold = doc.new_tag("details")
        fold.append(doc.new_tag("summary", string=title))
        for sibling in node.find_next_siblings():
            if sibling.name == "h2" or (sibling.name == "p" and sibling.find("a", id=True)):
                break
            fold.append(sibling.extract())
        yield title, fold


def archived_group(fold, decisions, growth):
    """Read only the group's lead labels, never the order of linked files."""
    title = fold.summary.get_text(strip=True)
    counts = re.findall(r"\((\d+)(?: names)?\)", title)
    if not counts:
        return None
    symbols = []
    for heading in fold.select("li > strong:first-child, li > p > strong:first-child"):
        match = re.fullmatch(r"(?:Offense )?#\d+ (\S+)", heading.get_text(strip=True))
        if not match:
            continue
        symbol = match[1]
        link = heading.find_parent("li").find(attrs={"data-report-ref": True})
        if link and link["data-report-ref"] != symbol:
            return None
        if symbol not in decisions or symbol in symbols:
            return None
        symbols.append(symbol)
    if len(symbols) != int(counts[-1]) or len(symbols) > (10 if growth else 5):
        return None
    return symbols


def secondary_empty(fold):
    """Require explicit empty evidence or a fully accounted-for Radar count."""
    # Only strip the known heading and empty anchor wrapper. Any unexplained
    # sibling (including plain prose) must survive in the original fold.
    children = [node for node in fold.contents
                if node is not fold.summary and node.get_text(strip=True)
                and not (node.name == "h2" and node.get_text(strip=True) == "Secondary Radar (Off-List Watch)")]
    if len(children) != 1:
        return False
    group = children[0]
    count = re.fullmatch(r"Secondary Radar\s*\((\d+)\)", fold.summary.get_text(strip=True))
    if group.name == "ul":
        return ((not count or int(count[1]) == 0)
                and group.get_text(strip=True) == "No off-list radar names for this snapshot."
                and not fold.select_one("[data-report-ref]"))
    if not count or group.name != "details" or not group.summary or group.find("details"):
        return False
    match = re.fullmatch(r"Cap-Omitted Priority Review\s*\([^)]*:\s*(\d+) names\)",
                         group.summary.get_text(strip=True))
    if not match or int(match[1]) != int(count[1]):
        return False
    return len(group.select("[data-report-ref]")) == len(fold.select("[data-report-ref]")) == int(count[1])


def daily_lists(current, screen, original, decisions):
    outside = [d.symbol for d in sorted(current.decisions, key=lambda d: (d.priority, d.symbol))
               if d.action_state.value == "PRIORITY_REVIEW" and d.symbol not in current.daily]
    lists = {"Action List": current.daily, "Off-List Priority": outside, "Momentum Watch": screen.watch}
    groups, extras, downside = {}, [], []
    status = ""
    for title, fold in sections(original):
        if title.startswith(("Downside Research", "Short Research")):
            status = title.partition("·")[2].strip()
            downside.extend(n for n in fold.contents if n is not fold.summary)
        elif title.startswith("Topic Screens"):
            extras.append(fold)
        elif title.startswith(("Growth Leaders", "Growth Compounder")):
            groups["Growth Leaders"] = fold
        elif title.startswith("Secondary Radar"):
            secondary = next((n for n in fold.find_all("details") if n.summary and
                              n.summary.get_text(strip=True).startswith("Secondary Watch")), None)
            if secondary:
                groups["Secondary Watch"] = secondary
            elif secondary_empty(fold):
                lists["Secondary Watch"] = []
            else:
                fold.summary.append(" · Membership unverified")
                extras.append(fold)
    if not downside and (attachment := original.select_one("details.inline-csv")):
        downside.append(attachment)

    verified = set()
    if groups:
        model = build_snapshot_view_model([decisions[s] for s in current.daily], current.decisions)
        expected = {"Growth Leaders": model.growth_compounder_offense_cards,
                    "Secondary Watch": model.secondary_b_ready_cards}
        for name, fold in groups.items():
            symbols = archived_group(fold, decisions, name == "Growth Leaders")
            if symbols is None:
                fold.summary.append(" · Membership unverified")
                extras.append(fold)
                continue
            lists[name] = symbols
            if symbols != [c.symbol for c in expected[name]]:
                logging.getLogger(__name__).warning("%s %s differs from current order", current.day, name)
            elif current.manifest.get("report_renderer_revision") in COMPATIBLE_RENDERER_REVISIONS:
                verified.add(name)
    return lists, verified, extras, status, downside


def take_reports(*documents):
    """Collect only inline reports authorized by the two validated source lists."""
    reports = {}
    for doc in documents:
        for node in doc.select("details.inline-report"):
            symbol = node.summary.get_text().removeprefix("Full Report · ")
            marker = doc.new_tag("span")
            marker["data-report-ref"] = symbol
            node.replace_with(marker)
            reports.setdefault(symbol, node)
    return reports


def restore_extra_reports(nodes, reports, placed):
    """Retain evidence linked only from a topic, downside or legacy section."""
    for node in nodes:
        if not hasattr(node, "select"):
            continue
        for marker in node.select("[data-report-ref]"):
            symbol = marker["data-report-ref"]
            if symbol not in placed:
                marker.replace_with(deepcopy(reports[symbol]))
                placed.add(symbol)
            else:
                marker.decompose()
