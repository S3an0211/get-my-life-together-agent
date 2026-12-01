# Writing a plugin

The core handles tasks, nudges, habits and the daily rhythm. Everything else (expenses, PC watch, and later music, news, phone control, calendar…) is a plugin in `lifeagent/plugins/`. Plugins never touch Telegram or Discord: they return `Reply` objects and the active front ends render them.

## Minimal example

`lifeagent/plugins/water.py`:

```python
from datetime import datetime
from ..plugin import Action, Command, Plugin, Reply


class WaterPlugin(Plugin):
    name = "water"
    description = "Drink enough water"
    tick_interval = 60 * 60  # every hour

    def commands(self):
        return {"water": Command(self.cmd_water, "/water [glasses]  log water")}

    def actions(self):
        # Lets Claude handle "just drank 2 glasses" in free text.
        return {"log_water": Action(self.act_log, '{"type": "log_water", "glasses": 2}')}

    async def cmd_water(self, args):
        n = int(args[0]) if args and args[0].isdigit() else 1
        return self.act_log({"glasses": n})

    def act_log(self, a):
        total = int(self.store.get("water_today", "0")) + int(a.get("glasses", 1))
        self.store.set("water_today", str(total))
        return f"💧 {total} glasses today"

    async def tick(self, now: datetime):
        hour = now.astimezone(self.s.tz).hour
        if 10 <= hour <= 21 and int(self.store.get("water_today", "0")) < hour - 9:
            return [Reply("💧 Behind on water. Drink a glass?", [[self.button("Drank one", "drank")]])]
        return []

    async def on_button(self, data):
        if data == "drank":
            return self.act_log({"glasses": 1})

    def evening(self, now):
        return f"💧 Water: {self.store.get('water_today', '0')} glasses"


PLUGIN = WaterPlugin
```

That's it: restart and `/water` exists on every front end, Claude knows about `log_water`, the hourly check runs, and the evening review includes the water line.

## Hooks

| Hook | Use it for |
|---|---|
| `commands()` | slash commands; `help` is shown in /help and in Telegram's command menu |
| `actions()` | actions Claude's router may emit from free text; `schema` is the JSON shown to Claude |
| `tick(now)` + `tick_interval` | background checks; return a list of `Reply` to push |
| `on_button(data)` | buttons made with `self.button(label, data)` |
| `context(now)` | extra facts for Claude's router and planner prompts |
| `evening(now)` | a section in the evening review |
| `enabled()` | return False to stay off (e.g. PC watch when Windows isn't reachable) |

You also get `self.store` (SQLite, including a key/value store via `get`/`set`), `self.s` (settings), `self.ctx.brain` (Claude sub-agents: `await self.ctx.brain.run_agent("name", prompt)` with a prompt file in `lifeagent/agents/`), and `self.ctx.send(Reply)` to push at any time.

Choose which plugins load with `LIFEAGENT_PLUGINS=all` or a list like `expenses,pcwatch`. A plugin that crashes is logged and skipped; it can't take the agent down.
