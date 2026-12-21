# get-my-life-together-agent

A personal accountability agent that runs on my PC (WSL) and talks to me on Telegram and/or Discord. It doesn't just remind; it keeps asking until things are done, watches what I'm actually doing on the PC, and steps in when I drift.

Calendar blocks and alarms alone never worked for me, so this is built around **follow-through**: escalating nudges, honest snooze tracking, screen-time and game awareness, and (opt-in) closing distracting apps.

## How it's built

```
              Telegram ─┐                 ┌─ plugins/expenses.py
  phone / PC            ├─ front ends ─ Agent core ─┤─ plugins/pcwatch.py   (Windows via WSL)
              Discord ──┘   (frontends/)  (core.py)   ├─ plugins/phone.py     (Android via MacroDroid + Tailscale)
                                                          └─ plugins/…  music, news, calendar (next)
                                              │
                         engine.py: tasks, nudges, habits, morning/evening
                         brain.py:  Claude sub-agents via your `claude` CLI login
```

- **Core** (`core.py`, `engine.py`): tasks, escalation, habits, daily rhythm. Knows nothing about chat apps.
- **Front ends** (`frontends/`): Telegram and Discord today. Pick one or both; nudges go to all.
- **Plugins** (`plugins/`): every feature beyond the core. See [docs/plugins.md](docs/plugins.md) to add one.
- **Brain** (`brain.py`, `agents/*.md`): Claude sub-agents (`router`, `planner`, `coach`, `reviewer`). Uses the **`claude` CLI you're logged into**, so it spends your Claude plan rather than API credits. `Brain.run_many` runs several in parallel.

## What it does today (v0.1)

| Area | What happens |
|---|---|
| **Tasks** | `/add essay tomorrow 3pm` or just text "remind me to do laundry tonight". When due you get a nudge with **Done / Doing it / Snooze / Tomorrow / Drop** buttons. |
| **Insistence** | Ignored nudges repeat every 10→30 min and escalate in tone. Snoozes are counted; after 2 it asks *what's actually in the way* and the coach answers with one tiny next step. |
| **PC watch** | Every minute: which Windows app is in front, idle time, and which **games are running** (anything launched from Steam, Epic or Riot library folders, detected by name even when alt-tabbed). If a task is overdue and you're on a game or a distracting site, it calls you out. With blocking on, it closes the game/app during `/focus`, after bedtime, or once a task has escalated. |
| **Phone** | Opt-in (`LIFEAGENT_PHONE=1`). MacroDroid on the phone reports app opens and asks the agent before a distracting app opens; during a lockdown it bounces you to the home screen. Phone screen time, late-night unlock counts, optional Do Not Disturb at bedtime. Setup: [docs/phone-setup.md](docs/phone-setup.md). |
| **Habits** | `/habit lights out 00:30`, `/habit gym 07:00 024` (Mon/Wed/Fri). Check-ins with Done/Skip, streaks 🔥, unanswered = missed. |
| **Sleep** | Quiet hours = bedtime: no nudges, and games/distractions on the PC are called out (or closed). |
| **Daily rhythm** | Morning plan by Claude; evening review with done vs missed, screen time, spending and one change for tomorrow. |
| **Money** | `/spent 150 lunch`, `/money` for the last 7 days by category. |

Discord isn't treated as a distraction (it's also where coworking happens); the games you launch from it are.

**Lockdown rules** are shared by PC and phone: a `/focus` block or bedtime blocks right away; an overdue task calls you out, then blocks once it has been ignored long enough.

See [docs/roadmap.md](docs/roadmap.md) for calendar, coaching, music, news, deals and voice.

## Setup (WSL)

```bash
cd ~/get-my-life-together-agent
cp .env.example .env
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
claude -p "hi"     # make sure Claude Code is logged in inside WSL; the agent uses it
```

Then set up one or both front ends and list them in `.env`, e.g. `LIFEAGENT_FRONTENDS=telegram,discord`.

**Telegram**
1. Message [@BotFather](https://t.me/BotFather) → `/newbot` → put the token in `TELEGRAM_BOT_TOKEN`.
2. Start the agent (`.venv/bin/python -m lifeagent`), send `/start` to your bot; it replies with your user id. Put it in `TELEGRAM_ALLOWED_USER_ID` and restart.

**Discord**
1. [discord.com/developers/applications](https://discord.com/developers/applications) → New Application → **Bot** → Reset Token → put it in `DISCORD_BOT_TOKEN`. On the same page enable **Message Content Intent**.
2. **OAuth2 → URL Generator** → scope `bot` → open the URL and add it to any server you're in (needed so you can DM it).
3. Start the agent and DM the bot anything; it replies with your user id. Put it in `DISCORD_ALLOWED_USER_ID` and restart. Commands work as `/add …` or `!add …` in the DM.

Both bots ignore everyone except you.

**Run it always-on.** `./scripts/run.sh` keeps it running and restarts on crash. To start it at Windows logon (this also keeps WSL alive), run once in PowerShell (check your distro name with `wsl -l`):

```powershell
powershell -ExecutionPolicy Bypass -File \\wsl$\Ubuntu\home\<you>\get-my-life-together-agent\scripts\windows\install-startup.ps1 -Distro Ubuntu
```

### Turning on PC blocking

PC watch is on automatically when `powershell.exe` is reachable from WSL (default WSL interop). It only **calls you out** until you opt in:

```env
LIFEAGENT_PC_BLOCK=1           # close games and distracting apps
LIFEAGENT_PC_BLOCK_BROWSERS=0  # set 1 to also close the browser when a distracting tab is in front
LIFEAGENT_DISTRACTIONS=youtube,netflix,twitch,reddit,instagram,tiktok
```

Blocking only fires during a `/focus` block, after bedtime (`LIFEAGENT_BEDTIME_LOCKOUT`), or when an overdue task has reached escalation level `LIFEAGENT_BLOCK_AFTER_LEVEL` (default 2, about 20 minutes of ignoring it).

## Changing settings from chat

You don't have to edit `.env` and restart. From Discord or Telegram:

```
/settings                       everything I can change, with current values
/set pc_block on                start closing distracting apps
/set bedtime 00:30              move quiet hours
/set distractions +discord      add to (or -remove from) a list
/reset pc_block                 back to the .env value
/ignore wallpaper_engine        never call out or close it (PC and phone)
/ignore that                    whatever I last called out
/unignore wallpaper_engine
```

Plain text works too: "turn on pc blocking", "ignore that, it's just running in the background". Changes are saved in the database and survive restarts; `.env` only sets the starting values.

## Commands

```
/add <task> [when]   /today   /tasks   /done <id>   /drop <id>   /snooze <id> [10m|30m|1h]
/plan                Claude plans the rest of your day
/habit <name> <HH:MM> [days]   /habits   /unhabit <id>
/spent <amount> <note> [#cat]  /money [days]
/focus [min]   /unfocus   /screen
/phone   /phonesetup
/settings   /set <name> <value>   /reset <name>   /ignore <app>   /unignore <app>
/review
```

Time phrases: `in 20m`, `in 2h`, `at 18:30`, `6pm`, `tonight`, `tomorrow 9am`, `fri 10am`, `noon`.

## Development

```bash
.venv/bin/pip install -r requirements-dev.txt
.venv/bin/pytest -q
```
