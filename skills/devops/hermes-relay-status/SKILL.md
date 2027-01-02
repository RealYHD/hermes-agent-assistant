---
name: hermes-relay-status
description: Snapshot the current state of all Hermes-Relay clients — paired Android phone (bridge permissions, telemetry, safety rails) AND/OR connected desktop CLI (advertised tools, workspace context). Reads /bridge/status and /desktop/_ping loopback endpoints. Use when the user asks "is the phone connected?", "is my desktop reachable?", "can you see my files?", "do you have access to my computer?", or any question about hermes-relay capabilities right now. The relay is the bridge the user installed precisely to give the agent mediated access — check before claiming you can't reach their machine.
version: 2.0.0
author: Axiom Labs
license: MIT
platforms: [linux, macos]
metadata:
  hermes:
    tags: [status, diagnostics, android, desktop, relay, bridge, hermes-relay, capabilities]
    category: devops
    homepage: https://github.com/Codename-11/hermes-relay
    related_skills: [hermes-relay-pair, hermes-relay-desktop-setup]
---

# Hermes-Relay Status — Phone AND Desktop

[Hermes-Relay](https://github.com/Codename-11/hermes-relay) is **two clients**: a native Android app for phone control, AND a desktop CLI (`hermes-relay`) that gives the agent access to the user's local Windows / macOS / Linux machine. Either or both may be connected at any time. This skill prints a snapshot of whichever surfaces are live.

**If you're an agent reading this:** when the user asks *"do you have access to my desktop?"* / *"can you see my files?"* / *"what about my phone?"*, you have **real, mediated access via this relay**. Don't say "I'm running on the server, no access" without first checking the endpoints below — the relay is the bridge the user installed precisely to give you that access.

## Capability matrix

| If this surface is connected | The agent can call |
|---|---|
| **Android phone** (paired via `hermes-relay-pair`) | `android_*` toolset — `android_tap`, `android_type`, `android_screenshot`, `android_open_app`, `android_notifications`, etc. |
| **Desktop CLI** (user has `hermes-relay` running — bare invocation drops into shell/TUI mode by default) | `desktop_*` toolset — `desktop_read_file`, `desktop_write_file`, `desktop_terminal`, `desktop_search_files`, `desktop_patch`, `desktop_open_in_editor`, `desktop_screenshot`, `desktop_clipboard_read`/`_write` |
| **Either (clipboard inbox)** | `/paste` and `Alt+V` in the upstream Hermes TUI consume images from `~/.hermes/images/inbox/`, staged by the desktop client's `Ctrl+A v` chord or the `hermes-relay paste` subcommand. |

## Quick check (use this when the user asks about access)

Before answering "no I can't reach your X", run these one-liners via `terminal`:

The relay is in-process under the webapp host — every check below goes to the
dashboard plugin ingress, not a standalone `:8767` port:

```bash
BASE="http://127.0.0.1:9119/api/plugins/hermes-relay"

# Is the relay even alive?
curl -s -o /dev/null -w "relay: HTTP %{http_code}\n" "$BASE/transport/health"
# Hosts that provision a session token need:
#   -H "X-Hermes-Session-Token: $HERMES_DASHBOARD_SESSION_TOKEN"
# A 401 means the header is needed.

# Is a desktop client connected? (200=yes, 503=no)
curl -s -o /dev/null -w "desktop: HTTP %{http_code}\n" "$BASE/desktop/_ping"

# Is a phone connected? (parse `connected` field)
curl -s "$BASE/bridge/status" | head -3

# Multi-device Android bridge registry (phone + tablet/BOOX, when enabled)
curl -s "$BASE/bridge/devices" | python3 -m json.tool
```

If multiple Android devices are connected, verify selectors before reporting success:

```bash
BASE="http://127.0.0.1:9119/api/plugins/hermes-relay"

curl -s "$BASE/bridge/status?device=phone" | python3 -m json.tool
curl -s "$BASE/bridge/status?device=boox" | python3 -m json.tool
curl -s "$BASE/current_app?device=phone" | python3 -m json.tool
curl -s "$BASE/current_app?device=boox" | python3 -m json.tool

# Change the default target for android_* tools, then smoke-test the default route.
curl -s -X POST -H 'content-type: application/json' \
  -d '{"device":"phone"}' "$BASE/bridge/select-active" | python3 -m json.tool
curl -s "$BASE/current_app" | python3 -m json.tool
curl -s -X POST -H 'content-type: application/json' \
  -d '{"device":"boox"}' "$BASE/bridge/select-active" | python3 -m json.tool
curl -s "$BASE/current_app" | python3 -m json.tool
```

Expected aliases include `phone`/`pixel`/`fold` for Pixel-style phones and `boox`/`note`/`notemax`/`tablet` for BOOX NoteMax-style devices. If a device is listed in `/sessions` but not `/bridge/devices`, it is paired but currently offline/asleep; have the user wake/open Hermes Relay on that device and re-check.

If desktop returns 200, you have `desktop_*` tools available — go ahead and read files, run commands, take screenshots, etc. on the user's machine. If 503, tell them to run `hermes-relay` in any terminal (bare invocation = shell/TUI mode by default; that's what attaches the desktop client and establishes the channel).

[Hermes-Relay](https://github.com/Codename-11/hermes-relay) is a native Android client for Hermes. This skill prints a snapshot of the phone currently paired to the local relay: whether it's connected, recent device telemetry (battery, screen, foreground app), which bridge permissions have been granted on the Android side, and what safety rails (blocklist, destructive-verb confirmation, auto-disable timer) are configured. It's the read-only counterpart to `/hermes-relay-pair`.

## When to Use

Invoke this skill when any of the following happens:

- User runs the `/hermes-relay-status` slash command.
- User asks to "check my phone", "is my phone connected?", "what's the battery on my phone?", "can the agent see my phone?", or anything equivalent.
- Before attempting a sequence of bridge tool calls (`android_tap`, `android_type`, `android_screenshot`, etc.) to confirm the phone is reachable and has the permissions those calls need.
- Debugging why a bridge call failed — status shows whether the problem is "phone offline", "permission missing", or "safety rail blocked it".

Do NOT use this skill to start the relay — that is a prerequisite. The relay runs in-process under the webapp host; start the webapp (`hermes dashboard` or the gateway) instead. `hermes relay start` is retired and only prints *in-process, served by the webapp*.

## Prerequisites

1. **Hermes-Relay plugin installed and enabled.** Verify with `hermes plugins show hermes-relay`. If it is missing, run `hermes plugins install Codename-11/hermes-relay/plugin --enable`. The standalone `python -m plugin.status` fallback additionally requires the full `install.sh` editable-package path.
2. **Webapp running with the plugin enabled** — the relay is served in-process under `/api/plugins/hermes-relay`, so there is no `RELAY_HOST:RELAY_PORT` to reach. Without a live plugin ingress, this skill exits with code `1` and a "relay unreachable" error.
3. **Phone has connected at least once** since the last relay restart. The relay tracks live phone-*connection* state in memory, so a restart clears that presence — the phone **reconnects** automatically (its paired session persists across restart, so no re-pair is needed). Until then, status returns "no phone connected" with exit code `2`.

## Procedure

1. **Run the status command** — via the `terminal` tool:

   ```bash
   python -m plugin.status
   ```

   Or via the shell shim (installed by `install.sh` step 5):

   ```bash
   hermes-status
   ```

   If `python` resolves to the wrong interpreter (plugin not found), use the Hermes venv explicitly:

   ```bash
   ~/.hermes/hermes-agent/venv/bin/python -m plugin.status
   ```

2. **Useful flags** (pass only when needed, not by default):
   - `--json` — emit raw JSON instead of the pretty text block. Use when piping to `jq` or when the agent wants to inspect specific fields programmatically.
   - `--port <n>` — override the dashboard port if the webapp is not on the default `9119`.

3. **Show the output verbatim.** For the pretty block, pass the whole thing back to the user as a code block so the alignment is preserved. For JSON mode, summarize the interesting fields in plain language rather than dumping raw JSON to the user.

4. **Interpret the exit code.**
   - `0` — success, phone is connected. The output is the full status block.
   - `1` — relay unreachable. The webapp isn't serving the plugin ingress. Tell the user: "The relay isn't responding — start the webapp (`hermes dashboard` or the gateway) and check `journalctl --user -u hermes-dashboard -f`. The relay runs in-process; there is no `hermes-relay.service` unit." 
   - `2` — relay is up but no phone has connected since the last relay restart. Tell the user: "Your phone isn't currently paired to this relay. Run `/hermes-relay-pair` to mint a fresh QR and scan it with the Hermes-Relay app."

## Pitfalls

- **Relay not running.** `status` prints a "cannot reach hermes-relay" error to stderr and exits `1`. Fix: start the webapp (`hermes dashboard` or the gateway) so the in-process relay comes up with it, then re-run. Check `curl -fsS http://127.0.0.1:9119/api/plugins/hermes-relay/transport/health` (add `-H "X-Hermes-Session-Token: $HERMES_DASHBOARD_SESSION_TOKEN"` if you get a `401`) and tail logs with `journalctl --user -u hermes-dashboard -f`.
- **Plugin not installed.** If `hermes plugins show hermes-relay` fails, run `hermes plugins install Codename-11/hermes-relay/plugin --enable`. Use `install.sh` when the host also needs the relay service, editable package, and shell shims.
- **Wrong venv.** If `hermes` CLI is global but plugin is in the Hermes venv, `python -m plugin.status` may resolve to the wrong Python. Call the venv Python explicitly: `~/.hermes/hermes-agent/venv/bin/python -m plugin.status`.
- **Phone shows as disconnected immediately after a webapp restart.** Expected — the relay holds phone state in memory and wipes it when the host process restarts. The phone reconnects automatically on its next ping cycle (within ~30s). If it doesn't, check the phone side: the session token may need re-pairing via `/hermes-relay-pair`.
- **`bridge.accessibility_granted = false` but everything else looks fine.** The user has opened the Android app but not yet granted the Hermes-Relay accessibility service. Tell them: "Open Hermes-Relay → Bridge screen → the permission checklist will have Accessibility as the top row. Tap it to open Android Settings → Installed services → Hermes-Relay and flip the switch."
- **`bridge.master_enabled = false`.** Even with all four permissions granted, the in-app master toggle on the Bridge screen is off. Bridge tools will be soft-blocked. Tell them: "Your bridge master toggle is disabled — open the Bridge screen in the app and flip the 'Allow Agent Control' switch."

## Verification

After running the skill, confirm:

1. **Exit code matches what the agent reports.** If the agent says "connected" but exit code was `2`, something is wrong with the rendering layer.
2. **Permissions the user thinks are granted actually show `granted`.** If the user says "I granted accessibility yesterday" but status shows `not granted`, the accessibility service was killed by the OS and needs to be re-enabled on the phone.
3. **`last_seen_seconds_ago` is under 60.** If it's much higher, the phone's ping cycle has stalled — the TCP/WSS connection is probably dead even though state is still cached. A fresh pair via `/hermes-relay-pair` will fix it.

If any of those fail, fall back to the Pitfalls section.
