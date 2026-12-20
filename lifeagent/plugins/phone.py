"""Phone plugin (Samsung S23 / any Android) driven by MacroDroid over Tailscale.

The agent runs a small HTTP endpoint. MacroDroid macros on the phone:
  * report events:   POST /phone/event  {"type": "app_open", "app": "<package>", "label": "<name>"}
                     types: app_open, app_close, screen_on, screen_off, unlock
  * ask permission:  GET  /phone/check?app=<package>&label=<name>
                     -> {"block": true, "message": "..."}; the macro goes Home when block is true.
                     Also counts as an app_open event (add record=0 to skip).
  * health check:    GET  /phone/ping

Every request needs the token (header `X-Token: ...` or `?token=...`). Only expose the
port on your Tailscale network, never to the internet. See docs/phone-setup.md.

The same lockdown rules as the PC apply (lifeagent/lockdown.py): a /focus block, bedtime,
or an overdue task that has escalated far enough.
"""

from __future__ import annotations

import asyncio
import json
import logging
import secrets
import shutil
from datetime import datetime, timedelta

from .. import lockdown
from ..plugin import Command, Plugin, Reply
from ..prefs import is_ignored

log = logging.getLogger(__name__)

MAX_SESSION = timedelta(minutes=30)   # cap one usage stretch if an event got lost
CALLOUT_EVERY = timedelta(minutes=5)
EVENT_TYPES = {"app_open", "app_close", "screen_on", "screen_off", "unlock"}


def _hm(seconds: int) -> str:
    h, m = divmod(seconds // 60, 60)
    return f"{h}h{m:02d}m" if h else f"{m}m"


class PhonePlugin(Plugin):
    name = "phone"
    description = "Phone: screen time, call-outs and app blocking (MacroDroid)"
    tick_interval = 60

    def __init__(self, ctx, webhook_caller=None):
        super().__init__(ctx)
        self._runner = None
        self._call_webhook = webhook_caller or self._http_get

    def enabled(self) -> bool:
        return self.s.phone_enabled

    # ---- helpers -----------------------------------------------------------
    def token(self) -> str:
        if self.s.phone_token:
            return self.s.phone_token
        tok = self.store.get("phone_token")
        if not tok:
            tok = secrets.token_urlsafe(24)
            self.store.set("phone_token", tok)
        return tok

    def matched(self, app: str, label: str) -> str | None:
        if is_ignored(self.s, app, label):
            return None
        hay = f"{app}\n{label}".lower()
        if any(d in hay for d in self.s.phone_distractions):
            return label or app
        return None

    def _today(self, now: datetime):
        return now.astimezone(self.s.tz).date()

    def _bump(self, key: str, now: datetime) -> int:
        k = f"{key}:{self._today(now).isoformat()}"
        n = int(self.store.get(k, "0")) + 1
        self.store.set(k, str(n))
        return n

    def _count(self, key: str, now: datetime) -> int:
        return int(self.store.get(f"{key}:{self._today(now).isoformat()}", "0"))

    def _rate_ok(self, now: datetime) -> bool:
        last = self.store.get("last_phone_callout")
        if last and now - datetime.fromisoformat(last) < CALLOUT_EVERY:
            return False
        self.store.set("last_phone_callout", now.isoformat())
        return True

    def _close_session(self, now: datetime) -> None:
        cur = self.store.get("phone_current")
        if not cur:
            return
        data = json.loads(cur)
        since = datetime.fromisoformat(data["since"])
        seconds = int(min(max(now - since, timedelta(0)), MAX_SESSION).total_seconds())
        if seconds > 0:
            self.store.add_usage(self._today(since), "phone", data["label"], seconds)
        self.store.set("phone_current", "")

    # ---- core logic (pure enough to test without HTTP) ---------------------
    def handle_event(self, kind: str, app: str, label: str, now: datetime) -> list[Reply]:
        if kind not in EVENT_TYPES:
            raise ValueError(f"unknown event type {kind!r}")
        out: list[Reply] = []
        label = (label or app or "?").strip().lower()
        if kind in ("app_open", "app_close", "screen_off"):
            self._close_session(now)
        if kind == "app_open":
            self.store.set("phone_current", json.dumps({"app": app, "label": label, "since": now.isoformat()}))
            hit = self.matched(app, label)
            ld = lockdown.current(self.store, self.s, now) if hit else None
            if hit and ld and self._rate_ok(now):
                out.append(Reply("📱 " + ld.message(hit, self.s.tz, now)))
        elif kind in ("unlock", "screen_on") and lockdown.is_bedtime(self.s, now):
            n = self._bump("phone_late_unlocks", now) if kind == "unlock" else self._count("phone_late_unlocks", now)
            if kind == "unlock" and self._rate_ok(now):
                local = now.astimezone(self.s.tz)
                out.append(Reply(f"🌙 {local:%H:%M}, phone unlocked ({n}× tonight). Put it down and go to sleep."))
        return out

    def check(self, app: str, label: str, now: datetime) -> dict:
        hit = self.matched(app, label)
        if not hit:
            return {"block": False, "message": ""}
        ld = lockdown.current(self.store, self.s, now)
        if not ld:
            return {"block": False, "message": ""}
        msg = ld.message(hit, self.s.tz, now).replace("*", "")
        if ld.block:
            self._bump("phone_blocked", now)
            return {"block": True, "message": msg + " Blocked."}
        return {"block": False, "message": msg}

    # ---- HTTP --------------------------------------------------------------
    def make_app(self):
        from aiohttp import web

        @web.middleware
        async def auth(request, handler):
            given = request.headers.get("X-Token") or request.query.get("token", "")
            if not secrets.compare_digest(given, self.token()):
                return web.json_response({"error": "bad token"}, status=401)
            return await handler(request)

        async def params(request) -> dict:
            data = dict(request.query)
            if request.can_read_body:
                try:
                    body = await request.json()
                    if isinstance(body, dict):
                        data.update({k: str(v) for k, v in body.items()})
                except Exception:
                    data.update({k: str(v) for k, v in (await request.post()).items()})
            return data

        async def ping(request):
            return web.json_response({"ok": True})

        async def event(request):
            p = await params(request)
            try:
                replies = self.handle_event(p.get("type", ""), p.get("app", ""), p.get("label", ""),
                                            self.ctx.now())
            except ValueError as e:
                return web.json_response({"error": str(e)}, status=400)
            if self.ctx.send:
                for r in replies:
                    asyncio.create_task(self.ctx.send(r))
            return web.json_response({"ok": True})

        async def check(request):
            p = await params(request)
            now = self.ctx.now()
            app, label = p.get("app", ""), p.get("label", "")
            result = self.check(app, label, now)
            # Asking to open an app is also an "app opened" event, so one macro does both
            # (pass record=0 to skip). A blocked open isn't counted as usage.
            if p.get("record", "1") != "0" and not result["block"]:
                for r in self.handle_event("app_open", app, label, now):
                    if self.ctx.send:
                        asyncio.create_task(self.ctx.send(r))
            return web.json_response(result)

        async def state(request):
            now = self.ctx.now()
            ld = lockdown.current(self.store, self.s, now)
            return web.json_response({
                "lockdown": ld.kind if ld else None,
                "block": bool(ld and ld.block),
                "bedtime": lockdown.is_bedtime(self.s, now),
            })

        app = web.Application(middlewares=[auth])
        app.router.add_get("/phone/ping", ping)
        app.router.add_post("/phone/event", event)
        app.router.add_get("/phone/event", event)  # some automation apps only do GET easily
        app.router.add_get("/phone/check", check)
        app.router.add_get("/phone/state", state)
        return app

    async def start(self) -> None:
        from aiohttp import web

        self._runner = web.AppRunner(self.make_app(), access_log=None)
        await self._runner.setup()
        await web.TCPSite(self._runner, self.s.phone_bind, self.s.phone_port).start()
        log.info("phone endpoint listening on %s:%s", self.s.phone_bind, self.s.phone_port)

    async def stop(self) -> None:
        if self._runner:
            await self._runner.cleanup()

    # ---- bedtime mode on the phone ------------------------------------------
    async def _http_get(self, url: str) -> None:
        import httpx

        async with httpx.AsyncClient(timeout=15) as client:
            r = await client.get(url)
            r.raise_for_status()

    async def tick(self, now: datetime) -> list[Reply]:
        if not self.s.phone_webhook:
            return []
        state = "on" if lockdown.is_bedtime(self.s, now) else "off"
        if self.store.get("phone_bedtime_state") == state:
            return []
        try:
            await self._call_webhook(f"{self.s.phone_webhook}/bedtime_{state}")
        except Exception as e:
            log.warning("phone bedtime webhook failed: %s", e)
            return []  # try again next tick
        self.store.set("phone_bedtime_state", state)
        return [Reply("🌙 Phone switched to bedtime mode. Good night.")] if state == "on" else []

    # ---- chat ----------------------------------------------------------------
    def commands(self):
        return {
            "phone": Command(self.cmd_phone, "/phone  phone screen time and what's blocked right now"),
            "phonesetup": Command(self.cmd_setup, "/phonesetup  address and token for MacroDroid"),
        }

    def _usage_lines(self, now: datetime, top: int = 6) -> tuple[int, list[str]]:
        rows = self.store.usage(self._today(now), "phone")
        total = sum(sec for _, _, sec in rows)
        lines = []
        for _, app, sec in rows[:top]:
            flag = " ⚠️" if self.matched(app, app) else ""
            lines.append(f"{_hm(sec)}  {app}{flag}")
        return total, lines

    async def cmd_phone(self, args: list[str]) -> str:
        now = self.ctx.now()
        total, lines = self._usage_lines(now)
        ld = lockdown.current(self.store, self.s, now)
        status = (f"lockdown: {ld.kind} ({'blocking' if ld.block else 'call-outs only'})"
                  if ld else "no lockdown")
        out = [f"📱 *Phone today: {_hm(total)}* · {status}"]
        out += lines or ["No phone activity reported yet. See /phonesetup."]
        blocked, late = self._count("phone_blocked", now), self._count("phone_late_unlocks", now)
        if blocked or late:
            out.append(f"Blocked opens: {blocked} · late-night unlocks: {late}")
        return "\n".join(out)

    async def cmd_setup(self, args: list[str]) -> str:
        ip = await self._tailscale_ip()
        host = ip or "<your PC's Tailscale IP>"
        base = f"http://{host}:{self.s.phone_port}"
        return (
            "📱 *Phone setup* (full guide: docs/phone-setup.md)\n"
            f"Base URL: `{base}`\n"
            f"Token: `{self.token()}`\n\n"
            f"Test from the phone's browser: `{base}/phone/ping?token=<token>`\n"
            f"Events: POST `{base}/phone/event` JSON type/app/label\n"
            f"Gatekeeper: GET `{base}/phone/check?app=[app_package]&label=[app_name]`\n"
            "Keep the token private; anyone with it can read your app usage."
        )

    async def _tailscale_ip(self) -> str | None:
        if not shutil.which("tailscale"):
            return None
        try:
            proc = await asyncio.create_subprocess_exec(
                "tailscale", "ip", "-4", stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
            out, _ = await asyncio.wait_for(proc.communicate(), 5)
            return out.decode().split()[0] if out.strip() else None
        except Exception:
            return None

    def context(self, now: datetime) -> str:
        total, lines = self._usage_lines(now, 4)
        return f"Phone screen time today: {_hm(total)} ({'; '.join(lines)})" if total else ""

    def evening(self, now: datetime) -> str:
        total, lines = self._usage_lines(now, 5)
        if not total:
            return ""
        out = [f"📱 *Phone today: {_hm(total)}*"] + lines
        blocked, late = self._count("phone_blocked", now), self._count("phone_late_unlocks", now)
        if blocked or late:
            out.append(f"Blocked opens: {blocked} · late-night unlocks: {late}")
        return "\n".join(out)


PLUGIN = PhonePlugin
