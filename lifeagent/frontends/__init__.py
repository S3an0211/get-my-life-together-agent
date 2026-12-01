"""Chat front ends. Each one exposes `async start(agent)` and `async stop()`, and
registers a sender with `agent.add_sender(...)` so nudges reach it.

Pick which run with LIFEAGENT_FRONTENDS=telegram,discord.
"""

from __future__ import annotations


def get(name: str):
    if name == "telegram":
        from .telegram import TelegramFrontend
        return TelegramFrontend
    if name == "discord":
        from .discord import DiscordFrontend
        return DiscordFrontend
    raise ValueError(f"unknown front end {name!r} (expected telegram or discord)")
