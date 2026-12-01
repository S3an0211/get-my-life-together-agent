"""PC watch plugin: screen time, call-outs, focus blocks, opt-in app closing (see lifeagent/pc.py)."""

from __future__ import annotations

import logging
from datetime import datetime

from ..pc import Watcher
from ..plugin import Command, Plugin, Reply

log = logging.getLogger(__name__)


class PCWatchPlugin(Plugin):
    name = "pcwatch"
    description = "Watch the Windows foreground app, call out and close distractions"
    tick_interval = 60

    def __init__(self, ctx, probe=None):
        super().__init__(ctx)
        self.watcher = Watcher(ctx.store, ctx.settings, probe)

    def enabled(self) -> bool:
        return self.watcher.enabled

    def commands(self):
        return {
            "screen": Command(self.cmd_screen, "/screen  today's screen time"),
        }

    async def cmd_screen(self, args: list[str]) -> str:
        return self.watcher.usage_report(self.ctx.now())

    async def tick(self, now: datetime) -> list[Reply]:
        d = await self.watcher.step(now)
        if not d.callout:
            return []
        overdue = [t for t in self.store.open_tasks() if t.due_at and t.due_at <= now]
        buttons = None
        if overdue:
            t = overdue[0]
            buttons = [[("✅ Done", f"t:done:{t.id}"), ("💪 Doing it", f"t:doing:{t.id}")]]
        return [Reply(d.callout, buttons)]

    def context(self, now: datetime) -> str:
        rows = self.store.usage(now.astimezone(self.s.tz).date(), "pc")[:5]
        if not rows:
            return ""
        return "PC screen time today: " + ", ".join(f"{app} {sec // 60}m" for _, app, sec in rows)

    def evening(self, now: datetime) -> str:
        return self.watcher.usage_report(now)


PLUGIN = PCWatchPlugin
