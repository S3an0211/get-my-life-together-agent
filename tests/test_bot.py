"""Agent core + front-end helpers, without talking to Telegram or Discord."""

import asyncio
import json
from datetime import timedelta
from zoneinfo import ZoneInfo

from lifeagent.config import Settings
from lifeagent.core import Agent
from lifeagent.db import Store
from lifeagent.plugin import AgentContext, Registry, Reply, load_plugins


def make_agent(llm="none"):
    s = Settings()
    s.tz = ZoneInfo("Asia/Taipei")
    s.llm_backend = llm
    s.pc_watch = "off"
    return Agent(s, Store(":memory:"))


def run(coro):
    return asyncio.run(coro)


def test_plugins_load_and_pcwatch_respects_off():
    a = make_agent()
    names = [p.name for p in a.plugins.plugins]
    assert "expenses" in names and "pcwatch" not in names
    assert "spent" in a.command_names() and "add" in a.command_names()
    assert "/spent" in a.help_text()


def test_commands_route_to_core_and_plugins():
    a = make_agent()
    r = run(a.command("add", ["gym", "in", "2h"]))
    assert "gym" in r.text
    r = run(a.command("/spent", ["150", "lunch"]))
    assert "150" in r.text and "food" in r.text
    assert "Unknown command" in run(a.command("nope", [])).text


def test_buttons_and_snooze_reason_flow():
    a = make_agent()
    t = a.engine.add_task("taxes", a.now() - timedelta(minutes=5))
    for _ in range(2):
        run(a.button(f"t:snz:{t.id}:10m"))
    out = run(a.button(f"t:snz:{t.id}:10m"))
    assert "What's actually in the way" in out.text
    reply = run(a.text("too tired"))  # answer goes to the coach, not the router
    assert reply.buttons and "too tired" in a.store.get_task(t.id).snooze_reasons
    assert "done" in run(a.button(f"t:done:{t.id}")).text
    assert run(a.button("garbage")) is None


def test_router_actions_applied_including_plugin_action():
    a = make_agent("claude-cli")
    seen = {}

    async def fake_complete(system, prompt):
        seen["system"] = system
        return json.dumps({
            "actions": [
                {"type": "add_task", "title": "laundry", "when": "2026-12-01 20:00"},
                {"type": "log_expense", "amount": 80, "category": "food", "note": "boba"},
                {"type": "add_habit", "name": "lights out", "time": "00:30"},
                {"type": "complete_task", "id": 999},
            ],
            "reply": "On it.",
        })

    a.brain.complete = fake_complete
    out = run(a.text("laundry tonight, spent 80 on boba, lights out 12:30"))
    assert "log_expense" in seen["system"]  # plugin action advertised to Claude
    assert "laundry" in out.text and "80" in out.text and out.text.endswith("On it.")
    assert a.store.open_tasks()[0].due_at.astimezone(a.s.tz).strftime("%H:%M") == "20:00"


def test_push_fans_out_to_all_front_ends():
    a = make_agent()
    got = []

    async def s1(r):
        got.append(("one", r.text))

    async def s2(r):
        raise RuntimeError("down")  # one broken front end must not block the other

    async def s3(r):
        got.append(("three", r.text))

    for s in (s1, s2, s3):
        a.add_sender(s)
    run(a.push("hi"))
    assert got == [("one", "hi"), ("three", "hi")]


def test_tick_once_pushes_nudge_with_buttons():
    a = make_agent()
    a.engine.add_task("essay", a.now() - timedelta(minutes=1))
    sent = []

    async def sender(r: Reply):
        sent.append(r)

    a.add_sender(sender)
    a.s.quiet_start = a.s.quiet_end  # disable quiet hours for the test
    run(a.tick_once())
    nudges = [r for r in sent if r.buttons and "essay" in r.text]
    assert nudges and nudges[0].buttons[0][0][1].startswith("t:done:")


def test_plugin_filter():
    s = Settings()
    s.pc_watch = "off"
    ctx = AgentContext(Store(":memory:"), s, None, None, lambda: None)
    reg = load_plugins(ctx, only=["expenses"])
    assert [p.name for p in reg.plugins] == ["expenses"]
    assert isinstance(Registry().actions(), dict)


def test_discord_helpers():
    from lifeagent.frontends.discord import chunks, parse_command, to_discord_md
    assert to_discord_md("Time for: *write essay* now `3`") == "Time for: **write essay** now `3`"
    assert to_discord_md("5 * 3 = 15") == "5 * 3 = 15"
    assert parse_command("!add gym 18:00") == ("add", ["gym", "18:00"])
    assert parse_command("/Today") == ("today", [])
    assert parse_command("/ not a command") is None and parse_command("hello") is None
    parts = chunks("line\n" * 1000, 1900)
    assert all(len(p) <= 1900 for p in parts) and "".join(parts).count("line") == 1000


def test_telegram_frontend_builds():
    from lifeagent.frontends.telegram import TelegramFrontend, markup
    s = Settings()
    s.telegram_token = "123:abc"
    app = TelegramFrontend(s).build()
    assert len(app.handlers[0]) == 3
    assert markup([[("A", "x")]]).inline_keyboard[0][0].callback_data == "x"


def test_focus_is_core_command():
    a = make_agent()
    assert "Focus until" in run(a.command("focus", ["25"])).text
    assert a.store.get("focus_until")
    assert "ended" in run(a.command("unfocus", [])).text
