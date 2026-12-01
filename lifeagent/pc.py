"""PC watcher: see what's in front on Windows (from WSL) and step in when it matters.

Reminders alone don't work, so the agent watches. Every minute it samples the
foreground app and how long you've been idle, logs screen time, and:

  * if a task is overdue and you're on a distraction, it calls you out on Telegram;
  * if blocking is enabled and the task has escalated far enough (or you're in a
    /focus block, or it's past bedtime), it closes the distracting app.

Windows is reached through WSL interop (`powershell.exe`, `taskkill.exe`), so the
agent itself stays a plain Linux process. Nothing here runs unless you opt in via .env.
"""

from __future__ import annotations

import asyncio
import logging
import re
import shutil
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from . import accountability as acc
from .config import Settings
from .db import Store

log = logging.getLogger(__name__)

BROWSERS = {"chrome", "msedge", "firefox", "brave", "opera", "vivaldi", "arc"}
IDLE_AWAY_S = 180  # no input for this long = you're not at the PC
CALLOUT_EVERY = timedelta(minutes=5)

_PS_SAMPLE = r"""
Add-Type @"
using System; using System.Runtime.InteropServices;
public struct LII { public uint cbSize; public uint dwTime; }
public class FG {
  [DllImport("user32.dll")] public static extern IntPtr GetForegroundWindow();
  [DllImport("user32.dll")] public static extern int GetWindowThreadProcessId(IntPtr h, out int p);
  [DllImport("user32.dll")] public static extern bool GetLastInputInfo(ref LII i);
}
"@
$h = [FG]::GetForegroundWindow(); $p = 0; [void][FG]::GetWindowThreadProcessId($h, [ref]$p)
$i = New-Object LII; $i.cbSize = 8; [void][FG]::GetLastInputInfo([ref]$i)
$idle = [int](([Environment]::TickCount - $i.dwTime) / 1000)
$pr = Get-Process -Id $p -ErrorAction SilentlyContinue
"FG`t$($pr.ProcessName)`t$idle`t$($pr.Path)`t$($pr.MainWindowTitle)"
Get-Process | Where-Object { $_.Path -match '\\steamapps\\common\\|\\Epic Games\\|\\Riot Games\\' } |
  ForEach-Object { "GAME`t$($_.ProcessName)`t$($_.Path)" }
"""

# Where games live. Launchers themselves (steam.exe etc.) sit outside these folders.
_GAME_DIRS = [
    re.compile(r"\\steamapps\\common\\([^\\]+)\\", re.I),
    re.compile(r"\\Epic Games\\([^\\]+)\\", re.I),
    re.compile(r"\\Riot Games\\([^\\]+)\\", re.I),
]
_NOT_GAMES = {"riot client", "launcher", "directxredist", "steamworks shared"}


def game_from_path(path: str) -> str | None:
    """'C:\\...\\steamapps\\common\\ELDEN RING\\Game\\eldenring.exe' -> 'elden ring'."""
    for rx in _GAME_DIRS:
        m = rx.search(path or "")
        if m and m.group(1).lower() not in _NOT_GAMES:
            return m.group(1).lower()
    return None


@dataclass
class Sample:
    process: str
    idle_s: int
    title: str
    path: str = ""
    # Games running anywhere (foreground or not): (process name, game name)
    games: list[tuple[str, str]] = field(default_factory=list)

    @property
    def game(self) -> str | None:
        return game_from_path(self.path)

    @property
    def is_browser(self) -> bool:
        return self.process.lower() in BROWSERS

    @property
    def app_label(self) -> str:
        """For games, the game's name; for browsers, the site (from the tab title)."""
        if self.game:
            return f"game: {self.game}"
        if self.is_browser and " - " in self.title:
            parts = [p.strip() for p in self.title.split(" - ") if p.strip()]
            if len(parts) >= 2:
                return parts[-2].lower()[:40]
        return self.process.lower()


def parse_sample(raw: str) -> Sample | None:
    sample = None
    games: list[tuple[str, str]] = []
    for line in raw.splitlines():
        parts = line.rstrip("\r").split("\t")
        if parts[0] == "FG" and len(parts) >= 3 and parts[1]:
            try:
                idle = max(int(parts[2]), 0)
            except ValueError:
                idle = 0
            path = parts[3] if len(parts) > 3 else ""
            title = "\t".join(parts[4:]) if len(parts) > 4 else ""
            sample = Sample(parts[1], idle, title, path)
        elif parts[0] == "GAME" and len(parts) >= 3 and (name := game_from_path(parts[2])):
            if (parts[1], name) not in games:
                games.append((parts[1], name))
    if sample:
        sample.games = games
    return sample


class WindowsProbe:
    """Talks to Windows from WSL. Swap for a fake in tests."""

    def __init__(self, ps: str = "powershell.exe"):
        self.ps = ps

    def available(self) -> bool:
        return shutil.which(self.ps) is not None

    async def _run(self, *cmd: str, timeout: float = 20) -> str:
        proc = await asyncio.create_subprocess_exec(
            *cmd, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE
        )
        try:
            out, _ = await asyncio.wait_for(proc.communicate(), timeout)
        except asyncio.TimeoutError:
            proc.kill()
            return ""
        return out.decode("utf-8", errors="replace")

    async def sample(self) -> Sample | None:
        raw = await self._run(self.ps, "-NoProfile", "-NonInteractive", "-Command", _PS_SAMPLE)
        return parse_sample(raw)

    async def close(self, process: str) -> bool:
        out = await self._run("taskkill.exe", "/IM", f"{process}.exe", "/F")
        return "SUCCESS" in out.upper()


@dataclass
class Decision:
    callout: str | None = None
    close: str | None = None  # process name to close


class Watcher:
    def __init__(self, store: Store, settings: Settings, probe=None):
        self.store = store
        self.s = settings
        self.probe = probe or WindowsProbe()

    @property
    def enabled(self) -> bool:
        if self.s.pc_watch in ("0", "off", "false", "no"):
            return False
        return self.probe.available()

    def matched(self, sample: Sample) -> str | None:
        if sample.game:
            return sample.game
        hay = f"{sample.process}\n{sample.title}".lower()
        return next((d for d in self.s.distractions if d in hay), None)

    # ---- focus mode (stored so it survives restarts) -----------------------
    def focus_until(self) -> datetime | None:
        v = self.store.get("focus_until")
        return datetime.fromisoformat(v) if v else None

    def start_focus(self, now: datetime, minutes: int) -> datetime:
        until = now + timedelta(minutes=minutes)
        self.store.set("focus_until", until.isoformat())
        return until

    def stop_focus(self) -> None:
        self.store.set("focus_until", "")

    def decide(self, sample: Sample, now: datetime) -> Decision:
        """Pure decision given a sample. Also logs screen time."""
        if sample.idle_s < IDLE_AWAY_S:
            self.store.add_usage(now.astimezone(self.s.tz).date(), "pc", sample.app_label, 60)

        hit = self.matched(sample)
        target = sample.process  # what to close
        if not hit and sample.games:
            # A game left running in the background still counts.
            target, game = sample.games[0]
            hit = f"{game} (running in the background)"
        if not hit or (sample.idle_s >= IDLE_AWAY_S and not sample.games):
            return Decision()

        overdue = [t for t in self.store.open_tasks() if t.due_at and t.due_at <= now]
        worst = max(overdue, key=lambda t: t.nudge_level, default=None)
        focus = self.focus_until()
        in_focus = bool(focus and now < focus)
        bedtime = self.s.bedtime_lockout and acc.in_quiet_hours(now, self.s.tz, self.s.quiet_start, self.s.quiet_end)

        reason = None
        should_block = False
        if in_focus:
            reason = f"You're in a focus block until {focus.astimezone(self.s.tz):%H:%M}, and that's *{hit}*."
            should_block = True
        elif bedtime:
            reason = f"It's past bedtime and you're on *{hit}*. Sleep is the habit we're fixing. Shut it down."
            should_block = True
        elif worst:
            late = acc.overdue_minutes(worst, now)
            reason = f"👀 *{worst.title}* is {late} min overdue and you're on *{hit}*."
            should_block = worst.nudge_level >= self.s.block_after_level
        if not reason:
            return Decision()

        close = None
        is_browser = target == sample.process and sample.is_browser
        if self.s.pc_block and should_block and (not is_browser or self.s.pc_block_browsers):
            close = target
            reason += " Closing it."
        elif should_block and not self.s.pc_block:
            reason += " (Blocking is off. Turn on LIFEAGENT_PC_BLOCK=1 if you want me to close it.)"

        last = self.store.get("last_pc_callout")
        if not close and last and now - datetime.fromisoformat(last) < CALLOUT_EVERY:
            return Decision()
        self.store.set("last_pc_callout", now.isoformat())
        return Decision(callout=reason, close=close)

    async def step(self, now: datetime) -> Decision:
        sample = await self.probe.sample()
        if sample is None:
            return Decision()
        d = self.decide(sample, now)
        if d.close:
            ok = await self.probe.close(d.close)
            if not ok:
                log.warning("failed to close %s", d.close)
        return d

    def _is_distraction(self, app: str) -> bool:
        return app.startswith("game: ") or any(d in app for d in self.s.distractions)

    def usage_report(self, now: datetime, top: int = 8) -> str:
        day = now.astimezone(self.s.tz).date()
        rows = self.store.usage(day)
        if not rows:
            return "No screen time logged today yet."
        total = sum(sec for _, _, sec in rows)
        distract = sum(sec for _, app, sec in rows if self._is_distraction(app))
        lines = [f"🖥 *Screen time today: {_hm(total)}* (distractions {_hm(distract)})"]
        for device, app, sec in rows[:top]:
            flag = " ⚠️" if self._is_distraction(app) else ""
            lines.append(f"{_hm(sec)}  {app} ({device}){flag}")
        return "\n".join(lines)


def _hm(seconds: int) -> str:
    h, m = divmod(seconds // 60, 60)
    return f"{h}h{m:02d}m" if h else f"{m}m"
