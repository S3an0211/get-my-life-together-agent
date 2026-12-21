"""Settings you can change from chat, without editing .env or restarting.

`.env` gives the starting values. Anything changed with `/set`, `/ignore` or plain
text ("turn on pc blocking", "ignore wallpaper engine") is saved in the database and
applied on top of `.env` every time the agent starts. `/reset <name>` goes back to `.env`.

Changes are applied to the shared `Settings` object in place, so every part of the
agent (PC watch, phone, nudges, bedtime) sees them on its next check.
"""

from __future__ import annotations

import copy
import json
import re
from dataclasses import dataclass
from datetime import time

from .config import Settings
from .db import Store

KV_KEY = "prefs"

_TRUE = {"1", "on", "true", "yes", "y", "enable", "enabled"}
_FALSE = {"0", "off", "false", "no", "n", "disable", "disabled"}


@dataclass(frozen=True)
class Pref:
    name: str   # what you type in chat
    attr: str   # Settings attribute
    kind: str   # bool | int | time | minutes | list
    help: str
    env: str


PREFS: list[Pref] = [
    Pref("pc_block", "pc_block", "bool", "close distracting PC apps (not just call them out)",
         "LIFEAGENT_PC_BLOCK"),
    Pref("pc_block_browsers", "pc_block_browsers", "bool",
         "allow closing the whole browser for a distracting tab", "LIFEAGENT_PC_BLOCK_BROWSERS"),
    Pref("bedtime_lockout", "bedtime_lockout", "bool", "treat distractions as blocked after bedtime",
         "LIFEAGENT_BEDTIME_LOCKOUT"),
    Pref("block_after_level", "block_after_level", "int",
         "how many ignored nudges on an overdue task before blocking", "LIFEAGENT_BLOCK_AFTER_LEVEL"),
    Pref("bedtime", "quiet_start", "time", "start of quiet hours / bedtime", "LIFEAGENT_QUIET_START"),
    Pref("wake", "quiet_end", "time", "end of quiet hours", "LIFEAGENT_QUIET_END"),
    Pref("morning", "morning_time", "time", "morning plan time", "LIFEAGENT_MORNING"),
    Pref("evening", "evening_time", "time", "evening review time", "LIFEAGENT_EVENING"),
    Pref("nudge_intervals", "nudge_intervals", "minutes", "minutes between repeat nudges",
         "LIFEAGENT_NUDGE_INTERVALS"),
    Pref("snooze_reason_after", "snooze_reason_after", "int",
         "snoozes before I ask what's in the way", "LIFEAGENT_SNOOZE_REASON_AFTER"),
    Pref("ignored", "ignored_apps", "list", "apps I never call out or close (PC and phone)",
         "LIFEAGENT_IGNORE"),
    Pref("distractions", "distractions", "list", "PC apps/sites that count as distractions",
         "LIFEAGENT_DISTRACTIONS"),
    Pref("phone_distractions", "phone_distractions", "list", "phone apps that count as distractions",
         "LIFEAGENT_PHONE_DISTRACTIONS"),
]

# Other ways people say the same thing.
ALIASES = {
    "blocking": "pc_block", "block": "pc_block", "pc_blocking": "pc_block", "pcblock": "pc_block",
    "browser_blocking": "pc_block_browsers", "block_browsers": "pc_block_browsers",
    "bedtime_lock": "bedtime_lockout", "bedtime_blocking": "bedtime_lockout",
    "quiet_start": "bedtime", "quiet_end": "wake", "wake_up": "wake", "wakeup": "wake",
    "ignore": "ignored", "ignore_list": "ignored", "ignored_apps": "ignored",
    "morning_time": "morning", "evening_time": "evening", "review": "evening",
}


def norm(text: str) -> str:
    """'Wallpaper Engine' / 'wallpaper_engine' / 'wallpaper-engine' -> 'wallpaperengine'."""
    return re.sub(r"[^a-z0-9]", "", text.lower())


def is_ignored(settings: Settings, *names: str) -> bool:
    """True if any of the names (process, window title, game, app label) is on the ignore list."""
    hay = [norm(n) for n in names if n]
    return any(ig and any(ig in h for h in hay) for ig in (norm(i) for i in settings.ignored_apps))


def find(name: str) -> Pref | None:
    key = re.sub(r"[\s\-]+", "_", name.strip().lower())
    key = ALIASES.get(key, key)
    return next((p for p in PREFS if p.name == key), None)


def parse(pref: Pref, raw: str, current=None):
    """Turn what the user typed into a value. Raises ValueError with a friendly message."""
    raw = raw.strip()
    if pref.kind == "bool":
        v = raw.lower()
        if v in _TRUE:
            return True
        if v in _FALSE:
            return False
        raise ValueError(f"`{pref.name}` is on/off.")
    if pref.kind == "int":
        try:
            n = int(raw)
        except ValueError:
            raise ValueError(f"`{pref.name}` needs a whole number.") from None
        if n < 0:
            raise ValueError(f"`{pref.name}` can't be negative.")
        return n
    if pref.kind == "time":
        m = re.fullmatch(r"(\d{1,2})(?::(\d{2}))?\s*(am|pm)?", raw.lower())
        if not m:
            raise ValueError(f"`{pref.name}` needs a time like `23:30`.")
        h, mi, ap = int(m.group(1)), int(m.group(2) or 0), m.group(3)
        if ap == "pm" and h < 12:
            h += 12
        if ap == "am" and h == 12:
            h = 0
        if not (0 <= h < 24 and 0 <= mi < 60):
            raise ValueError(f"`{pref.name}` needs a time like `23:30`.")
        return time(h, mi)
    if pref.kind == "minutes":
        try:
            vals = [int(v) for v in re.split(r"[,\s]+", raw) if v]
        except ValueError:
            raise ValueError(f"`{pref.name}` needs minutes like `10,15,30`.") from None
        if not vals or any(v <= 0 for v in vals):
            raise ValueError(f"`{pref.name}` needs minutes like `10,15,30`.")
        return vals
    if pref.kind == "list":
        # "+x" adds, "-x" removes, anything else replaces the whole list.
        items = [i.strip().lower() for i in raw.split(",") if i.strip()]
        if items and all(i[0] in "+-" for i in items):
            out = list(current or [])
            for i in items:
                name = i[1:].strip()
                if i[0] == "+" and name and name not in out:
                    out.append(name)
                elif i[0] == "-":
                    out = [o for o in out if norm(o) != norm(name)]
            return out
        if raw.lower() in ("none", "empty", "clear", "-"):
            return []
        return items
    raise ValueError(f"don't know how to set `{pref.name}`")


def fmt(pref: Pref, value) -> str:
    if pref.kind == "bool":
        return "on" if value else "off"
    if pref.kind == "time":
        return f"{value:%H:%M}"
    if pref.kind in ("minutes", "list"):
        return ",".join(str(v) for v in value) if value else "none"
    return str(value)


class Prefs:
    """Chat-editable settings, saved in the database on top of .env."""

    def __init__(self, store: Store, settings: Settings):
        self.store = store
        self.s = settings
        self.defaults = {p.name: copy.deepcopy(getattr(settings, p.attr)) for p in PREFS}
        self.apply_saved()

    def _saved(self) -> dict[str, str]:
        try:
            data = json.loads(self.store.get(KV_KEY) or "{}")
            return data if isinstance(data, dict) else {}
        except json.JSONDecodeError:
            return {}

    def _save(self, data: dict[str, str]) -> None:
        self.store.set(KV_KEY, json.dumps(data))

    def apply_saved(self) -> None:
        for name, raw in self._saved().items():
            pref = find(name)
            if pref:
                try:
                    setattr(self.s, pref.attr, parse(pref, raw))
                except ValueError:
                    pass

    def get(self, pref: Pref) -> str:
        return fmt(pref, getattr(self.s, pref.attr))

    def set(self, name: str, raw: str) -> str:
        """Change a setting. Returns a confirmation line; raises ValueError on bad input."""
        pref = find(name)
        if not pref:
            raise ValueError(f"No setting called `{name}`. See /settings.")
        value = parse(pref, raw, getattr(self.s, pref.attr))
        setattr(self.s, pref.attr, value)
        data = self._saved()
        data[pref.name] = fmt(pref, value)
        self._save(data)
        return f"⚙️ *{pref.name}* → {fmt(pref, value)}"

    def reset(self, name: str) -> str:
        pref = find(name)
        if not pref:
            raise ValueError(f"No setting called `{name}`. See /settings.")
        setattr(self.s, pref.attr, copy.deepcopy(self.defaults[pref.name]))
        data = self._saved()
        data.pop(pref.name, None)
        self._save(data)
        return f"⚙️ *{pref.name}* back to the .env value: {self.get(pref)}"

    def ignore(self, app: str) -> str:
        app = app.strip().lower()
        if not app:
            raise ValueError("Ignore what? e.g. `/ignore wallpaper_engine`")
        if any(norm(a) == norm(app) for a in self.s.ignored_apps):
            return f"Already ignoring *{app}*."
        self.set("ignored", f"+{app}")
        return f"🙈 OK, I'll leave *{app}* alone on PC and phone. `/unignore {app}` to undo."

    def unignore(self, app: str) -> str:
        before = len(self.s.ignored_apps)
        self.set("ignored", f"-{app.strip().lower()}")
        if len(self.s.ignored_apps) == before:
            return f"*{app}* wasn't on the ignore list."
        return f"👀 Watching *{app}* again."

    def overview(self) -> str:
        saved = self._saved()
        lines = ["⚙️ *Settings* (`/set <name> <value>`, `/reset <name>`)"]
        for p in PREFS:
            mark = " ✏️" if p.name in saved else ""
            lines.append(f"`{p.name}` = {self.get(p)}{mark}  · {p.help}")
        lines.append("✏️ = changed from chat (overrides .env). Lists take `+item` / `-item`.")
        return "\n".join(lines)

    def context(self) -> str:
        """One line for the router so it knows the current values."""
        return "Settings: " + "; ".join(f"{p.name}={self.get(p)}" for p in PREFS)

    def router_docs(self) -> str:
        names = ", ".join(f"{p.name} ({p.kind})" for p in PREFS)
        return ('{"type": "set_setting", "name": "<setting>", "value": "<on|off|number|HH:MM|list>"}'
                f"  settings: {names}. Lists accept \"+item\" or \"-item\".\n"
                '- {"type": "reset_setting", "name": "<setting>"}  back to the .env value\n'
                '- {"type": "ignore_app", "app": "<name>"}  never call out or close this app (e.g. it just '
                'runs in the background)\n'
                '- {"type": "unignore_app", "app": "<name>"}')


_TURN = re.compile(r"^(?:please\s+)?(?:turn|switch|set)\s+(on|off)\s+(.+?)[.!]?$|"
                   r"^(?:please\s+)?(?:turn|switch|set)\s+(.+?)\s+(on|off)[.!]?$", re.I)
_IGNORE = re.compile(r"^(?:please\s+)?(un)?ignore\s+(.+?)[.!]?$", re.I)


def parse_text(text: str) -> tuple[str, str, str] | None:
    """Rule-based fallback for when no LLM is available.

    Returns ("ignore"|"unignore", app, "") or ("set", name, value), else None.
    """
    t = text.strip()
    if m := _IGNORE.match(t):
        return ("unignore" if m.group(1) else "ignore", m.group(2).strip(), "")
    if m := _TURN.match(t):
        state, name = (m.group(1), m.group(2)) if m.group(1) else (m.group(4), m.group(3))
        name = re.sub(r"^(the|my)\s+", "", name.strip(), flags=re.I)
        if find(name):
            return ("set", name, state)
    return None
