"""Telegram front end (python-telegram-bot, long polling: nothing exposed from the PC)."""

from __future__ import annotations

import logging

from telegram import BotCommand, InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.constants import ChatAction, ParseMode
from telegram.error import BadRequest
from telegram.ext import Application, CallbackQueryHandler, ContextTypes, MessageHandler, filters

from ..plugin import Buttons, Reply

log = logging.getLogger(__name__)
CHAT_KEY = "telegram_chat_id"


def markup(buttons: Buttons | None) -> InlineKeyboardMarkup | None:
    if not buttons:
        return None
    return InlineKeyboardMarkup(
        [[InlineKeyboardButton(label, callback_data=data) for label, data in row] for row in buttons]
    )


def _plain(text: str) -> str:
    return text.replace("*", "").replace("`", "")


class TelegramFrontend:
    name = "telegram"

    def __init__(self, settings):
        self.s = settings
        self.agent = None
        self.app: Application | None = None

    # ---- auth --------------------------------------------------------------
    async def _allowed(self, update: Update) -> bool:
        user = update.effective_user
        if self.s.allowed_user_id is not None and user and user.id == self.s.allowed_user_id:
            store = self.agent.store
            if store.get(CHAT_KEY) != str(update.effective_chat.id):
                store.set(CHAT_KEY, str(update.effective_chat.id))
            return True
        if self.s.allowed_user_id is None and update.effective_message and user:
            await update.effective_message.reply_text(
                f"Hi! Your Telegram user id is {user.id}. Put TELEGRAM_ALLOWED_USER_ID={user.id} in .env "
                "and restart me. Until then I ignore everyone."
            )
        return False

    # ---- rendering ---------------------------------------------------------
    async def _reply(self, update: Update, reply: Reply) -> None:
        msg = update.effective_message
        try:
            await msg.reply_text(reply.text, parse_mode=ParseMode.MARKDOWN, reply_markup=markup(reply.buttons))
        except BadRequest:
            await msg.reply_text(_plain(reply.text), reply_markup=markup(reply.buttons))

    async def send(self, reply: Reply) -> None:
        chat = self.agent.store.get(CHAT_KEY)
        if not chat or not self.app:
            return
        try:
            await self.app.bot.send_message(int(chat), reply.text, parse_mode=ParseMode.MARKDOWN,
                                            reply_markup=markup(reply.buttons))
        except BadRequest:
            await self.app.bot.send_message(int(chat), _plain(reply.text), reply_markup=markup(reply.buttons))

    # ---- handlers ----------------------------------------------------------
    async def on_command(self, update: Update, ctx: ContextTypes.DEFAULT_TYPE):
        if not await self._allowed(update):
            return
        text = update.effective_message.text or ""
        head, *args = text.split()
        name = head.lstrip("/").split("@")[0]
        await update.effective_chat.send_action(ChatAction.TYPING)
        await self._reply(update, await self.agent.command(name, args))

    async def on_text(self, update: Update, ctx: ContextTypes.DEFAULT_TYPE):
        if not await self._allowed(update):
            return
        await update.effective_chat.send_action(ChatAction.TYPING)
        await self._reply(update, await self.agent.text(update.effective_message.text or ""))

    async def on_button(self, update: Update, ctx: ContextTypes.DEFAULT_TYPE):
        if not await self._allowed(update):
            return
        q = update.callback_query
        await q.answer()
        try:
            await q.edit_message_reply_markup(None)
        except BadRequest:
            pass
        out = await self.agent.button(q.data)
        if out:
            await self._reply(update, out)

    # ---- lifecycle ---------------------------------------------------------
    def build(self) -> Application:
        if not self.s.telegram_token:
            raise SystemExit("TELEGRAM_BOT_TOKEN is not set. See README.md → Setup.")
        app = Application.builder().token(self.s.telegram_token).build()
        app.add_handler(MessageHandler(filters.COMMAND, self.on_command))
        app.add_handler(CallbackQueryHandler(self.on_button))
        app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, self.on_text))
        return app

    async def start(self, agent) -> None:
        self.agent = agent
        self.app = self.build()
        await self.app.initialize()
        try:
            await self.app.bot.set_my_commands(
                [BotCommand(n, d[:256]) for n, d in agent.command_names().items()][:100]
            )
        except Exception:
            log.warning("could not register Telegram command menu", exc_info=True)
        await self.app.start()
        await self.app.updater.start_polling(allowed_updates=["message", "callback_query"])
        agent.add_sender(self.send, ready=lambda: bool(agent.store.get(CHAT_KEY)))
        log.info("Telegram front end running")

    async def stop(self) -> None:
        if self.app:
            await self.app.updater.stop()
            await self.app.stop()
            await self.app.shutdown()
