import asyncio
from datetime import datetime, time, timedelta
from zoneinfo import ZoneInfo

import pytest
from aiohttp.test_utils import TestClient, TestServer

from lifeagent import lockdown
from lifeagent.config import Settings
from lifeagent.db import Store
from lifeagent.plugin import AgentContext
from lifeagent.plugins.phone import PhonePlugin

TZ = ZoneInfo("Asia/Taipei")


def local(h, m, d=1):
    return datetime(2026, 12, d, h, m, tzinfo=TZ)


@pytest.fixture
def plugin():
    s = Settings()
    s.tz = TZ
    s.quiet_start, s.quiet_end = time(23, 30), time(7, 0)
    s.phone_enabled = True
    s.phone_token = "secret"
    clock = {"now": local(15, 0)}
    sent = []

    async def send(r):
        sent.append(r)

    ctx = AgentContext(Store(":memory:"), s, None, None, lambda: clock["now"], send=send)
    p = PhonePlugin(ctx)
    p.clock, p.sent = clock, sent
    return p


def test_usage_sessions_are_logged_and_capped(plugin):
    plugin.handle_event("app_open", "com.instagram.android", "Instagram", local(15, 0))
    plugin.handle_event("app_open", "com.android.chrome", "Chrome", local(15, 12))
    plugin.handle_event("screen_off", "", "", local(16, 30))  # chrome "open" 78 min -> capped at 30
    usage = {app: sec for _, app, sec in plugin.store.usage(local(15, 0).date(), "phone")}
    assert usage == {"instagram": 12 * 60, "chrome": 30 * 60}


def test_no_callout_or_block_without_lockdown(plugin):
    assert plugin.handle_event("app_open", "com.instagram.android", "Instagram", local(15, 0)) == []
    assert plugin.check("com.instagram.android", "Instagram", local(15, 0)) == {"block": False, "message": ""}


def test_overdue_task_calls_out_then_blocks_after_escalation(plugin):
    t = plugin.store.add_task("essay", local(14, 0))
    out = plugin.handle_event("app_open", "com.zhiliaoapp.musically", "TikTok", local(14, 30))
    assert out and "essay" in out[0].text and "30 min overdue" in out[0].text
    assert plugin.check("com.zhiliaoapp.musically", "TikTok", local(14, 30))["block"] is False
    plugin.store.update_task(t.id, nudge_level=2)
    res = plugin.check("com.zhiliaoapp.musically", "TikTok", local(14, 40))
    assert res["block"] is True and "Blocked" in res["message"]
    assert plugin.check("com.spotify.music", "Spotify", local(14, 40))["block"] is False


def test_focus_block_is_shared_with_pc(plugin):
    lockdown.start_focus(plugin.store, local(10, 0), 30)
    assert plugin.check("com.google.android.youtube", "YouTube", local(10, 10))["block"] is True
    assert plugin.check("com.google.android.youtube", "YouTube", local(10, 31))["block"] is False


def test_bedtime_unlocks_are_counted_and_called_out(plugin):
    out = plugin.handle_event("unlock", "", "", local(0, 40, d=2))
    assert "Put it down" in out[0].text
    assert plugin.handle_event("unlock", "", "", local(0, 42, d=2)) == []  # rate limited
    assert plugin._count("phone_late_unlocks", local(0, 42, d=2)) == 2
    assert plugin.check("com.instagram.android", "Instagram", local(0, 45, d=2))["block"] is True


def test_bedtime_webhook_fires_on_transitions(plugin):
    calls = []

    async def fake(url):
        calls.append(url)

    plugin._call_webhook = fake
    plugin.s.phone_webhook = "https://trigger.example/dev"
    run = asyncio.run
    run(plugin.tick(local(22, 0)))          # first tick records "off"
    run(plugin.tick(local(22, 1)))
    out = run(plugin.tick(local(23, 31)))   # into bedtime
    run(plugin.tick(local(23, 40)))
    run(plugin.tick(local(7, 1, d=2)))      # morning
    assert calls == ["https://trigger.example/dev/bedtime_off", "https://trigger.example/dev/bedtime_on",
                     "https://trigger.example/dev/bedtime_off"]
    assert out and "bedtime" in out[0].text


def test_http_endpoints(plugin):
    async def go():
        async with TestClient(TestServer(plugin.make_app())) as c:
            assert (await c.get("/phone/ping")).status == 401
            assert (await c.get("/phone/ping?token=wrong")).status == 401
            r = await c.get("/phone/ping", headers={"X-Token": "secret"})
            assert (await r.json()) == {"ok": True}

            plugin.store.add_task("essay", plugin.clock["now"] - timedelta(minutes=20))
            r = await c.post("/phone/event?token=secret",
                             json={"type": "app_open", "app": "com.instagram.android", "label": "Instagram"})
            assert r.status == 200
            await asyncio.sleep(0)  # let the call-out task run
            assert plugin.sent and "essay" in plugin.sent[0].text

            r = await c.get("/phone/check", params={"token": "secret", "app": "com.instagram.android",
                                                    "label": "Instagram"})
            assert (await r.json())["block"] is False  # overdue but not escalated yet
            assert "instagram" in plugin.store.get("phone_current")  # check doubles as app_open
            r = await c.post("/phone/event?token=secret", data={"type": "nonsense"})
            assert r.status == 400
            r = await c.get("/phone/state?token=secret")
            assert (await r.json())["lockdown"] == "overdue"

    asyncio.run(go())


def test_generated_token_is_stable(plugin):
    plugin.s.phone_token = ""
    tok = plugin.token()
    assert len(tok) > 20 and plugin.token() == tok


def test_commands(plugin):
    plugin.handle_event("app_open", "com.instagram.android", "Instagram", local(15, 0))
    plugin.clock["now"] = local(15, 20)
    plugin.handle_event("screen_off", "", "", local(15, 20))
    out = asyncio.run(plugin.cmd_phone([]))
    assert "20m" in out and "instagram" in out
    setup = asyncio.run(plugin.cmd_setup([]))
    assert "secret" in setup and "/phone/check" in setup
    assert "Phone today" in plugin.evening(local(21, 0))
