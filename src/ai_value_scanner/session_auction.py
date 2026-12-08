"""Recover listing-venue auction prints from the same frozen SIP archive."""

from datetime import date, timedelta

from .market_calendar import session_close_utc, session_open_utc
from .session_discovery import WINDOW
from .session_replay import _time
from .swing.setups import number

# NYSE Daily TAQ Client Specification v4.0, Appendix F. Use listing venue
# AND tape; the Nasdaq participant on Tape A/B is not a Nasdaq listing.
_SIP_LISTINGS = {"NYSE": ("N", "A"), "NASDAQ": ("Q", "C"),
                 "AMEX": ("A", "B"), "ARCA": ("P", "B"), "BATS": ("Z", "B")}
_PRINT_KIND = {"regular": ("O", "opening_trade"), "post_market": ("6", "closing_trade")}


def auction_prints(archive: dict, market: dict, securities: dict, names, *, include_benchmark: bool = False) -> dict[str, dict]:
    """Fail closed on missing/ambiguous prints; an official value code is not a fill."""
    history = archive["history"]
    phase = market["phase"]
    if (market["feed"] != "sip" or phase not in _PRINT_KIND
            or history.get("sampling_mode") == "fixed_clock_anchor_and_tail"):
        return {}
    day = date.fromisoformat(market["trade_date"])
    anchor = session_open_utc(day) if phase == "regular" else session_close_utc(day)
    if _time(history["start"]) != anchor:
        return {}
    cutoff, available = _time(market["cutoff_utc"]), _time(market["available_at_utc"])
    limit = cutoff if phase == "regular" else min(cutoff, anchor + WINDOW)
    condition, kind = _PRINT_KIND[phase]
    compatible_conditions = ("@", " ", "X", condition)
    captured = market["mode"] == "recorded_capture"
    receipts = {_time(item["start"]): item["received_by_symbol"] for item in history.get("capture_slices", ())}
    delay = timedelta(seconds=market["modeled_delay_seconds"]) if not captured else None
    quotes = {row["symbol"]: row["current_quote"] for row in market["rows"]}
    prints = {}
    for name in names:
        security = securities.get(name, {})
        is_benchmark = include_benchmark and name == "QQQ"
        location = _SIP_LISTINGS.get("NASDAQ" if is_benchmark else security.get("exchange"))
        bound = is_benchmark or bool(security.get("security_id")
                                    and security["security_id"] == history.get("security_ids", {}).get(name))
        if location is None or not bound or not quotes.get(name):
            continue
        quoted_at = _time(quotes[name]["event_at_utc"])
        matched = []
        for row in archive["trades"].get(name, ()):
            conditions = row.get("c")
            if ((row.get("x"), row.get("z")) != location or not isinstance(conditions, list)
                    or condition not in conditions or any(code not in compatible_conditions for code in conditions)):
                continue
            event = _time(row["t"])
            if not (anchor <= event < limit and event <= quoted_at):
                continue
            try:
                price, size = number(row.get("p")), number(row.get("s"))
            except (ValueError, TypeError, OverflowError):
                continue
            if row.get("i") is None:
                continue
            if captured:
                slot = event.replace(minute=event.minute // 5 * 5, second=0, microsecond=0)
                stamp = receipts.get(slot, {}).get(name)
                if stamp is None:
                    continue
                known = _time(stamp)
            else:
                known = event + delay
            if event <= known <= available:
                matched.append((event, str(row["t"]), str(row["i"]), known, price, size, conditions))
        if not matched or len({item[4] for item in matched}) != 1:
            continue
        _, vendor_time, tid, known, price, size, conditions = min(matched)
        prints[name] = {"feed": "sip", "source": "Alpaca SIP listing-venue transaction", "kind": kind,
                        "event_at_utc": vendor_time, "available_at_utc": known.isoformat(), "price": price,
                        "size": size, "venue": location[0], "tape": location[1], "trade_id": tid,
                        "conditions": conditions, "availability_basis": market["mode"]}
    return prints
