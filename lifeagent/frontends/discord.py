"""Discord front end (discord.py). Talks to you in DMs with the bot.

Commands: type `/add gym 18:00` or `!add gym 18:00` in the DM. Buttons work the same
as on Telegram. Only DISCORD_ALLOWED_USER_ID is answered.
"""

from __future__ import annotations

import asyncio
import logging
import re

import discord

from ..plugin import Buttons, Reply

log = logging.getLogger(__name__)
USER_KEY = "discord_user_id"
_BOLD = re.compile(r"(?<![*\w])\*(?!\s)([^*\n]+?)(?<!\s)\*(?![*\w])")


def to_discord_md(text: str) -> str:
    """Our messages use Telegram-style *bold*; Discord wants **bold**."""
    return _BOLD.sub(r"**\1**", text)


def chunks(text: str, size: int = 1900) -> list[str]:
    out = []
    while len(text) > size:
        cut = text.rfind("\n", 0, size)
        cut = cut if cut > 0 else size
        out.append(text[:cut])
        text = text[cut:].lstrip("\n")
    return out + [text]


def parse_command(content: str) -> tuple[str, list[str]] | None:
    content = content.strip()
    if not content or content[0] not in "/!" or len(content) < 2 or not content[1].isalpha():
        return None
    head, *args = content[1:].split()
    return head.lower(), args


class _View(discord.ui.View):
    """Buttons carry our callback data in custom_id; clicks are handled in on_interaction."""

    def __init__(self, buttons: Buttons):
        super().__init__(timeout=None)
        for r, row in enumerate(buttons[:5]):
            for label, data in row[:5]:
                self.add_item(discord.ui.Button(label=label, custom_id=data[:100], row=r,
                                                style=discord.ButtonStyle.secondary))


class DiscordFrontend:
    name = "discord"

    def __init__(self, settings):
        self.s = settings
        self.agent = None
        intents = discord.Intents.default()
        intents.message_content = True
        intents.dm_messages = True
        self.client = discord.Client(intents=intents)
        self.client.event(self.on_ready)
        self.client.event(self.on_message)
        self.client.event(self.on_interaction)

    def _allowed(self, user: discord.abc.User) -> bool:
        return self.s.discord_allowed_user_id is not None and user.id == self.s.discord_allowed_user_id

    async def on_ready(self):
        log.info("Discord front end running as %s", self.client.user)

    async def _send_to(self, channel, reply: Reply) -> None:
        parts = chunks(to_discord_md(reply.text))
        for i, part in enumerate(parts):
            last = i == len(parts) - 1
            await channel.send(part, view=_View(reply.buttons) if (last and reply.buttons) else None)

    async def send(self, reply: Reply) -> None:
        uid = self.agent.store.get(USER_KEY) or (
            str(self.s.discord_allowed_user_id) if self.s.discord_allowed_user_id else None)
        if not uid or not self.client.is_ready():
            return
        user = self.client.get_user(int(uid)) or await self.client.fetch_user(int(uid))
        await self._send_to(user, reply)

    async def on_message(self, message: discord.Message):
        if message.author.bot or not isinstance(message.channel, discord.DMChannel):
            return
        if not self._allowed(message.author):
            if self.s.discord_allowed_user_id is None:
                await message.channel.send(
                    f"Hi! Your Discord user id is {message.author.id}. Put "
                    f"DISCORD_ALLOWED_USER_ID={message.author.id} in .env and restart me."
                )
            return
        if self.agent.store.get(USER_KEY) != str(message.author.id):
            self.agent.store.set(USER_KEY, str(message.author.id))
        async with message.channel.typing():
            cmd = parse_command(message.content)
            if cmd:
                reply = await self.agent.command(*cmd)
            else:
                reply = await self.agent.text(message.content)
        await self._send_to(message.channel, reply)

    async def on_interaction(self, interaction: discord.Interaction):
        if interaction.type != discord.InteractionType.component:
            return
        if not self._allowed(interaction.user):
            await interaction.response.send_message("Not for you 🙂", ephemeral=True)
            return
        data = (interaction.data or {}).get("custom_id", "")
        try:
            await interaction.response.edit_message(view=None)  # remove buttons once used
        except discord.HTTPException:
            await interaction.response.defer()
        out = await self.agent.button(data)
        if out:
            await self._send_to(interaction.channel, out)

    async def start(self, agent) -> None:
        if not self.s.discord_token:
            raise SystemExit("DISCORD_BOT_TOKEN is not set. See README.md → Discord setup.")
        self.agent = agent
        await self.client.login(self.s.discord_token)
        self._task = asyncio.create_task(self.client.connect())
        agent.add_sender(self.send, ready=lambda: self.client.is_ready() and bool(
            agent.store.get(USER_KEY) or self.s.discord_allowed_user_id))

    async def stop(self) -> None:
        await self.client.close()
