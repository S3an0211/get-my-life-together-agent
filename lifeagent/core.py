"""The agent itself, independent of any chat app.

Front ends (Telegram, Discord, later a phone app or voice) translate their
messages into three calls and render the `Reply` objects that come back:

    await agent.command("add", ["gym", "at", "18:00"])
    await agent.text("remind me to do laundry tonight")
    await agent.button("t:done:12")

Unprompted messages (nudges, habit checks, plugin alerts) go out through
`agent.push`, which fans out to every running front end.
"""

from __future__ import annotations

import asyncio
import logging
import time as _time
from datetime import datetime, timedelta, timezone
from typing import Awaitable, Callable

from . import accountability as acc
from . import lockdown, prefs
from .brain import Brain, BrainError, extract_json, load_agent
from .config import Settings
from .db import Store
from .engine import Engine, Event, streak
from .plugin import AgentContext, Buttons, Registry, Reply, load_plugins
from .timeparse import fmt_local, split_when

log = logging.getLogger(__name__)

Sender = Callable[[Reply], Awaitable[None]]

CORE_HELP = """*Get my life together* 🧭

*Tasks*
/add <task> [when]  e.g. `/add finish report tomorrow 3pm`, `/add call mom in 2h`
/today  today's plan · /tasks  everything open
/done <id> · /drop <id> · /snooze <id> [10m|30m|1h]
/plan  Claude plans the rest of your day

*Habits*
/habit <name> <HH:MM> [days]  e.g. `/habit lights out 00:30`, `/habit gym 07:00 024`
/habits  streaks · /unhabit <id>

/focus [minutes]  distractions on PC and phone are off-limits · /unfocus
/review  evening review now

*Settings*
/settings  what I can change · /set <name> <value>  e.g. `/set pc_block on` · /reset <name>
/ignore <app>  never call out or close it, e.g. `/ignore wallpaper_engine` · /unignore <app>"""

FREE_TEXT_HELP = ('Or just text me normally ("remind me to do laundry tonight", '
                  '"spent 80 on boba", "turn on pc blocking", "ignore that, it\'s just running") '
                  "and I'll sort it out.")


def task_buttons(task_id: int) -> Buttons:
    return [
        [("✅ Done", f"t:done:{task_id}"), ("💪 Doing it", f"t:doing:{task_id}")],
        [("😴 10m", f"t:snz:{task_id}:10m"), ("30m", f"t:snz:{task_id}:30m"),
         ("1h", f"t:snz:{task_id}:1h"), ("Tomorrow", f"t:tmr:{task_id}")],
        [("🗑 Drop it", f"t:drop:{task_id}")],
    ]


def habit_buttons(habit_id: int) -> Buttons:
    return [[("✅ Done", f"h:done:{habit_id}"), ("⏭ Skip today", f"h:skip:{habit_id}")]]


def _id_arg(args: list[str]) -> int | None:
    try:
        return int(args[0].lstrip("#"))
    except (IndexError, ValueError):
        return None


class Agent:
    def __init__(self, settings: Settings, store: Store | None = None, registry: Registry | None = None):
        self.s = settings
        self.store = store or Store(settings.db_path)
        # Chat-made setting changes go on top of .env before anything reads the settings.
        self.prefs = prefs.Prefs(self.store, settings)
        self.engine = Engine(self.store, settings)
        self.brain = Brain(settings)
        self.ctx = AgentContext(self.store, settings, self.brain, self.engine, self.now, send=self.push)
        self.plugins = registry if registry is not None else load_plugins(self.ctx, settings.plugins)
        self.senders: list[Sender] = []
        self._ready_checks: list[Callable[[], bool]] = []
        self._core = {
            "start": self.cmd_start, "help": self.cmd_help, "add": self.cmd_add, "today": self.cmd_today,
            "tasks": self.cmd_tasks, "done": self.cmd_done, "drop": self.cmd_drop, "snooze": self.cmd_snooze,
            "habit": self.cmd_habit, "habits": self.cmd_habits, "unhabit": self.cmd_unhabit,
            "plan": self.cmd_plan, "review": self.cmd_review,
            "focus": self.cmd_focus, "unfocus": self.cmd_unfocus,
            "settings": self.cmd_settings, "set": self.cmd_set, "reset": self.cmd_reset,
            "ignore": self.cmd_ignore, "unignore": self.cmd_unignore,
        }

    # ---- plumbing ----------------------------------------------------------
    def now(self) -> datetime:
        return datetime.now(timezone.utc)

    def add_sender(self, sender: Sender, ready: Callable[[], bool] | None = None) -> None:
        """`ready` says whether this front end knows who to message yet."""
        self.senders.append(sender)
        self._ready_checks.append(ready or (lambda: True))

    def can_reach_user(self) -> bool:
        return any(check() for check in self._ready_checks)

    async def push(self, reply: Reply | str) -> None:
        if isinstance(reply, str):
            reply = Reply(reply)
        if not self.senders:
            log.warning("no front end running; dropped: %s", reply.text[:80])
        for send in self.senders:
            try:
                await send(reply)
            except Exception:
                log.exception("front end failed to send")

    def command_names(self) -> dict[str, str]:
        """All commands with a one-line description (for front ends that register them)."""
        names = {n: (fn.__doc__ or n).strip().splitlines()[0] for n, fn in self._core.items()}
        for name, (_, cmd) in self.plugins.commands().items():
            names.setdefault(name, cmd.help)
        return names

    def help_text(self) -> str:
        parts = [CORE_HELP]
        for p in self.plugins.plugins:
            cmds = p.commands()
            if cmds:
                parts.append(f"*{p.description or p.name}*\n" + "\n".join(c.help for c in cmds.values()))
        parts.append(FREE_TEXT_HELP)
        return "\n\n".join(parts)

    # ---- entry points for front ends --------------------------------------
    async def command(self, name: str, args: list[str]) -> Reply:
        name = name.lower().lstrip("/!")
        if name in self._core:
            out = await self._core[name](args)
        elif (pc := self.plugins.commands().get(name)) is not None:
            plugin, cmd = pc
            try:
                out = await cmd.handler(args)
            except Exception:
                log.exception("plugin %s command failed", plugin.name)
                out = f"Sorry, {plugin.name} hit an error. Check the logs."
        else:
            out = f"Unknown command /{name}. Try /help."
        return out if isinstance(out, Reply) else Reply(out)

    async def text(self, text: str) -> Reply:
        text = text.strip()
        pending = self.store.get("await_reason")
        if pending:
            self.store.set("await_reason", "")
            return await self._handle_reason(int(pending), text)
        if self.brain.enabled:
            try:
                return Reply(await self.route(text))
            except (BrainError, ValueError) as e:
                log.warning("router failed: %s", e)
        # Rule-based fallback: "ignore wallpaper engine", "turn off pc blocking".
        if (cmd := prefs.parse_text(text)) is not None:
            kind, name, value = cmd
            try:
                if kind == "ignore":
                    return Reply(self.prefs.ignore(self._resolve_that(name)))
                if kind == "unignore":
                    return Reply(self.prefs.unignore(self._resolve_that(name)))
                return Reply(self.prefs.set(name, value))
            except ValueError as e:
                return Reply(str(e))
        # Rule-based fallback: anything with a time in it becomes a task.
        _, when = split_when(text, self.now().astimezone(self.s.tz))
        if when:
            return Reply(self._add_task_text(text))
        return Reply("Got it, but I'm not sure what to do with that. /help")

    async def button(self, data: str) -> Reply | None:
        out = await self._button(data)
        return Reply(out) if isinstance(out, str) else out

    # ---- core commands -----------------------------------------------------
    async def cmd_start(self, args):
        """Wake up and show help"""
        return "I'm on. I'll keep asking until things get done. 💪\n\n" + self.help_text()

    async def cmd_help(self, args):
        """All commands"""
        return self.help_text()

    async def cmd_add(self, args):
        """Add a task, e.g. finish report tomorrow 3pm"""
        text = " ".join(args)
        return self._add_task_text(text) if text else "Usage: `/add finish report tomorrow 3pm`"

    def _add_task_text(self, text: str) -> str:
        now = self.now()
        title, when = split_when(text, now.astimezone(self.s.tz))
        task = self.engine.add_task(title or text, when)
        when_txt = fmt_local(when, self.s.tz, now) if when else "no time set (I'll bring it up in the morning)"
        return f"Added `{task.id}` *{task.title}* · {when_txt}"

    async def cmd_today(self, args):
        """Today's tasks and habits"""
        return self.engine.today_summary(self.now())

    async def cmd_tasks(self, args):
        """All open tasks"""
        tasks = self.store.open_tasks()
        if not tasks:
            return "No open tasks. Suspicious. 🤨"
        now = self.now()
        return "\n".join(f"`{t.id}` {fmt_local(t.due_at, self.s.tz, now) if t.due_at else '—'}  {t.title}"
                         + (f" (snoozed {t.snooze_count}×)" if t.snooze_count else "") for t in tasks)

    async def cmd_done(self, args):
        """Mark a task done: <id>"""
        tid = _id_arg(args)
        task = self.store.complete_task(tid) if tid else None
        return f"✅ Done: *{task.title}*. Nice." if task else "Usage: `/done <id>`"

    async def cmd_drop(self, args):
        """Drop a task: <id>"""
        tid = _id_arg(args)
        task = self.store.drop_task(tid) if tid else None
        return f"🗑 Dropped *{task.title}*. Honest beats guilty." if task else "Usage: `/drop <id>`"

    async def cmd_snooze(self, args):
        """Snooze a task: <id> [10m|30m|1h]"""
        tid = _id_arg(args)
        return self._snooze(tid, args[1] if len(args) > 1 else "30m") if tid else "Usage: `/snooze <id> 30m`"

    def _snooze(self, task_id: int, dur: str) -> str:
        now = self.now()
        delta = acc.SNOOZE_CHOICES.get(dur, timedelta(minutes=30))
        task = self.store.get_task(task_id)
        if not task or task.status != "open":
            return "That task isn't open."
        ask = acc.needs_reason(task, self.s.snooze_reason_after)
        task = self.engine.snooze(task_id, delta, now)
        if ask:
            self.store.set("await_reason", str(task_id))
            return (f"Snoozed, but that's snooze #{task.snooze_count} on *{task.title}*. "
                    "What's actually in the way? Reply in one line.")
        return f"😴 Snoozed *{task.title}* until {fmt_local(task.next_nudge_at, self.s.tz, now)}. I'll be back."

    async def cmd_habit(self, args):
        """Add a habit: <name> <HH:MM> [days]"""
        args = list(args)
        days = "0123456"
        if args and args[-1].isdigit() and ":" not in args[-1]:
            days = args.pop()
        if len(args) < 2 or ":" not in args[-1]:
            return "Usage: `/habit lights out 00:30` (optional days `01234` = Mon–Fri)"
        try:
            hh, mm = map(int, args.pop().split(":"))
            assert 0 <= hh < 24 and 0 <= mm < 60
        except (ValueError, AssertionError):
            return "Time must look like `07:30`."
        h = self.store.add_habit(" ".join(args), f"{hh:02d}:{mm:02d}", days)
        return f"New habit `{h.id}` *{h.name}* at {h.at_time}. I'll check in every time."

    async def cmd_habits(self, args):
        """Habits and streaks"""
        habits = self.store.habits()
        if not habits:
            return "No habits yet. Try `/habit lights out 00:30`."
        today = self.engine.local_today(self.now())
        lines = []
        for h in habits:
            logs = self.store.habit_logs(h.id)
            last7 = [today - timedelta(days=i) for i in range(6, -1, -1)]
            dots = "".join({"done": "🟩", "skipped": "⬜", "missed": "🟥"}.get(logs.get(d, ""), "·")
                           if h.scheduled_on(d) else " " for d in last7)
            lines.append(f"`{h.id}` {h.at_time} *{h.name}*  🔥{streak(logs, h, today)}  {dots}")
        return "\n".join(lines)

    async def cmd_unhabit(self, args):
        """Remove a habit: <id>"""
        hid = _id_arg(args)
        return "Habit removed." if hid and self.store.deactivate_habit(hid) else "Usage: `/unhabit <id>`"

    async def cmd_plan(self, args):
        """Claude plans the rest of your day"""
        if not self.brain.enabled:
            return self.engine.today_summary(self.now())
        try:
            return await self.brain.run_agent("planner", self.context_text())
        except BrainError as e:
            return f"Planner failed ({e}). Here's the raw list:\n" + self.engine.today_summary(self.now())

    async def cmd_focus(self, args):
        """Focus block: [minutes] distractions on PC and phone are off-limits"""
        minutes = _id_arg(args) or 50
        until = lockdown.start_focus(self.store, self.now(), minutes)
        return f"🎯 Focus until {until.astimezone(self.s.tz):%H:%M}. Distractions on PC and phone are off-limits."

    async def cmd_unfocus(self, args):
        """End the focus block"""
        lockdown.stop_focus(self.store)
        return "Focus block ended."

    async def cmd_settings(self, args):
        """Settings I can change from chat"""
        return self.prefs.overview()

    async def cmd_set(self, args):
        """Change a setting: <name> <value>"""
        if len(args) < 2:
            return "Usage: `/set pc_block on` · `/set bedtime 00:30` · `/set distractions +discord`. See /settings."
        try:
            return self.prefs.set(args[0], " ".join(args[1:]))
        except ValueError as e:
            return str(e)

    async def cmd_reset(self, args):
        """Put a setting back to its .env value: <name>"""
        if not args:
            return "Usage: `/reset pc_block`"
        try:
            return self.prefs.reset(" ".join(args))
        except ValueError as e:
            return str(e)

    async def cmd_ignore(self, args):
        """Never call out or close an app: <app>"""
        if not args:
            ignored = ", ".join(self.s.ignored_apps) or "nothing yet"
            return f"Ignoring: {ignored}\nUsage: `/ignore wallpaper_engine` (or `/ignore that` for the last call-out)"
        return self.prefs.ignore(self._resolve_that(" ".join(args)))

    async def cmd_unignore(self, args):
        """Watch an ignored app again: <app>"""
        return self.prefs.unignore(" ".join(args)) if args else "Usage: `/unignore wallpaper_engine`"

    def _resolve_that(self, name: str) -> str:
        """'that' / 'it' means whatever I last called out on the PC."""
        if name.strip().lower() in ("that", "it", "this", "that app", "it then"):
            return self.store.get("last_pc_hit") or name
        return name

    async def cmd_review(self, args):
        """Evening review now"""
        return await self.evening_text(self.engine.evening_review(self.now()))

    # ---- free text ---------------------------------------------------------
    async def _handle_reason(self, task_id: int, reason: str) -> Reply:
        task = self.store.get_task(task_id)
        if task:
            reasons = (task.snooze_reasons + "\n" if task.snooze_reasons else "") + reason
            self.store.update_task(task_id, snooze_reasons=reasons)
        msg = "Noted. Smallest next step, right now, 5 minutes. Go."
        if self.brain.enabled and task:
            try:
                msg = await self.brain.run_agent(
                    "coach", f"Task: {task.title}\nSnoozes: {task.snooze_count}\nReason given: {reason}\n"
                             f"Local time: {self.now().astimezone(self.s.tz):%a %H:%M}")
            except BrainError as e:
                log.warning("coach failed: %s", e)
        return Reply(msg, task_buttons(task_id) if task else None)

    def context_text(self) -> str:
        now = self.now()
        local = now.astimezone(self.s.tz)
        lines = [f"Local time: {local:%Y-%m-%d %H:%M %A} ({self.s.tz.key})", "Open tasks:"]
        for t in self.store.open_tasks():
            due = t.due_at.astimezone(self.s.tz).strftime("%Y-%m-%d %H:%M") if t.due_at else "none"
            lines.append(f"- id {t.id}: {t.title} (due {due}, snoozed {t.snooze_count}x)")
        lines.append("Habits:")
        for h in self.store.habits():
            st = self.store.habit_status(h.id, local.date()) or "pending"
            lines.append(f"- id {h.id}: {h.name} at {h.at_time} days {h.days} (today: {st})")
        lines.append(self.prefs.context())
        if last_hit := self.store.get("last_pc_hit"):
            lines.append(f"Last PC call-out was about: {last_hit}")
        extra = self.plugins.context(now)
        if extra:
            lines.append(extra)
        return "\n".join(lines)

    async def route(self, text: str) -> str:
        system = load_agent("router")
        system += "\n\nSettings actions:\n- " + self.prefs.router_docs()
        docs = self.plugins.action_docs()
        if docs:
            system += "\n\nPlugin actions:\n" + docs
        raw = await self.brain.complete(system, f"{self.context_text()}\n\nUser message:\n{text}")
        data = extract_json(raw)
        notes = [self.apply_action(a) for a in data.get("actions", [])]
        reply = data.get("reply") or ""
        return "\n".join([n for n in notes if n] + ([reply] if reply else [])) or "👍"

    def apply_action(self, a: dict) -> str:
        """Execute one router action (core or plugin). Returns a confirmation line."""
        kind = a.get("type")
        now = self.now()

        def when(v):
            return datetime.fromisoformat(v).replace(tzinfo=self.s.tz) if v else None

        try:
            if kind == "add_task":
                t = self.engine.add_task(a["title"], when(a.get("when")))
                return f"➕ `{t.id}` {t.title} · {fmt_local(t.due_at, self.s.tz, now) if t.due_at else 'no time'}"
            if kind == "complete_task" and (t := self.store.complete_task(int(a["id"]))):
                return f"✅ {t.title}"
            if kind == "drop_task" and (t := self.store.drop_task(int(a["id"]))):
                return f"🗑 {t.title}"
            if kind == "reschedule_task" and (t := self.engine.reschedule(int(a["id"]), when(a["when"]))):
                return f"📅 {t.title} → {fmt_local(t.due_at, self.s.tz, now)}"
            if kind == "add_habit":
                h = self.store.add_habit(a["name"], a["time"], a.get("days") or "0123456")
                return f"🔁 habit `{h.id}` {h.name} at {h.at_time}"
            if kind == "habit_done" and self.store.get_habit(int(a["id"])):
                return f"✅ habit done, streak {self.engine.mark_habit(int(a['id']), 'done', now)} 🔥"
            if kind == "set_setting":
                return self.prefs.set(str(a["name"]), str(a["value"]))
            if kind == "reset_setting":
                return self.prefs.reset(str(a["name"]))
            if kind == "ignore_app":
                return self.prefs.ignore(self._resolve_that(str(a["app"])))
            if kind == "unignore_app":
                return self.prefs.unignore(str(a["app"]))
            action = self.plugins.actions().get(kind)
            if action:
                return action.handler(a)
        except (KeyError, ValueError, TypeError) as e:
            log.warning("bad action %s: %s", a, e)
            if kind in ("set_setting", "reset_setting", "ignore_app") and isinstance(e, ValueError):
                return f"⚠️ {e}"
        return ""

    # ---- buttons -----------------------------------------------------------
    async def _button(self, data: str) -> Reply | str | None:
        parts = data.split(":")
        now = self.now()
        try:
            if parts[0] == "p" and len(parts) >= 3:
                plugin = self.plugins.get(parts[1])
                return await plugin.on_button(":".join(parts[2:])) if plugin else None
            if parts[0] == "t":
                action, tid = parts[1], int(parts[2])
                if action == "done" and (t := self.store.complete_task(tid)):
                    return f"✅ *{t.title}* done. That's how it's done."
                if action == "doing" and (t := self.engine.doing_it(tid, now)):
                    return f"💪 Go. I'll check on *{t.title}* in 25 minutes."
                if action == "snz":
                    return self._snooze(tid, parts[3])
                if action == "tmr" and (t := self.store.get_task(tid)):
                    due_local = (t.due_at or now).astimezone(self.s.tz)
                    nxt = datetime.combine(now.astimezone(self.s.tz).date() + timedelta(days=1),
                                           due_local.time(), tzinfo=self.s.tz)
                    self.engine.reschedule(tid, nxt)
                    t = self.engine.snooze(tid, nxt - now, now)  # still counts as a snooze
                    return f"📅 *{t.title}* moved to {fmt_local(nxt, self.s.tz, now)}. Tomorrow-you has been warned."
                if action == "drop" and (t := self.store.drop_task(tid)):
                    return f"🗑 Dropped *{t.title}*."
            if parts[0] == "h":
                action, hid = parts[1], int(parts[2])
                habit = self.store.get_habit(hid)
                if habit and action == "done":
                    return f"✅ *{habit.name}*: streak {self.engine.mark_habit(hid, 'done', now)} 🔥"
                if habit and action == "skip":
                    self.engine.mark_habit(hid, "skipped", now)
                    return f"⏭ Skipped *{habit.name}* today. Streak resets; tomorrow counts."
        except (IndexError, ValueError):
            log.warning("bad button data %r", data)
        return None

    # ---- background loop ---------------------------------------------------
    async def evening_text(self, base: str) -> str:
        now = self.now()
        extra = self.plugins.evening(now)
        text = base + (f"\n\n{extra}" if extra else "")
        if not self.brain.enabled:
            return text
        try:
            review = await self.brain.run_agent("reviewer", f"{self.context_text()}\n\n{text}")
            return f"{text}\n\n{review}"
        except BrainError as e:
            log.warning("reviewer failed: %s", e)
            return text

    async def render(self, ev: Event) -> Reply:
        if ev.kind == "task_nudge":
            return Reply(ev.text, task_buttons(ev.task.id))
        if ev.kind == "habit_prompt":
            return Reply(ev.text, habit_buttons(ev.habit.id))
        if ev.kind == "morning":
            text = ev.text
            if self.brain.enabled and self.store.open_tasks():
                try:
                    text += "\n\n" + await self.brain.run_agent("planner", self.context_text())
                except BrainError as e:
                    log.warning("planner failed: %s", e)
            return Reply(text)
        if ev.kind == "evening":
            return Reply(await self.evening_text(ev.text))
        return Reply(ev.text)

    async def tick_once(self) -> None:
        for ev in self.engine.tick(self.now()):
            await self.push(await self.render(ev))

    async def start_plugins(self) -> None:
        for plugin in list(self.plugins.plugins):
            try:
                await plugin.start()
            except Exception:
                log.exception("plugin %s failed to start; disabling it", plugin.name)
                self.plugins.plugins.remove(plugin)

    async def stop_plugins(self) -> None:
        for plugin in self.plugins.plugins:
            try:
                await plugin.stop()
            except Exception:
                log.exception("plugin %s failed to stop", plugin.name)

    async def run_background(self, period: float = 60) -> None:
        """Core tick every minute; each plugin on its own interval. Runs forever."""
        last: dict[str, float] = {}
        while True:
            started = _time.monotonic()
            if not self.can_reach_user():
                # Don't burn nudges (or the morning plan) before anyone can see them.
                await asyncio.sleep(period)
                continue
            try:
                await self.tick_once()
            except Exception:
                log.exception("core tick failed")
            for plugin in self.plugins.plugins:
                if not plugin.tick_interval:
                    continue
                if started - last.get(plugin.name, -1e9) < plugin.tick_interval - 1:
                    continue
                last[plugin.name] = started
                try:
                    for r in await plugin.tick(self.now()):
                        await self.push(r)
                except Exception:  # a broken plugin must never take the agent down
                    log.exception("plugin %s tick failed", plugin.name)
            await asyncio.sleep(max(1.0, period - (_time.monotonic() - started)))
