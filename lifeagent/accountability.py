"""Escalating nudge logic. Pure functions, so the rules are easy to test and tweak.

A task that comes due gets a nudge. Until it is marked done, dropped or snoozed, it
gets re-nudged at growing intervals and the tone escalates. Snoozing is allowed but
counted; past a threshold the agent asks for an honest reason before it lets go.
"""

from __future__ import annotations

from datetime import datetime, time, timedelta
from zoneinfo import ZoneInfo

from .db import Task


def in_quiet_hours(dt: datetime, tz: ZoneInfo, start: time, end: time) -> bool:
    t = dt.astimezone(tz).time()
    if start <= end:
        return start <= t < end
    return t >= start or t < end  # window wraps midnight


def push_out_of_quiet(dt: datetime, tz: ZoneInfo, start: time, end: time) -> datetime:
    if not in_quiet_hours(dt, tz, start, end):
        return dt
    local = dt.astimezone(tz)
    target = local.replace(hour=end.hour, minute=end.minute, second=0, microsecond=0)
    if target <= local:
        target += timedelta(days=1)
    return target


def next_nudge_time(level: int, now: datetime, intervals: list[int]) -> datetime:
    """When to nudge again after sending a nudge at `level`."""
    minutes = intervals[min(level, len(intervals) - 1)] if intervals else 15
    return now + timedelta(minutes=minutes)


def overdue_minutes(task: Task, now: datetime) -> int:
    if not task.due_at:
        return 0
    return max(0, int((now - task.due_at).total_seconds() // 60))


def nudge_text(task: Task, level: int, now: datetime) -> str:
    late = overdue_minutes(task, now)
    late_txt = f"{late} min" if late < 120 else f"{late // 60}h {late % 60}m"
    title = task.title
    if level <= 0:
        return f"⏰ Time for: *{title}*"
    if level == 1:
        return f"🔔 Still open: *{title}*. What's the very first step? Start that now, even for 5 minutes."
    if level == 2:
        return (
            f"⚠️ *{title}* is {late_txt} overdue. No more planning, just open it and begin. "
            "Tap *Doing it* when you've started."
        )
    if level == 3:
        return (
            f"🚨 You've ignored *{title}* for {late_txt}. Future you is counting on this one. "
            "Do it, reschedule it honestly, or drop it. Pick one now."
        )
    return (
        f"🚨🚨 *{title}*: {late_txt} late and {task.snooze_count} snoozes. I'm not going to stop asking. "
        "What is actually in the way? Reply with the reason and we'll fix the plan."
    )


def needs_reason(task: Task, snooze_reason_after: int) -> bool:
    return task.snooze_count >= snooze_reason_after


SNOOZE_CHOICES = {"10m": timedelta(minutes=10), "30m": timedelta(minutes=30), "1h": timedelta(hours=1)}
FOCUS_CHECK = timedelta(minutes=25)
