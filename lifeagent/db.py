"""SQLite storage for tasks, habits and check-ins. All datetimes are stored as UTC ISO strings."""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import date, datetime, timezone
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS tasks (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    title TEXT NOT NULL,
    due_at TEXT,                 -- UTC ISO, NULL = someday
    status TEXT NOT NULL DEFAULT 'open',   -- open | done | dropped
    nudge_level INTEGER NOT NULL DEFAULT 0,
    next_nudge_at TEXT,          -- UTC ISO
    snooze_count INTEGER NOT NULL DEFAULT 0,
    snooze_reasons TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    done_at TEXT
);
CREATE TABLE IF NOT EXISTS habits (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    at_time TEXT NOT NULL,       -- local HH:MM
    days TEXT NOT NULL DEFAULT '0123456', -- weekday digits, Monday=0
    active INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS habit_logs (
    habit_id INTEGER NOT NULL,
    day TEXT NOT NULL,           -- local YYYY-MM-DD
    status TEXT NOT NULL,        -- prompted | done | skipped | missed
    note TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL,
    PRIMARY KEY (habit_id, day)
);
CREATE TABLE IF NOT EXISTS expenses (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    amount REAL NOT NULL,
    category TEXT NOT NULL DEFAULT 'other',
    note TEXT NOT NULL DEFAULT '',
    spent_at TEXT NOT NULL       -- UTC ISO
);
CREATE TABLE IF NOT EXISTS app_usage (
    day TEXT NOT NULL,           -- local YYYY-MM-DD
    device TEXT NOT NULL,        -- pc | phone
    app TEXT NOT NULL,
    seconds INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (day, device, app)
);
CREATE TABLE IF NOT EXISTS kv (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
"""


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _iso(dt: datetime | None) -> str | None:
    return dt.astimezone(timezone.utc).isoformat() if dt else None


def _dt(value: str | None) -> datetime | None:
    return datetime.fromisoformat(value) if value else None


@dataclass
class Task:
    id: int
    title: str
    due_at: datetime | None
    status: str
    nudge_level: int
    next_nudge_at: datetime | None
    snooze_count: int
    snooze_reasons: str
    created_at: datetime
    done_at: datetime | None

    @classmethod
    def from_row(cls, r: sqlite3.Row) -> "Task":
        return cls(
            id=r["id"], title=r["title"], due_at=_dt(r["due_at"]), status=r["status"],
            nudge_level=r["nudge_level"], next_nudge_at=_dt(r["next_nudge_at"]),
            snooze_count=r["snooze_count"], snooze_reasons=r["snooze_reasons"],
            created_at=_dt(r["created_at"]), done_at=_dt(r["done_at"]),
        )


@dataclass
class Habit:
    id: int
    name: str
    at_time: str
    days: str
    active: bool

    @classmethod
    def from_row(cls, r: sqlite3.Row) -> "Habit":
        return cls(id=r["id"], name=r["name"], at_time=r["at_time"], days=r["days"], active=bool(r["active"]))

    def scheduled_on(self, day: date) -> bool:
        return str(day.weekday()) in self.days


class Store:
    def __init__(self, path: Path | str):
        if str(path) != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(str(path), check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript(SCHEMA)

    # ---- tasks -------------------------------------------------------------
    def add_task(self, title: str, due_at: datetime | None) -> Task:
        cur = self.conn.execute(
            "INSERT INTO tasks (title, due_at, next_nudge_at, created_at) VALUES (?, ?, ?, ?)",
            (title.strip(), _iso(due_at), _iso(due_at), _iso(utcnow())),
        )
        self.conn.commit()
        return self.get_task(cur.lastrowid)

    def get_task(self, task_id: int) -> Task | None:
        r = self.conn.execute("SELECT * FROM tasks WHERE id = ?", (task_id,)).fetchone()
        return Task.from_row(r) if r else None

    def open_tasks(self) -> list[Task]:
        rows = self.conn.execute(
            "SELECT * FROM tasks WHERE status = 'open' ORDER BY due_at IS NULL, due_at, id"
        ).fetchall()
        return [Task.from_row(r) for r in rows]

    def tasks_needing_nudge(self, now: datetime) -> list[Task]:
        rows = self.conn.execute(
            "SELECT * FROM tasks WHERE status = 'open' AND next_nudge_at IS NOT NULL AND next_nudge_at <= ?"
            " ORDER BY next_nudge_at",
            (_iso(now),),
        ).fetchall()
        return [Task.from_row(r) for r in rows]

    def tasks_done_between(self, start: datetime, end: datetime) -> list[Task]:
        rows = self.conn.execute(
            "SELECT * FROM tasks WHERE status = 'done' AND done_at >= ? AND done_at < ? ORDER BY done_at",
            (_iso(start), _iso(end)),
        ).fetchall()
        return [Task.from_row(r) for r in rows]

    def update_task(self, task_id: int, **fields) -> Task:
        conv = {k: (_iso(v) if isinstance(v, datetime) else v) for k, v in fields.items()}
        cols = ", ".join(f"{k} = ?" for k in conv)
        self.conn.execute(f"UPDATE tasks SET {cols} WHERE id = ?", (*conv.values(), task_id))
        self.conn.commit()
        return self.get_task(task_id)

    def complete_task(self, task_id: int) -> Task | None:
        if not self.get_task(task_id):
            return None
        return self.update_task(task_id, status="done", done_at=utcnow(), next_nudge_at=None)

    def drop_task(self, task_id: int) -> Task | None:
        if not self.get_task(task_id):
            return None
        return self.update_task(task_id, status="dropped", next_nudge_at=None)

    # ---- habits ------------------------------------------------------------
    def add_habit(self, name: str, at_time: str, days: str = "0123456") -> Habit:
        cur = self.conn.execute(
            "INSERT INTO habits (name, at_time, days, created_at) VALUES (?, ?, ?, ?)",
            (name.strip(), at_time, days, _iso(utcnow())),
        )
        self.conn.commit()
        return self.get_habit(cur.lastrowid)

    def get_habit(self, habit_id: int) -> Habit | None:
        r = self.conn.execute("SELECT * FROM habits WHERE id = ?", (habit_id,)).fetchone()
        return Habit.from_row(r) if r else None

    def habits(self, active_only: bool = True) -> list[Habit]:
        q = "SELECT * FROM habits" + (" WHERE active = 1" if active_only else "") + " ORDER BY at_time, id"
        return [Habit.from_row(r) for r in self.conn.execute(q).fetchall()]

    def deactivate_habit(self, habit_id: int) -> bool:
        cur = self.conn.execute("UPDATE habits SET active = 0 WHERE id = ?", (habit_id,))
        self.conn.commit()
        return cur.rowcount > 0

    def habit_status(self, habit_id: int, day: date) -> str | None:
        r = self.conn.execute(
            "SELECT status FROM habit_logs WHERE habit_id = ? AND day = ?", (habit_id, day.isoformat())
        ).fetchone()
        return r["status"] if r else None

    def log_habit(self, habit_id: int, day: date, status: str, note: str = "") -> None:
        self.conn.execute(
            "INSERT INTO habit_logs (habit_id, day, status, note, updated_at) VALUES (?, ?, ?, ?, ?)"
            " ON CONFLICT(habit_id, day) DO UPDATE SET status = excluded.status,"
            " note = excluded.note, updated_at = excluded.updated_at",
            (habit_id, day.isoformat(), status, note, _iso(utcnow())),
        )
        self.conn.commit()

    def habit_logs(self, habit_id: int) -> dict[date, str]:
        rows = self.conn.execute("SELECT day, status FROM habit_logs WHERE habit_id = ?", (habit_id,)).fetchall()
        return {date.fromisoformat(r["day"]): r["status"] for r in rows}

    # ---- expenses ----------------------------------------------------------
    def add_expense(self, amount: float, category: str, note: str = "", at: datetime | None = None) -> int:
        cur = self.conn.execute(
            "INSERT INTO expenses (amount, category, note, spent_at) VALUES (?, ?, ?, ?)",
            (amount, category.lower(), note, _iso(at or utcnow())),
        )
        self.conn.commit()
        return cur.lastrowid

    def expenses_between(self, start: datetime, end: datetime) -> list[sqlite3.Row]:
        return self.conn.execute(
            "SELECT * FROM expenses WHERE spent_at >= ? AND spent_at < ? ORDER BY spent_at",
            (_iso(start), _iso(end)),
        ).fetchall()

    def delete_expense(self, expense_id: int) -> bool:
        cur = self.conn.execute("DELETE FROM expenses WHERE id = ?", (expense_id,))
        self.conn.commit()
        return cur.rowcount > 0

    # ---- app usage ---------------------------------------------------------
    def add_usage(self, day: date, device: str, app: str, seconds: int) -> None:
        self.conn.execute(
            "INSERT INTO app_usage (day, device, app, seconds) VALUES (?, ?, ?, ?)"
            " ON CONFLICT(day, device, app) DO UPDATE SET seconds = seconds + excluded.seconds",
            (day.isoformat(), device, app.lower(), seconds),
        )
        self.conn.commit()

    def usage(self, day: date, device: str | None = None) -> list[tuple[str, str, int]]:
        q = "SELECT device, app, seconds FROM app_usage WHERE day = ?"
        args: tuple = (day.isoformat(),)
        if device:
            q += " AND device = ?"
            args += (device,)
        rows = self.conn.execute(q + " ORDER BY seconds DESC", args).fetchall()
        return [(r["device"], r["app"], r["seconds"]) for r in rows]

    # ---- key/value ---------------------------------------------------------
    def get(self, key: str, default: str | None = None) -> str | None:
        r = self.conn.execute("SELECT value FROM kv WHERE key = ?", (key,)).fetchone()
        return r["value"] if r else default

    def set(self, key: str, value: str) -> None:
        self.conn.execute(
            "INSERT INTO kv (key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (key, value),
        )
        self.conn.commit()
