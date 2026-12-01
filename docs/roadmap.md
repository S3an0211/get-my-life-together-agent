# Roadmap

Everything from the original wish list, mapped to a phase. Each new feature is a plugin (see plugins.md), so phases can be built in any order. The principle that shapes the order: **calendar blocks and alarms alone haven't worked**, so the agent has to see what I'm doing on the PC and phone and act on it. Reminders are the floor, not the product.

## Phase 1: core loop (this PR) ✅

- Framework: chat-agnostic core, Telegram + Discord front ends, plugin system for every feature
- Always-on server in WSL, reachable from the phone through Telegram/Discord (no ports opened)
- Tasks with natural time phrases, escalating nudges, snooze counting, "what's in the way?"
- Habits with check-ins and streaks; sleep tracked as a "lights out" habit + bedtime quiet hours
- PC watch: foreground app + idle time + running Steam/Epic/Riot games every minute, screen-time log, call-outs, opt-in closing of distracting apps during focus blocks / bedtime / escalated tasks
- Morning plan and evening review by Claude sub-agents
- Expense logging
- Claude brain via the `claude` CLI (plan limits), sub-agents run in parallel

## Phase 2: phone (Samsung S23)

The phone is where most drift happens. Android allows far more than iOS here.

- **Network:** Tailscale on PC (WSL) and phone, so the phone can reach the agent privately without opening ports.
- **Reporting:** a small HTTP endpoint on the agent; MacroDroid (or Tasker) posts "app opened / closed" and screen-on events → phone screen time in the same log as the PC.
- **Blocking:** MacroDroid macro "when a blocked app opens and agent says locked → go home + toast". The agent exposes `/phone/locked` so the macro can ask.
- **Bedtime:** the agent turns on Samsung Bedtime mode / Do Not Disturb through a MacroDroid webhook at lights-out and turns it off in the morning.
- Later, if MacroDroid is too limited: a tiny companion app using UsageStats + an Accessibility service.

## Phase 3: calendar and planning

- Google Calendar sync: read events so nudges and plans route around classes and meetings; write time blocks the planner proposes (with a confirm button).
- Weekly review sub-agent: patterns across snooze reasons, habit misses, screen time.

## Phase 4: health, workout and sleep coaching

- Workout plans and logging (`/workout`), progressive overload tracking.
- Sleep: bedtime/wake targets that shift gradually (15 min per few days), backed by phone bedtime mode and PC lockout.
- Optional data from Samsung Health / Health Connect via the phone automation.

## Phase 5: delegate work to Claude (you assign, it runs)

The goal is to make full use of the plan, but on work I choose. The agent never goes looking for work on its own.

- `/job <what to do>`: hand a task to a background Claude sub-agent; it runs while I do other things and reports back in chat when done.
- Several jobs at once via `Brain.run_many`, with a cap so they don't trip rate limits.
- `/jobs` to see what's running or queued, and cancel.
- Usage tracker for plan limits so I can see how much is left in the window and queue more if there's room.

## Phase 6: extras

- **Money:** budgets per category, purchase advice sub-agent ("do you need this?"), bargain finder for a watch list.
- **Music:** list and play favorites (Spotify API / YouTube Music on the PC).
- **News:** daily important-news digest.
- **Activation "as smooth as Siri":** Telegram voice messages → transcription → router; Android assistant shortcut or a home-screen widget that opens the bot chat.
