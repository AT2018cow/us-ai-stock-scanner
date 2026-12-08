"""Bind reviewed corporate-action terms to exact, immutable settlement inputs."""

from collections import defaultdict
from datetime import date, datetime
from fractions import Fraction
from hashlib import sha256
import json
import re
from urllib.parse import urlsplit

from ..decision.discovery import TICKER_PATTERN
from ..market_calendar import NYSE_TZ
from ..session_replay import _time

REVIEW_VERSION = "session_corporate_action_review_v1"
BASIS = "issuer_gross_usd_before_withholding"
CASH_TERMINATION = "fixed_cash_merger_usd_gross"


def event_sha256(item: dict) -> str:
    return sha256(json.dumps(item, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False).encode()).hexdigest()


def _date(value: object) -> date:
    if not isinstance(value, str):
        raise ValueError("corporate-action review requires an ISO date")
    day = date.fromisoformat(value)
    if value != day.isoformat():
        raise ValueError("corporate-action review requires a canonical ISO date")
    return day


def _cusip(value: object) -> bool:
    return isinstance(value, str) and re.fullmatch(r"[A-Z0-9]{9}", value) is not None


def _source_ok(source: object, through: date) -> bool:
    if not isinstance(source, dict) or not isinstance(source.get("url"), str):
        return False
    link = urlsplit(source["url"])
    return bool(link.scheme == "https" and link.hostname and not link.username and not link.password
                and _date(source.get("published_date")) < through)


def action_process_span(evidence: dict, asof: datetime, *, required: bool = False) -> tuple[date, date] | None:
    value = evidence.get("corporate_action_process_date_span")
    if value is None and not required:
        return None
    if not isinstance(value, list) or len(value) != 2:
        raise ValueError("reviewed settlement requires a recorded corporate-action process-date range")
    first, last = map(_date, value)
    if first > last or last >= asof.astimezone(NYSE_TZ).date():
        raise ValueError("invalid corporate-action process-date range")
    return first, last


def _validate_terms(item: dict, review: dict, symbol: str, day: date) -> None:
    kind, raw = item["kind"], item["event"]
    if review.get("effect") == "same_symbol_one_for_one":
        old, new = raw.get("old_cusip"), raw.get("new_cusip")
        valid = (kind == "name_changes" and raw.get("old_symbol") == raw.get("new_symbol") == symbol
                 and _cusip(old) and _cusip(new) and old != new
                 and review.get("old_cusip") == old and review.get("new_cusip") == new
                 and review.get("exchange_ratio") == "1"
                 and (not raw.get("effective_date") or _date(raw["effective_date"]) == day))
    elif review.get("effect") == "acquirer_existing_common_unchanged":
        cusip = raw.get("acquirer_cusip")
        valid = (kind == "stock_mergers" and raw.get("acquirer_symbol") == symbol
                 and raw.get("acquiree_symbol") and raw["acquiree_symbol"] != symbol
                 and _cusip(cusip) and review.get("acquirer_cusip") == cusip
                 and review.get("acquiree_symbol") == raw["acquiree_symbol"]
                 and _date(raw.get("effective_date")) == day)
    elif review.get("effect") == "regular_cash_dividend_usd_gross":
        amount = review.get("usd_gross_per_share")
        cusip = raw.get("cusip")
        valid = (kind == "cash_dividends" and raw.get("symbol") == symbol and _cusip(cusip)
                 and review.get("cusip") == cusip and raw.get("special") is False
                 and raw.get("currency") in (None, "", "USD") and raw.get("sub_type") in (None, "")
                 and not raw.get("due_bill_on_date") and not raw.get("due_bill_off_date")
                 and _date(raw.get("ex_date")) == day
                 and _date(review.get("record_date")) == _date(raw.get("record_date"))
                 and _date(review.get("payable_date")) == _date(raw.get("payable_date"))
                 and isinstance(amount, str) and re.fullmatch(r"[0-9]{1,9}(?:\.[0-9]{1,9})?", amount)
                 and Fraction(amount) > 0)
    elif review.get("effect") == CASH_TERMINATION:
        cusip, amount = raw.get("acquiree_cusip"), review.get("usd_gross_per_share")
        raw_rate = raw.get("rate")
        valid = (kind == "cash_mergers" and raw.get("acquiree_symbol") == symbol
                 and raw.get("acquirer_symbol") != symbol and _cusip(cusip)
                 and review.get("acquiree_cusip") == cusip and review.get("cash_only") is True
                 and raw.get("currency") in (None, "", "USD") and not raw.get("stock_rate")
                 and _date(raw.get("effective_date")) == day
                 and isinstance(amount, str) and re.fullmatch(r"[0-9]{1,9}(?:\.[0-9]{1,9})?", amount)
                 and (type(raw_rate) in (float, int, str)) and Fraction(amount) > 0
                 and Fraction(str(raw_rate)) == Fraction(amount))
    else:
        valid = False
    if not valid:
        raise ValueError(f"unsupported or contradictory corporate-action terms for {symbol}")


def validate_action_review(
    raw: bytes, *, cohort_sha: str, execution_sha: str, evidence: dict, asof: datetime,
) -> tuple[dict[str, dict[str, dict]], tuple[date, date]]:
    document = json.loads(raw)
    if (not isinstance(document, dict) or document.get("contract") != REVIEW_VERSION
            or document.get("cohort_sha256") != cohort_sha or document.get("execution_sha256") != execution_sha
            or document.get("dividend_basis") != BASIS):
        raise ValueError("corporate-action review does not match the frozen cohort, execution or dividend basis")
    through = asof.astimezone(NYSE_TZ).date()
    span = action_process_span(evidence, asof, required=True)
    assert span is not None
    entries = document.get("reviews")
    if not isinstance(entries, list) or not entries:
        raise ValueError("corporate-action review is empty")
    if any(not isinstance(entry, dict) for entry in entries):
        raise ValueError("malformed corporate-action review entry")
    raw_actions = defaultdict(dict)
    for modes in evidence["actions"].values():
        for action_set in modes.values():
            for symbol, items in action_set.items():
                for item in items:
                    event = item.get("event")
                    if isinstance(event, dict) and isinstance(event.get("id"), str):
                        raw_actions[(symbol, event["id"])][event_sha256(item)] = item
    verified = defaultdict(dict)
    for entry in entries:
        symbol, event_id = entry.get("symbol"), entry.get("event_id")
        if (not isinstance(symbol, str) or not TICKER_PATTERN.fullmatch(symbol)
                or not isinstance(event_id, str) or not event_id or event_id in verified[symbol]):
            raise ValueError("invalid or duplicate reviewed corporate-action identity")
        versions = raw_actions[(symbol, event_id)]
        original_hash = entry.get("event_sha256")
        if len(versions) != 1 or not isinstance(original_hash, str) or original_hash not in versions:
            raise ValueError(f"original action is absent, different or ambiguous for {symbol}")
        sources = entry.get("sources")
        if (not isinstance(sources, list) or not sources or not all(_source_ok(src, through) for src in sources)
                or not isinstance(entry.get("note"), str) or not entry["note"].strip()):
            raise ValueError(f"missing dated primary-source evidence for {symbol}")
        day = _date(entry.get("effective_date"))
        if day > through:
            raise ValueError(f"future corporate action in review for {symbol}")
        if entry.get("effective_at_utc") is not None:
            stamp = _time(entry["effective_at_utc"])
            if (entry.get("effect") != CASH_TERMINATION or stamp.astimezone(NYSE_TZ).date() != day
                    or stamp > asof):
                raise ValueError(f"invalid exact corporate-action timestamp for {symbol}")
        _validate_terms(versions[original_hash], entry, symbol, day)
        verified[symbol][event_id] = entry
    return dict(verified), span
