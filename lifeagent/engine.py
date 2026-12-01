"""The agent's core loop, kept independent of Telegram so it can be tested and reused
(e.g. later by a phone app, a desktop tray, or a sub-agent).

`Engine.tick(now)` is called every minute and returns the outgoing events.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime, timedelta

from . import accountability as acc
from .config import Settings
from .db import Habit, Store, Task
from .timeparse import fmt_local


@dataclass
class Event:
    kind: str  # task_nudge | habit_prompt | morning | evening
    text: str
    task: Task | None = None
    habit: Habit | None = None
    extra: dict = field(default_factory=dict)


def streak(logs: dict[date, str], habit: Habit, today: date) -> int:
    """Consecutive scheduled days ending today (or yesterday if today isn't done yet) marked done."""
    day = today if logs.get(today) == "done" else today - timedelta(days=1)
    count = 0
    for _ in range(3650):
        if habit.scheduled_on(day):
            if logs.get(day) != "done":
                break
            count += 1
        day -= timedelta(days=1)
    return count


class Engine:
    def __init__(self, store: Store, settings: Settings):
        self.store = store
        self.s = settings

    @property
    def tz(self):
        return self.s.tz

    def local_today(self, now: datetime) -> date:
        return now.astimezone(self.tz).date()

    def quiet(self, now: datetime) -> bool:
        return acc.in_quiet_hours(now, self.tz, self.s.quiet_start, self.s.quiet_end)

    # ---- tasks -------------------------------------------------------------
    def add_task(self, title: str, due_at: datetime | None) -> Task:
        task = self.store.add_task(title, due_at)
        return task

    def snooze(self, task_id: int, delta: timedelta, now: datetime, reason: str = "") -> Task | None:
        task = self.store.get_task(task_id)
        if not task or task.status != "open":
            return None
        reasons = task.snooze_reasons
        if reason:
            reasons = (reasons + "\n" if reasons else "") + f"{now.astimezone(self.tz):%m-%d %H:%M} {reason}"
        nxt = acc.push_out_of_quiet(now + delta, self.tz, self.s.quiet_start, self.s.quiet_end)
        return self.store.update_task(
            task_id, snooze_count=task.snooze_count + 1, snooze_reasons=reasons, next_nudge_at=nxt
        )

    def reschedule(self, task_id: int, when: datetime) -> Task | None:
        if not self.store.get_task(task_id):
            return None
        return self.store.update_task(task_id, due_at=when, next_nudge_at=when, nudge_level=0)

    def doing_it(self, task_id: int, now: datetime) -> Task | None:
        """User says they've started: back off and check in after a focus block."""
        if not self.store.get_task(task_id):
            return None
        return self.store.update_task(task_id, next_nudge_at=now + acc.FOCUS_CHECK)

    def due_nudges(self, now: datetime) -> list[Event]:
        if self.quiet(now):
            return []
        events = []
        for task in self.store.tasks_needing_nudge(now):
            level = task.nudge_level
            events.append(Event("task_nudge", acc.nudge_text(task, level, now), task=task,
                                extra={"level": level}))
            nxt = acc.next_nudge_time(level, now, self.s.nudge_intervals)
            nxt = acc.push_out_of_quiet(nxt, self.tz, self.s.quiet_start, self.s.quiet_end)
            self.store.update_task(task.id, nudge_level=level + 1, next_nudge_at=nxt)
        return events

    # ---- habits ------------------------------------------------------------
    def habit_prompts(self, now: datetime) -> list[Event]:
        if self.quiet(now):
            return []
        local = now.astimezone(self.tz)
        today = local.date()
        events = []
        for habit in self.store.habits():
            if not habit.scheduled_on(today) or self.store.habit_status(habit.id, today):
                continue
            hh, mm = map(int, habit.at_time.split(":"))
            if (local.hour, local.minute) >= (hh, mm):
                self.store.log_habit(habit.id, today, "prompted")
                s = streak(self.store.habit_logs(habit.id), habit, today)
                tail = f" Current streak: {s} 🔥" if s else " Let's start a streak."
                events.append(Event("habit_prompt", f"✅ Habit check: *{habit.name}*?{tail}", habit=habit))
        return events

    def mark_habit(self, habit_id: int, status: str, now: datetime, note: str = "") -> int:
        today = self.local_today(now)
        self.store.log_habit(habit_id, today, status, note)
        habit = self.store.get_habit(habit_id)
        return streak(self.store.habit_logs(habit_id), habit, today) if habit else 0

    def close_day(self, day: date) -> list[Habit]:
        """Anything prompted but not answered (or never prompted) becomes a miss."""
        missed = []
        for habit in self.store.habits():
            if not habit.scheduled_on(day):
                continue
            status = self.store.habit_status(habit.id, day)
            if status in (None, "prompted"):
                self.store.log_habit(habit.id, day, "missed")
                missed.append(habit)
        return missed

    # ---- daily rhythm ------------------------------------------------------
    def _once_per_day(self, key: str, at, now: datetime) -> bool:
        local = now.astimezone(self.tz)
        if (local.hour, local.minute) < (at.hour, at.minute):
            return False
        today = local.date().isoformat()
        if self.store.get(key) == today:
            return False
        self.store.set(key, today)
        return True

    def today_summary(self, now: datetime) -> str:
        local_today = self.local_today(now)
        end = datetime.combine(local_today + timedelta(days=1), datetime.min.time(), tzinfo=self.tz)
        tasks = [t for t in self.store.open_tasks() if t.due_at is None or t.due_at < end]
        lines = []
        due = [t for t in tasks if t.due_at]
        someday = [t for t in tasks if not t.due_at]
        if due:
            lines.append("*Tasks*")
            for t in due:
                flag = " ⚠️ overdue" if t.due_at < now else ""
                lines.append(f"`{t.id}` {fmt_local(t.due_at, self.tz, now)}  {t.title}{flag}")
        if someday:
            lines.append("*Unscheduled*")
            lines += [f"`{t.id}` {t.title}" for t in someday[:10]]
        habits = [h for h in self.store.habits() if h.scheduled_on(local_today)]
        if habits:
            lines.append("*Habits*")
            for h in habits:
                st = self.store.habit_status(h.id, local_today)
                mark = {"done": "✅", "skipped": "⏭", "missed": "❌"}.get(st or "", "⬜")
                lines.append(f"{mark} {h.at_time} {h.name}")
        return "\n".join(lines) if lines else "Nothing on the list. Add something with /add."

    def evening_review(self, now: datetime) -> str:
        local_today = self.local_today(now)
        start = datetime.combine(local_today, datetime.min.time(), tzinfo=self.tz)
        done = self.store.tasks_done_between(start, start + timedelta(days=1))
        overdue = [t for t in self.store.open_tasks() if t.due_at and t.due_at < now]
        habits = [h for h in self.store.habits() if h.scheduled_on(local_today)]
        hit = [h for h in habits if self.store.habit_status(h.id, local_today) == "done"]
        lines = ["🌙 *Evening review*"]
        lines.append(f"Done today: {len(done)} task(s)" + (": " + ", ".join(t.title for t in done) if done else ""))
        if habits:
            lines.append(f"Habits: {len(hit)}/{len(habits)}")
        if overdue:
            lines.append("Still overdue: " + ", ".join(f"`{t.id}` {t.title}" for t in overdue))
            lines.append("Reschedule or drop them honestly; carrying them silently is how lists rot.")
        lines.append("What are your top 3 for tomorrow? Send them like `/add gym tomorrow 7am`.")
        return "\n".join(lines)

    def tick(self, now: datetime) -> list[Event]:
        events: list[Event] = []
        # Close out yesterday's habits once.
        today = self.local_today(now)
        last_closed = self.store.get("last_closed_day")
        yesterday = today - timedelta(days=1)
        if last_closed != yesterday.isoformat():
            if last_closed:
                d = date.fromisoformat(last_closed) + timedelta(days=1)
                while d <= yesterday:
                    self.close_day(d)
                    d += timedelta(days=1)
            self.store.set("last_closed_day", yesterday.isoformat())

        if self._once_per_day("last_morning", self.s.morning_time, now):
            events.append(Event("morning", "☀️ *Good morning. Here's today:*\n" + self.today_summary(now)))
        events += self.due_nudges(now)
        events += self.habit_prompts(now)
        if self._once_per_day("last_evening", self.s.evening_time, now):
            events.append(Event("evening", self.evening_review(now)))
        return events
