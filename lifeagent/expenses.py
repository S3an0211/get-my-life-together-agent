"""Quick expense logging: `/spent 120 lunch #food` and a running summary."""

from __future__ import annotations

import re
from collections import defaultdict
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from .db import Store

_AMOUNT = re.compile(r"^\s*\$?(?P<amt>\d+(?:[.,]\d{1,2})?)\s*(?P<rest>.*)$")
_TAG = re.compile(r"#(\w+)")

# Guess a category from common words when no #tag is given.
KEYWORDS = {
    "food": ["lunch", "dinner", "breakfast", "snack", "coffee", "tea", "boba", "meal", "food", "restaurant"],
    "transport": ["mrt", "bus", "taxi", "uber", "train", "gas", "fuel", "parking", "hsr"],
    "groceries": ["grocery", "groceries", "supermarket", "7-11", "711", "familymart", "pxmart"],
    "fun": ["game", "movie", "steam", "concert", "bar", "drinks"],
    "health": ["gym", "pharmacy", "doctor", "clinic", "supplement", "protein"],
    "subscriptions": ["netflix", "spotify", "subscription", "claude", "chatgpt", "youtube"],
    "shopping": ["clothes", "shoes", "amazon", "shopee", "momo", "pchome"],
}


def parse_expense(text: str) -> tuple[float, str, str] | None:
    m = _AMOUNT.match(text)
    if not m:
        return None
    amount = float(m.group("amt").replace(",", "."))
    rest = m.group("rest").strip()
    tag = _TAG.search(rest)
    if tag:
        category = tag.group(1).lower()
        note = _TAG.sub("", rest).strip()
    else:
        note = rest
        low = rest.lower()
        category = next((c for c, words in KEYWORDS.items() if any(w in low for w in words)), "other")
    return amount, category, note


def summary(store: Store, tz: ZoneInfo, now: datetime, days: int = 7) -> str:
    local_today = now.astimezone(tz).date()
    start = datetime.combine(local_today - timedelta(days=days - 1), datetime.min.time(), tzinfo=tz)
    rows = store.expenses_between(start, now + timedelta(seconds=1))
    if not rows:
        return f"No expenses logged in the last {days} days. Log one with `/spent 120 lunch`."
    by_cat: dict[str, float] = defaultdict(float)
    today_total = 0.0
    for r in rows:
        by_cat[r["category"]] += r["amount"]
        if datetime.fromisoformat(r["spent_at"]).astimezone(tz).date() == local_today:
            today_total += r["amount"]
    total = sum(by_cat.values())
    lines = [f"💸 *Last {days} days: {total:,.0f}* (today {today_total:,.0f})"]
    for cat, amt in sorted(by_cat.items(), key=lambda kv: -kv[1]):
        lines.append(f"{cat}: {amt:,.0f} ({amt / total:.0%})")
    return "\n".join(lines)
