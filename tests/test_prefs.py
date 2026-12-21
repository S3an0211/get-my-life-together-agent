"""Settings changed from chat: /set, /reset, /ignore and their plain-text forms."""

import asyncio
from datetime import datetime, time
from zoneinfo import ZoneInfo

import pytest

from lifeagent import prefs
from lifeagent.config import Settings
from lifeagent.core import Agent
from lifeagent.db import Store
from lifeagent.pc import Sample, Watcher
from lifeagent.plugins.phone import PhonePlugin

TZ = ZoneInfo("Asia/Taipei")
BEDTIME = datetime(2026, 12, 20, 23, 45, tzinfo=TZ)


def run(coro):
    return asyncio.run(coro)


def settings():
    s = Settings()
    s.tz = TZ
    s.llm_backend = "none"
    s.pc_watch = "off"
    return s


def agent(store=None, s=None):
    return Agent(s or settings(), store or Store(":memory:"))


def test_set_persists_across_restart_and_reset_restores_env():
    store = Store(":memory:")
    a = agent(store)
    assert a.s.pc_block is False
    assert "pc_block** → on" in run(a.command("set", ["pc_block", "on"])).text.replace("*", "**")
    assert a.s.pc_block is True
    run(a.command("set", ["bedtime", "00:30"]))
    assert a.s.quiet_start == time(0, 30)

    b = agent(store)  # a restart reads .env again, then the saved changes
    assert b.s.pc_block is True and b.s.quiet_start == time(0, 30)
    assert "✏️" in run(b.command("settings", [])).text

    run(b.command("reset", ["pc_block"]))
    assert b.s.pc_block is False
    assert agent(store).s.pc_block is False


def test_bad_values_explain_themselves():
    a = agent()
    assert "on/off" in run(a.command("set", ["pc_block", "maybe"])).text
    assert "No setting" in run(a.command("set", ["volume", "11"])).text
    assert "23:30" in run(a.command("set", ["bedtime", "late"])).text
    assert a.s.pc_block is False


@pytest.mark.parametrize("raw,expected", [
    ("+discord", ["youtube", "discord"]),
    ("-youtube", []),
    ("netflix, twitch", ["netflix", "twitch"]),
    ("none", []),
])
def test_list_edits(raw, expected):
    assert prefs.parse(prefs.find("distractions"), raw, ["youtube"]) == expected


def test_time_parsing():
    p = prefs.find("bedtime")
    assert prefs.parse(p, "12:30am") == time(0, 30)
    assert prefs.parse(p, "11pm") == time(23, 0)


def test_aliases():
    assert prefs.find("blocking").name == "pc_block"
    assert prefs.find("PC blocking").name == "pc_block"
    assert prefs.find("quiet_start").name == "bedtime"


def test_plain_text_fallback_without_llm():
    a = agent()
    assert "pc_block" in run(a.text("turn on pc blocking")).text and a.s.pc_block
    run(a.text("turn bedtime lockout off"))
    assert a.s.bedtime_lockout is False
    assert "leave" in run(a.text("ignore Wallpaper Engine")).text
    assert a.s.ignored_apps == ["wallpaper engine"]
    run(a.text("unignore wallpaper_engine"))
    assert a.s.ignored_apps == []


def test_ignore_that_means_last_callout():
    a = agent()
    a.store.set("last_pc_hit", "some tool")
    run(a.command("ignore", ["that"]))
    assert a.s.ignored_apps == ["some tool"]
    assert "Already" in run(a.command("ignore", ["some_tool"])).text


def test_router_actions():
    a = agent()
    assert "on" in a.apply_action({"type": "set_setting", "name": "pc_block", "value": "on"})
    assert a.s.pc_block
    a.apply_action({"type": "ignore_app", "app": "rainmeter"})
    assert a.s.ignored_apps == ["rainmeter"]
    assert "⚠️" in a.apply_action({"type": "set_setting", "name": "nope", "value": "1"})
    assert "pc_block=on" in a.context_text() and "ignored=rainmeter" in a.context_text()


def test_ignored_background_app_is_left_alone():
    s = settings()
    w = Watcher(Store(":memory:"), s, probe=None)
    sample = Sample("Code", 0, "main.py", games=[("hollow_knight", "hollow knight")])
    d = w.decide(sample, BEDTIME)
    assert "hollow knight" in d.callout and "/ignore hollow knight" in d.callout
    assert "/set pc_block on" in d.callout
    assert w.store.get("last_pc_hit") == "hollow knight"

    s.ignored_apps = ["hollow_knight"]
    w.store.set("last_pc_callout", "")
    assert w.decide(sample, BEDTIME).callout is None


def test_ignored_foreground_app_is_left_alone():
    s = settings()
    s.ignored_apps = ["youtube"]
    w = Watcher(Store(":memory:"), s, probe=None)
    assert w.decide(Sample("chrome", 0, "lofi - YouTube - Google Chrome"), BEDTIME).callout is None


def test_wallpaper_engine_is_not_a_game():
    from lifeagent.pc import game_from_path
    assert game_from_path(r"C:\Steam\steamapps\common\wallpaper_engine\wallpaper64.exe") is None


def test_phone_respects_ignore_list():
    a = agent()
    phone = PhonePlugin(a.ctx)
    assert phone.matched("com.instagram.android", "Instagram")
    a.s.ignored_apps = ["instagram"]
    assert phone.matched("com.instagram.android", "Instagram") is None
