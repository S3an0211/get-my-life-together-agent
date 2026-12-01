from datetime import datetime, time, timedelta
from zoneinfo import ZoneInfo

import pytest

from lifeagent.config import Settings
from lifeagent.db import Store
from lifeagent.pc import Sample, Watcher, parse_sample

TZ = ZoneInfo("Asia/Taipei")


def local(h, m, d=1):
    return datetime(2026, 12, d, h, m, tzinfo=TZ)


class FakeProbe:
    def __init__(self, sample):
        self._sample = sample
        self.closed = []

    def available(self):
        return True

    async def sample(self):
        return self._sample

    async def close(self, process):
        self.closed.append(process)
        return True


@pytest.fixture
def settings():
    s = Settings()
    s.tz = TZ
    s.quiet_start, s.quiet_end = time(23, 30), time(7, 0)
    return s


def make(settings, sample):
    return Watcher(Store(":memory:"), settings, FakeProbe(sample))


def test_parse_sample():
    s = parse_sample("FG\tchrome\t3\tC:\\chrome.exe\tFunny cats - YouTube - Google Chrome\r\n")
    assert s == Sample("chrome", 3, "Funny cats - YouTube - Google Chrome", "C:\\chrome.exe")
    assert s.is_browser and s.app_label == "youtube"
    assert parse_sample("") is None
    assert parse_sample("FG\tCode\t0\t\t").app_label == "code"


def test_no_callout_without_overdue_task(settings):
    w = make(settings, Sample("steam", 0, "Steam"))
    assert w.decide(w.probe._sample, local(15, 0)).callout is None
    assert w.store.usage(local(15, 0).date())[0][1:] == ("steam", 60)


def test_callout_when_overdue_and_rate_limited(settings):
    w = make(settings, Sample("chrome", 0, "x - YouTube - Google Chrome"))
    w.store.add_task("essay", local(14, 0))
    d = w.decide(w.probe._sample, local(14, 30))
    assert d.callout and "essay" in d.callout and d.close is None
    assert w.decide(w.probe._sample, local(14, 31)).callout is None
    assert w.decide(w.probe._sample, local(14, 36)).callout is not None


def test_blocks_only_when_enabled_and_escalated(settings):
    settings.pc_block = True
    w = make(settings, Sample("steam", 0, "Steam"))
    t = w.store.add_task("essay", local(14, 0))
    assert w.decide(w.probe._sample, local(14, 5)).close is None  # level 0
    w.store.update_task(t.id, nudge_level=2)
    assert w.decide(w.probe._sample, local(14, 40)).close == "steam"


def test_browser_not_closed_unless_allowed(settings):
    settings.pc_block = True
    w = make(settings, Sample("chrome", 0, "a - YouTube - Google Chrome"))
    w.start_focus(local(10, 0), 60)
    assert w.decide(w.probe._sample, local(10, 10)).close is None
    settings.pc_block_browsers = True
    assert w.decide(w.probe._sample, local(10, 20)).close == "chrome"


def test_bedtime_lockout(settings):
    settings.pc_block = True
    w = make(settings, Sample("LeagueClient", 0, "League of Legends"))
    d = w.decide(w.probe._sample, local(0, 30, d=2))
    assert "bedtime" in d.callout and d.close == "LeagueClient"


def test_idle_is_ignored(settings):
    w = make(settings, Sample("steam", 600, "Steam"))
    w.start_focus(local(10, 0), 60)
    assert w.decide(w.probe._sample, local(10, 10)).callout is None
    assert w.store.usage(local(10, 10).date()) == []


async def _step(w, now):
    return await w.step(now)


def test_step_closes_via_probe(settings):
    import asyncio
    settings.pc_block = True
    w = make(settings, Sample("steam", 0, "Steam"))
    w.start_focus(local(10, 0), 30)
    asyncio.run(_step(w, local(10, 5)))
    assert w.probe.closed == ["steam"]
    w.stop_focus()
    assert w.focus_until() is None
    assert "Screen time" in w.usage_report(local(10, 6))
    assert timedelta  # keep import used


def test_steam_game_detected_foreground_and_background(settings):
    raw = ("FG\teldenring\t0\tD:\\SteamLibrary\\steamapps\\common\\ELDEN RING\\Game\\eldenring.exe\tELDEN RING\r\n"
           "GAME\teldenring\tD:\\SteamLibrary\\steamapps\\common\\ELDEN RING\\Game\\eldenring.exe\r\n")
    s = parse_sample(raw)
    assert s.game == "elden ring" and s.app_label == "game: elden ring"
    assert s.games == [("eldenring", "elden ring")]

    settings.pc_block = True
    w = make(settings, s)
    w.start_focus(local(10, 0), 60)
    d = w.decide(s, local(10, 5))
    assert "elden ring" in d.callout and d.close == "eldenring"

    # Alt-tabbed to VS Code while the game keeps running.
    bg = parse_sample("FG\tCode\t0\tC:\\Code.exe\tmain.py\n"
                      "GAME\tVALORANT-Win64-Shipping\tC:\\Riot Games\\VALORANT\\live\\VALORANT.exe\n"
                      "GAME\tRiotClientServices\tC:\\Riot Games\\Riot Client\\RiotClientServices.exe\n")
    assert bg.games == [("VALORANT-Win64-Shipping", "valorant")]
    d = w.decide(bg, local(10, 20))
    assert "background" in d.callout and d.close == "VALORANT-Win64-Shipping"
    assert "game: elden ring" in w.usage_report(local(10, 21))
