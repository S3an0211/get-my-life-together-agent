from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest

from lifeagent import accountability as acc
from lifeagent.brain import extract_json
from lifeagent.config import Settings
from lifeagent.db import Store
from lifeagent.engine import Engine, streak
from lifeagent.expenses import parse_expense, summary
from lifeagent.timeparse import split_when

TZ = ZoneInfo("Asia/Taipei")


def local(y, mo, d, h, mi):
    return datetime(y, mo, d, h, mi, tzinfo=TZ)


@pytest.fixture
def engine():
    s = Settings()
    s.tz = TZ
    return Engine(Store(":memory:"), s)


# ---- time parsing -----------------------------------------------------------
NOW = local(2026, 12, 1, 11, 50)  # Tuesday


@pytest.mark.parametrize("text,title,expected", [
    ("call mom in 2h", "call mom", local(2026, 12, 1, 13, 50)),
    ("stretch in 15m", "stretch", local(2026, 12, 1, 12, 5)),
    ("finish report tomorrow 3pm", "finish report", local(2026, 12, 2, 15, 0)),
    ("gym at 18:30", "gym", local(2026, 12, 1, 18, 30)),
    ("laundry tonight", "laundry", local(2026, 12, 1, 20, 0)),
    ("standup 9am", "standup", local(2026, 12, 2, 9, 0)),  # already past today -> tomorrow
    ("pay rent friday", "pay rent", local(2026, 12, 4, 9, 0)),
    ("review notes tue 7pm", "review notes", local(2026, 12, 8, 19, 0)),  # next Tuesday
    ("lunch noon", "lunch", local(2026, 12, 1, 12, 0)),
])
def test_split_when(text, title, expected):
    got_title, when = split_when(text, NOW)
    assert got_title == title
    assert when == expected


@pytest.mark.parametrize("text", ["read chapter 3", "buy 2 eggs", "plan week"])
def test_split_when_no_time(text):
    assert split_when(text, NOW) == (text, None)


# ---- accountability ---------------------------------------------------------
def test_quiet_hours_wrap_midnight():
    start, end = time(23, 30), time(7, 0)
    assert acc.in_quiet_hours(local(2026, 12, 1, 23, 45), TZ, start, end)
    assert acc.in_quiet_hours(local(2026, 12, 2, 3, 0), TZ, start, end)
    assert not acc.in_quiet_hours(local(2026, 12, 2, 7, 0), TZ, start, end)
    pushed = acc.push_out_of_quiet(local(2026, 12, 1, 23, 45), TZ, start, end)
    assert pushed == local(2026, 12, 2, 7, 0)


def test_nudges_escalate_until_done(engine):
    due = local(2026, 12, 1, 10, 0)
    task = engine.add_task("write essay", due)
    now = due
    levels = []
    for _ in range(5):
        events = engine.due_nudges(now)
        assert len(events) == 1
        levels.append(events[0].extra["level"])
        # Nothing should fire again before the next nudge time.
        assert engine.due_nudges(now + timedelta(minutes=1)) == []
        now = engine.store.get_task(task.id).next_nudge_at
    assert levels == [0, 1, 2, 3, 4]
    assert "ignored" in acc.nudge_text(engine.store.get_task(task.id), 3, now)
    engine.store.complete_task(task.id)
    assert engine.due_nudges(now + timedelta(hours=5)) == []


def test_snooze_counts_and_asks_for_reason(engine):
    now = local(2026, 12, 1, 14, 0)
    task = engine.add_task("taxes", now)
    engine.due_nudges(now)
    for i in range(2):
        task = engine.snooze(task.id, timedelta(minutes=10), now)
    assert task.snooze_count == 2
    assert acc.needs_reason(task, 2)
    assert task.next_nudge_at == now + timedelta(minutes=10)


def test_no_nudges_in_quiet_hours(engine):
    t = local(2026, 12, 1, 23, 50)
    engine.add_task("late thing", t)
    assert engine.due_nudges(t) == []
    assert len(engine.due_nudges(local(2026, 12, 2, 7, 1))) == 1


# ---- habits -----------------------------------------------------------------
def test_habit_prompt_once_and_streak(engine):
    h = engine.store.add_habit("lights out", "22:30")
    assert engine.habit_prompts(local(2026, 12, 1, 22, 0)) == []
    ev = engine.habit_prompts(local(2026, 12, 1, 22, 31))
    assert len(ev) == 1 and ev[0].habit.id == h.id
    assert engine.habit_prompts(local(2026, 12, 1, 22, 40)) == []
    assert engine.mark_habit(h.id, "done", local(2026, 12, 1, 22, 45)) == 1


def test_streak_skips_unscheduled_days():
    from lifeagent.db import Habit
    h = Habit(1, "gym", "07:00", "024", True)  # Mon, Wed, Fri
    logs = {date(2026, 11, 23): "done", date(2026, 11, 25): "done", date(2026, 11, 27): "done",
            date(2026, 11, 30): "done"}
    assert streak(logs, h, date(2026, 12, 1)) == 4  # Tuesday, not scheduled
    logs[date(2026, 11, 25)] = "missed"
    assert streak(logs, h, date(2026, 12, 1)) == 2


def test_tick_closes_unanswered_habits(engine):
    h = engine.store.add_habit("journal", "21:00")
    engine.tick(local(2026, 12, 1, 21, 5))
    engine.tick(local(2026, 12, 2, 8, 0))
    assert engine.store.habit_status(h.id, date(2026, 12, 1)) == "missed"


def test_morning_and_evening_fire_once(engine):
    s = engine.s
    s.morning_time, s.evening_time = time(7, 30), time(22, 0)
    kinds = [e.kind for e in engine.tick(local(2026, 12, 1, 7, 31))]
    assert kinds.count("morning") == 1
    assert "morning" not in [e.kind for e in engine.tick(local(2026, 12, 1, 7, 32))]
    assert "evening" in [e.kind for e in engine.tick(local(2026, 12, 1, 22, 1))]
    assert "evening" not in [e.kind for e in engine.tick(local(2026, 12, 1, 22, 2))]


# ---- expenses ---------------------------------------------------------------
def test_parse_expense():
    assert parse_expense("150 lunch") == (150.0, "food", "lunch")
    assert parse_expense("990 shoes #Shopping") == (990.0, "shopping", "shoes")
    assert parse_expense("12.5 random") == (12.5, "other", "random")
    assert parse_expense("lunch") is None


def test_expense_summary(engine):
    now = local(2026, 12, 1, 20, 0)
    engine.store.add_expense(100, "food", "lunch", now - timedelta(hours=2))
    engine.store.add_expense(300, "fun", "movie", now - timedelta(days=2))
    out = summary(engine.store, TZ, now.astimezone(timezone.utc), 7)
    assert "400" in out and "today 100" in out


# ---- brain helpers ----------------------------------------------------------
def test_extract_json_tolerates_fences():
    assert extract_json('Sure!\n```json\n{"actions": [], "reply": "hi"}\n```') == {"actions": [], "reply": "hi"}
    assert extract_json('{"a": 1} trailing') == {"a": 1}
