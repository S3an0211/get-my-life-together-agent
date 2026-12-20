"""When should distractions be off-limits? One set of rules shared by every device.

Lockdown applies when any of these hold:
  * a /focus block is running,
  * it's bedtime (quiet hours) and bedtime lockout is on,
  * a task is overdue (call-out) and has escalated to BLOCK_AFTER_LEVEL (block).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta

from . import accountability as acc
from .config import Settings
from .db import Store, Task


@dataclass
class Lockdown:
    kind: str               # focus | bedtime | overdue
    block: bool             # close/deny the app (vs. just call it out)
    task: Task | None = None
    until: datetime | None = None

    def message(self, hit: str, tz, now: datetime) -> str:
        if self.kind == "focus":
            return f"You're in a focus block until {self.until.astimezone(tz):%H:%M}, and that's *{hit}*."
        if self.kind == "bedtime":
            return f"It's past bedtime and you're on *{hit}*. Sleep is the habit we're fixing. Shut it down."
        return f"👀 *{self.task.title}* is {acc.overdue_minutes(self.task, now)} min overdue and you're on *{hit}*."


def focus_until(store: Store) -> datetime | None:
    v = store.get("focus_until")
    return datetime.fromisoformat(v) if v else None


def start_focus(store: Store, now: datetime, minutes: int) -> datetime:
    until = now + timedelta(minutes=minutes)
    store.set("focus_until", until.isoformat())
    return until


def stop_focus(store: Store) -> None:
    store.set("focus_until", "")


def is_bedtime(s: Settings, now: datetime) -> bool:
    return acc.in_quiet_hours(now, s.tz, s.quiet_start, s.quiet_end)


def current(store: Store, s: Settings, now: datetime) -> Lockdown | None:
    until = focus_until(store)
    if until and now < until:
        return Lockdown("focus", True, until=until)
    if s.bedtime_lockout and is_bedtime(s, now):
        return Lockdown("bedtime", True)
    overdue = [t for t in store.open_tasks() if t.due_at and t.due_at <= now]
    if overdue:
        worst = max(overdue, key=lambda t: t.nudge_level)
        return Lockdown("overdue", worst.nudge_level >= s.block_after_level, task=worst)
    return None

