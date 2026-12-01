# Phone setup (Samsung S23 / Android)

The phone talks to the agent on your PC through a private **Tailscale** network, using **MacroDroid** for automation. Nothing is exposed to the internet.

What you get:

- Phone screen time per app, in `/phone`, `/screen` and the evening review
- A call-out in chat when you open a distracting app while a task is overdue, during `/focus`, or after bedtime
- **Blocking**: when a lockdown applies, opening Instagram/TikTok/YouTube/… bounces you to the home screen with a message
- Late-night unlock counting, and (optional) the phone switching to Do Not Disturb at bedtime

The rules are the same as on the PC (`lifeagent/lockdown.py`): a `/focus` block or bedtime blocks right away; an overdue task blocks once it has been ignored long enough (`LIFEAGENT_BLOCK_AFTER_LEVEL`, about 20 min by default) and only calls you out before that.

## 1. Tailscale (PC and phone)

1. Install Tailscale **inside WSL** (that's where the agent runs):
   ```bash
   curl -fsSL https://tailscale.com/install.sh | sh
   sudo tailscale up
   tailscale ip -4        # note this 100.x.y.z address
   ```
   WSL needs systemd for the daemon (`/etc/wsl.conf` → `[boot]` `systemd=true`, then `wsl --shutdown`).
2. Install **Tailscale** on the S23 from the Play Store and sign in with the same account.
3. On the S23: Settings → Apps → Tailscale → Battery → **Unrestricted**. Samsung kills background apps aggressively; without this the connection drops.

## 2. Turn on the phone plugin

In `.env`:

```env
LIFEAGENT_PHONE=1
LIFEAGENT_PHONE_PORT=8787
```

Restart the agent and send `/phonesetup` in chat. It replies with the base URL (your Tailscale IP) and a **token**. On the phone, open `http://100.x.y.z:8787/phone/ping?token=<token>` in the browser. You should see `{"ok": true}`.

Edit `LIFEAGENT_PHONE_DISTRACTIONS` to choose which apps count (matched against the package name and app name, e.g. `instagram,tiktok,musically,youtube,reddit,dcard`).

## 3. MacroDroid

Install **MacroDroid** from the Play Store, then set Settings → Apps → MacroDroid → Battery → **Unrestricted**, and grant it the permissions it asks for (usage access, accessibility for "Launch Home Screen", notifications).

In the URLs below, replace `BASE` with the base URL and `TOKEN` with the token from `/phonesetup`. Where an app name or package goes, use MacroDroid's **Magic Text** button (the `…` next to the URL field) to insert the triggering app's name and package; the exact names of those Magic Text entries vary by MacroDroid version.

### Macro 1: Gatekeeper (required)

- **Trigger:** Application Launched → select your distracting apps (Instagram, TikTok, YouTube, …)
- **Action:** HTTP Request
  - Method `GET`, URL: `BASE/phone/check?token=TOKEN&app=<app package>&label=<app name>`
  - Save the response body to a string variable, e.g. `agent_reply`
- **Action:** If `agent_reply` *contains* `"block": true`
  - Launch Home Screen
  - Popup message / notification with `agent_reply` (or a fixed "Blocked by your agent")
- End If

This one macro both reports the open (for screen time) and enforces the block.

### Macro 2: App closed (recommended, for accurate screen time)

- **Trigger:** Application Closed → the same apps
- **Action:** HTTP Request `GET BASE/phone/event?token=TOKEN&type=app_close&app=<app package>&label=<app name>`

### Macro 3: Screen and unlock (recommended)

- **Triggers:** Screen Off, Screen On, Device Unlocked
- **Actions:** one HTTP Request per trigger (use MacroDroid's "Trigger fired" constraint to pick which), with `type=screen_off`, `type=screen_on` or `type=unlock`:
  `GET BASE/phone/event?token=TOKEN&type=screen_off`

Screen off ends the current app's screen-time stretch. Unlocks during bedtime are counted and called out.

### Macro 4: Bedtime mode (optional)

- **Trigger:** Webhook (Url). MacroDroid shows a URL like `https://trigger.macrodroid.com/<device-id>/<identifier>`. Create two identifiers: `bedtime_on` and `bedtime_off`.
- **Actions:** for `bedtime_on`: Priority Mode / Do Not Disturb → on (and anything else you like: grayscale, lower brightness). For `bedtime_off`: Do Not Disturb → off.
- In `.env`: `LIFEAGENT_PHONE_WEBHOOK=https://trigger.macrodroid.com/<device-id>` (without the identifier). The agent calls `/bedtime_on` when quiet hours start and `/bedtime_off` when they end.

MacroDroid's free version allows 5 macros, which covers all four.

## Troubleshooting

- **401 bad token:** the token in the URL doesn't match `/phonesetup`.
- **Timeouts:** check Tailscale is connected on both sides, and battery optimization is off for Tailscale and MacroDroid.
- **Blocking never happens:** check `/phone` shows a lockdown. Overdue tasks only block after escalating; `/focus 30` is the quickest test.
- **Screen time looks off:** without Macro 2/3, an app's time runs until the next event (capped at 30 minutes per stretch).

## Privacy

The agent only learns which of the apps you selected were opened and when, plus screen on/off. Everything stays in `data/lifeagent.db` on your PC. Keep the token private, and never forward port 8787 on your router.
