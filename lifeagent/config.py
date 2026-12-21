"""Settings, loaded from environment variables (or a .env file next to the repo)."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from datetime import time
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parent.parent


def _load_dotenv(path: Path) -> None:
    """Tiny .env loader so we don't need python-dotenv. Existing env wins."""
    if not path.exists():
        return
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


def _hhmm(value: str) -> time:
    h, m = value.split(":")
    return time(int(h), int(m))


def _bool(value: str) -> bool:
    return value.strip().lower() in ("1", "true", "yes", "on")


def _minutes_list(value: str) -> list[int]:
    return [int(v) for v in value.split(",") if v.strip()]


@dataclass
class Settings:
    # Which chat front ends to run: any of telegram, discord.
    frontends: list[str] = field(default_factory=lambda: ["telegram"])
    telegram_token: str = ""
    allowed_user_id: int | None = None
    discord_token: str = ""
    discord_allowed_user_id: int | None = None
    tz: ZoneInfo = field(default_factory=lambda: ZoneInfo("Asia/Taipei"))
    db_path: Path = ROOT / "data" / "lifeagent.db"
    morning_time: time = time(7, 30)
    evening_time: time = time(22, 0)
    quiet_start: time = time(23, 30)
    quiet_end: time = time(7, 0)
    # Minutes between repeat nudges at each escalation level (last value repeats).
    nudge_intervals: list[int] = field(default_factory=lambda: [10, 10, 15, 20, 30])
    # After this many snoozes on one task the agent asks for a reason.
    snooze_reason_after: int = 2
    # LLM brain: "claude-cli" (uses your Claude plan via the `claude` CLI),
    # "anthropic" (API key), or "none" (rule-based only).
    llm_backend: str = "claude-cli"
    llm_model: str = "sonnet"
    claude_bin: str = "claude"
    anthropic_api_key: str = ""
    llm_timeout: int = 120
    # Which plugins to load (lifeagent/plugins/*). None = all of them.
    plugins: list[str] | None = None
    # PC watcher (Windows side, reached from WSL). "auto" = on if powershell.exe is reachable.
    pc_watch: str = "auto"
    # Matched case-insensitively against the foreground process name and window title.
    distractions: list[str] = field(default_factory=lambda: [
        "youtube", "netflix", "twitch", "reddit", "instagram", "facebook", "tiktok",
        "steam", "epicgameslauncher", "leagueclient", "league of legends", "valorant",
    ])
    # Never called out or closed, on PC or phone, even if they look like a game or distraction.
    # Matched against process name, window title, game folder and app label, ignoring case,
    # spaces and underscores. Editable from chat with /ignore and /unignore.
    ignored_apps: list[str] = field(default_factory=list)
    # Actually close distracting apps (otherwise: watch and call out only).
    pc_block: bool = False
    # Escalation level an overdue task must reach before blocking kicks in.
    block_after_level: int = 2
    # Let browsers be closed when a distracting *tab* is in front (harsh; off by default).
    pc_block_browsers: bool = False
    # After bedtime (quiet_start), treat distractions as blocked too.
    bedtime_lockout: bool = True
    # Phone plugin: an HTTP endpoint the phone (MacroDroid) talks to, over Tailscale.
    phone_enabled: bool = False
    phone_bind: str = "0.0.0.0"
    phone_port: int = 8787
    phone_token: str = ""  # empty = generate one and keep it in the database
    # Matched case-insensitively against the Android package name and app label.
    phone_distractions: list[str] = field(default_factory=lambda: [
        "instagram", "tiktok", "musically", "youtube", "facebook", "katana", "reddit", "twitter",
        "threads", "netflix", "twitch", "dcard", "shopee",
    ])
    # MacroDroid webhook base, e.g. https://trigger.macrodroid.com/<device-id>
    # The agent calls <base>/bedtime_on and <base>/bedtime_off at the edges of quiet hours.
    phone_webhook: str = ""

    @classmethod
    def from_env(cls) -> "Settings":
        _load_dotenv(ROOT / ".env")
        e = os.environ
        s = cls()
        s.frontends = [f.strip().lower() for f in e.get("LIFEAGENT_FRONTENDS", "telegram").split(",") if f.strip()]
        s.telegram_token = e.get("TELEGRAM_BOT_TOKEN", "")
        uid = e.get("TELEGRAM_ALLOWED_USER_ID", "").strip()
        s.allowed_user_id = int(uid) if uid else None
        s.discord_token = e.get("DISCORD_BOT_TOKEN", "")
        duid = e.get("DISCORD_ALLOWED_USER_ID", "").strip()
        s.discord_allowed_user_id = int(duid) if duid else None
        s.tz = ZoneInfo(e.get("LIFEAGENT_TZ", "Asia/Taipei"))
        if e.get("LIFEAGENT_DB"):
            s.db_path = Path(e["LIFEAGENT_DB"])
        s.morning_time = _hhmm(e.get("LIFEAGENT_MORNING", "07:30"))
        s.evening_time = _hhmm(e.get("LIFEAGENT_EVENING", "22:00"))
        s.quiet_start = _hhmm(e.get("LIFEAGENT_QUIET_START", "23:30"))
        s.quiet_end = _hhmm(e.get("LIFEAGENT_QUIET_END", "07:00"))
        if e.get("LIFEAGENT_NUDGE_INTERVALS"):
            s.nudge_intervals = _minutes_list(e["LIFEAGENT_NUDGE_INTERVALS"])
        s.snooze_reason_after = int(e.get("LIFEAGENT_SNOOZE_REASON_AFTER", "2"))
        s.llm_backend = e.get("LIFEAGENT_LLM", "claude-cli")
        s.llm_model = e.get("LIFEAGENT_MODEL", "sonnet")
        s.claude_bin = e.get("CLAUDE_BIN", "claude")
        s.anthropic_api_key = e.get("ANTHROPIC_API_KEY", "")
        s.llm_timeout = int(e.get("LIFEAGENT_LLM_TIMEOUT", "120"))
        pl = e.get("LIFEAGENT_PLUGINS", "all").strip()
        s.plugins = None if pl in ("", "all") else [p.strip() for p in pl.split(",") if p.strip()]
        s.pc_watch = e.get("LIFEAGENT_PC_WATCH", "auto")
        if e.get("LIFEAGENT_DISTRACTIONS"):
            s.distractions = [d.strip().lower() for d in e["LIFEAGENT_DISTRACTIONS"].split(",") if d.strip()]
        if e.get("LIFEAGENT_IGNORE"):
            s.ignored_apps = [d.strip().lower() for d in e["LIFEAGENT_IGNORE"].split(",") if d.strip()]
        s.pc_block = _bool(e.get("LIFEAGENT_PC_BLOCK", "0"))
        s.block_after_level = int(e.get("LIFEAGENT_BLOCK_AFTER_LEVEL", "2"))
        s.pc_block_browsers = _bool(e.get("LIFEAGENT_PC_BLOCK_BROWSERS", "0"))
        s.bedtime_lockout = _bool(e.get("LIFEAGENT_BEDTIME_LOCKOUT", "1"))
        s.phone_enabled = _bool(e.get("LIFEAGENT_PHONE", "0"))
        s.phone_bind = e.get("LIFEAGENT_PHONE_BIND", "0.0.0.0")
        s.phone_port = int(e.get("LIFEAGENT_PHONE_PORT", "8787"))
        s.phone_token = e.get("LIFEAGENT_PHONE_TOKEN", "")
        if e.get("LIFEAGENT_PHONE_DISTRACTIONS"):
            s.phone_distractions = [d.strip().lower() for d in e["LIFEAGENT_PHONE_DISTRACTIONS"].split(",") if d.strip()]
        s.phone_webhook = e.get("LIFEAGENT_PHONE_WEBHOOK", "").rstrip("/")
        return s
