"""Plugin interface. Every feature beyond the core accountability loop is a plugin.

A plugin is a module in `lifeagent/plugins/` that defines `PLUGIN = MyPlugin`.
It can contribute any of:

  commands()      Telegram slash commands            -> {"spent": Command(handler, "help line")}
  actions()       things Claude's router may trigger -> {"log_expense": Action(handler, "json schema line")}
  tick(now)       background work every `tick_interval` seconds, returns Replies to send
  on_button(data) handles buttons it created with `self.button(...)`
  context(now)    extra lines for the router/planner prompt (what Claude should know)
  evening(now)    a section for the evening review
  start()/stop()  set up / tear down long-lived things (e.g. an HTTP endpoint)

Plugins never import Telegram. They return `Reply(text, buttons)` and the bot renders it,
so the same plugin could later serve a phone app or voice front end.

See docs/plugins.md for a walkthrough.
"""

from __future__ import annotations

import importlib
import logging
import pkgutil
from dataclasses import dataclass, field
from datetime import datetime
from typing import TYPE_CHECKING, Awaitable, Callable

if TYPE_CHECKING:
    from .brain import Brain
    from .config import Settings
    from .db import Store
    from .engine import Engine

log = logging.getLogger(__name__)

Buttons = list[list[tuple[str, str]]]  # rows of (label, callback data)


@dataclass
class Reply:
    text: str
    buttons: Buttons | None = None


@dataclass
class Command:
    handler: Callable[[list[str]], Awaitable["Reply | str"]]
    help: str


@dataclass
class Action:
    handler: Callable[[dict], str]
    schema: str  # one line shown to the router, e.g. {"type": "log_expense", "amount": 120, ...}


@dataclass
class AgentContext:
    """What a plugin gets to work with."""

    store: "Store"
    settings: "Settings"
    brain: "Brain"
    engine: "Engine"
    now: Callable[[], datetime]
    # Set by the front end once it's running; lets plugins push messages on their own.
    send: Callable[[Reply], Awaitable[None]] | None = None


class Plugin:
    name: str = "plugin"
    description: str = ""
    tick_interval: int | None = None  # seconds; None = no background tick

    def __init__(self, ctx: AgentContext):
        self.ctx = ctx

    # Convenience accessors
    @property
    def store(self):
        return self.ctx.store

    @property
    def s(self):
        return self.ctx.settings

    def button(self, label: str, data: str) -> tuple[str, str]:
        return (label, f"p:{self.name}:{data}")

    # Hooks (all optional)
    def enabled(self) -> bool:
        return True

    def commands(self) -> dict[str, Command]:
        return {}

    def actions(self) -> dict[str, Action]:
        return {}

    async def start(self) -> None:
        return None

    async def stop(self) -> None:
        return None

    async def tick(self, now: datetime) -> list[Reply]:
        return []

    async def on_button(self, data: str) -> Reply | str | None:
        return None

    def context(self, now: datetime) -> str:
        return ""

    def evening(self, now: datetime) -> str:
        return ""


@dataclass
class Registry:
    plugins: list[Plugin] = field(default_factory=list)

    def get(self, name: str) -> Plugin | None:
        return next((p for p in self.plugins if p.name == name), None)

    def commands(self) -> dict[str, tuple[Plugin, Command]]:
        out = {}
        for p in self.plugins:
            for name, cmd in p.commands().items():
                out[name] = (p, cmd)
        return out

    def actions(self) -> dict[str, Action]:
        out = {}
        for p in self.plugins:
            out.update(p.actions())
        return out

    def action_docs(self) -> str:
        return "\n".join(f"- {a.schema}" for a in self.actions().values())

    def context(self, now: datetime) -> str:
        return "\n".join(c for p in self.plugins if (c := p.context(now)))

    def evening(self, now: datetime) -> str:
        return "\n\n".join(e for p in self.plugins if (e := p.evening(now)))


def load_plugins(ctx: AgentContext, only: list[str] | None = None) -> Registry:
    """Import every module in lifeagent/plugins and instantiate its PLUGIN class."""
    from . import plugins as pkg

    reg = Registry()
    for info in sorted(pkgutil.iter_modules(pkg.__path__), key=lambda i: i.name):
        if info.name.startswith("_"):
            continue
        try:
            mod = importlib.import_module(f"{pkg.__name__}.{info.name}")
            cls = getattr(mod, "PLUGIN", None)
            if cls is None:
                continue
            if only is not None and cls.name not in only:
                continue
            plugin = cls(ctx)
            if plugin.enabled():
                reg.plugins.append(plugin)
                log.info("plugin loaded: %s", plugin.name)
            else:
                log.info("plugin disabled: %s", plugin.name)
        except Exception:
            log.exception("plugin %s failed to load", info.name)
    return reg
