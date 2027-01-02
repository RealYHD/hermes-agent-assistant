---
name: hermes-relay-doctor
description: Smoke-test the Hermes-Relay bridge stack — checks relay health, phone connection, bridge channel, accessibility service, and screenshot capture in one pass
version: 1.0.0
author: Axiom Labs
license: MIT
platforms: [linux, macos]
metadata:
  hermes:
    tags: [android, bridge, debug, doctor, relay, health, troubleshoot]
    category: devops
    homepage: https://github.com/Codename-11/hermes-relay
    related_skills: [hermes-relay-pair, hermes-relay-self-setup]
---

# Hermes-Relay Doctor

Runs a sequential smoke-test of the full bridge stack and reports pass/fail with fix hints for each check. Use this before reaching for `android_*` tools when something feels off.

## When to Use

- User runs `/hermes-relay-doctor`.
- User says the bridge isn't working, the phone isn't connecting, or a screenshot is failing.
- You want to verify the stack is healthy before issuing `android_*` tool calls.
- The `android_ping()` tool returns an error or `phone_connected: false`.

## Procedure

Run the plugin CLI:

```bash
hermes relay doctor        # host CLI (plugin enabled in Hermes)
hermes-relay doctor        # shell shim (installed by install.sh → plugin.cli)
```

If neither is available (plugin not enabled, or the `hermes-relay` shim was never installed), run the checks inline:

```bash
PORT="${DASHBOARD_PORT:-9119}"
BASE="http://127.0.0.1:$PORT/api/plugins/hermes-relay"
# Hosts that provision a session token need: -H "X-Hermes-Session-Token: $HERMES_DASHBOARD_SESSION_TOKEN"
# (a 401 means the header is needed)

curl -sf "$BASE/transport/health"
curl -sf "$BASE/bridge/status"
curl -sf "$BASE/ping"
curl -sf "$BASE/current_app"
curl -sf "$BASE/screen"
curl -sf "$BASE/screenshot"
```

All six checks call the webapp's loopback plugin ingress (`127.0.0.1:$PORT`) — the relay runs in-process under it, so there is no standalone `:8767` listener to probe.

## Interpreting Results

| Check | Pass | Fail / Fix |
|-------|------|------------|
| `/health` | `{"status":"ok","version":"..."}` (200) | Relay not up — start the webapp (`hermes dashboard` or the gateway) and check `journalctl --user -u hermes-dashboard -n 30` |
| `/bridge/status` | `{"phone_connected":true,...}` (200) | Phone not connected — open Hermes-Relay app and scan a pairing QR (`/hermes-relay-pair`) |
| `/ping` | `{"phone_connected":true}` (200) | Same as above — phone disconnected mid-session; re-scan QR |
| `/current_app` | `{"package":"...","activity":"..."}` (200) | Accessibility service not connected — go to Android Settings → Accessibility → Hermes-Relay → enable |
| `/screen` | JSON with `nodes` array (200) | Same as above — also check the permission checklist in the Bridge screen |
| `/screenshot` | `{"token":"..."}` (200) | MediaProjection not granted — see "Screenshot gap" below |

### Screenshot gap (known issue)

`/screenshot` returns `500 {"error":"MediaProjection not granted — enable Bridge screenshots in the app"}` when the accessibility service is running but the system MediaProjection consent dialog hasn't been accepted.

Fix:
1. Open the Hermes-Relay app → **Bridge** screen.
2. Toggle the **Allow Agent Control** switch on.
3. Android shows a "Start recording?" system dialog — tap **Start**.
4. Re-run `/hermes-relay-doctor` to confirm the screenshot check passes.

This is a per-boot requirement on Android — the MediaProjection grant is revoked on reboot.

## Re-running after a fix

```bash
hermes relay doctor
```

If the `hermes-relay` shim is missing, refresh it (and the rest of the install) with the idempotent updater:

```bash
hermes-relay-update
```

Or re-run the full installer:

```bash
curl -fsSL https://raw.githubusercontent.com/Codename-11/hermes-relay/main/install.sh | bash
```
