<p align="center">
  <img src="assets/readme-hero-v3.png" alt="Hermes Agent Assistant — the phone side of your Hermes agent: your agent's hands on Android." width="1000">
</p>

<p align="center">
  <strong>The phone side of your Hermes agent.</strong><br>
  A native Android assistant app your <a href="https://github.com/NousResearch/hermes-agent">Hermes agent</a> can control —
  streaming chat, hands-free voice, and screen-level actions the agent drives on your behalf.
</p>

<p align="center">
  <em>Fork of <a href="https://github.com/ostrolucky/hermes-relay">ostrolucky/hermes-relay</a> — maintained sideload-only under <a href="https://github.com/RealYHD/hermes-agent-assistant">RealYHD</a>. Independent project; not affiliated with or endorsed by Nous Research.</em>
</p>

<p align="center">
  <a href="https://opensource.org/licenses/MIT"><img src="https://img.shields.io/badge/License-MIT-blue.svg" alt="MIT"></a>
  <a href="https://developer.android.com/about/versions/oreo"><img src="https://img.shields.io/badge/Android-8.0%2B-3DDC84.svg?logo=android&logoColor=white" alt="Android 8.0+"></a>
  <a href="https://github.com/RealYHD/hermes-agent-assistant/actions/workflows/ci-android.yml"><img src="https://github.com/RealYHD/hermes-agent-assistant/actions/workflows/ci-android.yml/badge.svg" alt="Android CI"></a>
  <a href="https://github.com/RealYHD/hermes-agent-assistant/releases"><img src="https://img.shields.io/github/v/release/RealYHD/hermes-agent-assistant?filter=android-v*&label=release&color=8B5CF6" alt="Latest release"></a>
  <a href="https://github.com/RealYHD/hermes-agent-assistant/tree/main/desktop"><img src="https://img.shields.io/badge/CLI-deprecated-9ca3af.svg" alt="CLI (deprecated)"></a>
</p>

<p align="center">
  <strong>English</strong> ·
  <a href="docs/readme/README.de.md">Deutsch</a> ·
  <a href="docs/readme/README.es.md">Español</a> ·
  <a href="docs/readme/README.ja.md">日本語</a> ·
  <a href="docs/readme/README.pt-BR.md">Português (Brasil)</a> ·
  <a href="docs/readme/README.ru.md">Русский</a> ·
  <a href="docs/readme/README.zh-CN.md">简体中文</a><br>
  <a href="https://github.com/RealYHD/hermes-agent-assistant/tree/main/docs">Documentation</a> ·
  <a href="https://github.com/RealYHD/hermes-agent-assistant/releases">Releases</a> ·
  <a href="https://github.com/RealYHD/hermes-agent-assistant/discussions">Discussions</a> ·
  <a href="CHANGELOG.md">Changelog</a> ·
  <a href="https://hermes-agent.nousresearch.com">Hermes Agent</a>
</p>

---

## What it is

This fork makes the Android app **the phone side of your Hermes agent**: an assistant app on the device you carry that the agent itself can operate. The brain stays on your own machine — the app is where the agent's hands land when the job is on a phone.

- **📱 Android app** — streaming chat, hands-free voice, native plugin pages, and the full Hermes dashboard (models, keys, skills, profiles), rebuilt native. With device control enabled, your agent reads the screen and acts on the phone for you; every action stays consent-gated and approval-tracked.
- **⌨️ Hermes-Relay CLI** *(deprecated)* — superseded: the official Hermes Desktop app already provides computer use on your own machine (remote `computer_use`, files and terminal over the Desktop connection). Kept only for wire compatibility and headless machines without the Desktop app.

A vanilla [hermes-agent](https://github.com/NousResearch/hermes-agent) install is enough for the upstream standard path: chat, management, voice, inbound files, Petdex, and ordinary installed-plugin pages. The Hermes Agent Assistant plugin is optional for that base but encouraged for the complete current experience: Terminal/TUI, notifications, desktop tools, enhanced voice, Relay sessions, page drafts, optional Device Control, and media compatibility or metadata. Hermes Agent Assistant prefers compatible upstream surfaces as they become available instead of keeping duplicate extension paths. **Connect Hermes first, then grant Hermes Agent Assistant separately; the same one-time invite contract pairs Android or the Desktop CLI.**

<p align="center">
  <img src="assets/readme-connection-map-v2.png" alt="How Hermes-Relay connects — Dashboard and Gateway own the standard Android path for Chat, Manage, Voice, and inbound files; the optional Hermes Agent Assistant plugin separately adds Android enhancements plus CLI and UI tools; sideload adds Device Control." width="1000">
</p>

## Quick Start (Android)

Install → connect → talk, in about two minutes.

### 1 · Install the app

- **APK** *(full phone-control feature set — the only distribution for this fork)* — download the file starting with **`hermes-agent-assistant-`** and ending in **`-sideload-release.apk`** from the newest `android-v*` release on [GitHub Releases](https://github.com/RealYHD/hermes-agent-assistant/releases) and open it (allow your browser to install unknown apps the first time). Integrity verification, signing fingerprint, and per-build details are in the [Sideload guide](https://github.com/RealYHD/hermes-agent-assistant/blob/main/docs/android-build-lane.md).

Sideload builds check GitHub for updates and show a one-tap banner when you're behind. See [Release tracks](https://github.com/RealYHD/hermes-agent-assistant/tree/main/docs/release) for the capability matrix.

### 2 · Have the Hermes Dashboard running

The normal Android connection uses the upstream Hermes Dashboard/Gateway for
chat, sign-in, sessions, Manage, voice, and inbound files. Installing Hermes and choosing a
provider is vanilla Hermes setup:

```bash
hermes setup --portal   # install / log in / pick a provider — skip if already done
hermes dashboard       # start the standard Dashboard/Gateway surface
```

Make the dashboard reachable from your phone over a trusted LAN, Tailscale, or
an HTTPS reverse proxy. The [full walkthrough](https://github.com/RealYHD/hermes-agent-assistant/tree/main/docs)
covers Windows, remote access, and dashboard authentication. You do not need to
enable the separate API server or invent an API key for the standard path.

Start on a trusted LAN. For away-from-home access, Tailscale is the recommended
path. Secure Link, public TLS, and experimental routing options are covered in
the [remote-access guide](https://github.com/RealYHD/hermes-agent-assistant/blob/main/docs/remote-access.md).

### 3 · Connect and talk

Use **Find Hermes on LAN** or enter the Dashboard address manually
(conventionally `http://<host>:9119`). Sign in through the
Dashboard's configured provider when prompted. The app probes the available
upstream capabilities and finishes with a connection summary.

If the Relay Dashboard page is already installed, **Connect mobile app** offers
the same standard connection as a tokenless QR. It contains only the Dashboard
address and does not install, enable, or pair Relay.

The separate API server can be discovered automatically or added later under
**Advanced** as a chat fallback or for a headless compatibility setup. Its API
key is requested only when that optional endpoint is configured. Existing
API-first setup QRs remain importable.

The wizard probes everything and finishes with a capability card:

| Line | What it means |
|------|---------------|
| **Chat** | Dashboard/Gateway ready — you can talk |
| **Manage** | Models, keys, skills, and profiles are available from the phone |
| **Voice** | Speech ready via your server (or one Manage sign-in away) |
| **Direct API** | Optional API-only compatibility route available/unavailable |
| **Relay** | Recommended extensions paired/unpaired; never blocks the upstream path |

One dashboard sign-in unlocks Chat, Manage, sessions, and standard voice. That's
the whole Vanilla Hermes setup.

> **Going places?** Add the Dashboard's Tailscale address — for example `http://100.x.y.z:9119` or a separately published `https://host.ts.net` URL — under **Settings → Gateways → Routes**. Android tests it as a Dashboard route; no API server or API key is required. The app uses LAN at home and switches routes automatically when you leave. See [Remote access](https://github.com/RealYHD/hermes-agent-assistant/blob/main/docs/remote-access.md).

### 4 · Recommended: pair Relay for the complete experience

Install Relay for Terminal/TUI, notifications, desktop tools, enhanced voice,
Relay sessions, approval-gated page drafts, optional Device Control, and media
compatibility or sensitivity metadata:

```bash
hermes plugins install RealYHD/hermes-agent-assistant/plugin --enable
hermes relay doctor
```

Relay runs **in-process inside the Dashboard/webapp host** under
`/api/plugins/hermes-relay` — there is no standalone server and no separate
port. `hermes relay start` is retired (it prints *in-process, served by the
webapp*); start the webapp instead (`hermes dashboard` or the gateway), then
verify:

```bash
curl -fsS http://127.0.0.1:9119/api/plugins/hermes-relay/transport/health
```

Add `-H "X-Hermes-Session-Token: $HERMES_DASHBOARD_SESSION_TOKEN"` on hosts
that provision it — a `401` means the header is needed. Relay logs ride the
Dashboard process: `journalctl --user -u hermes-dashboard -f`.

Use the
[remote-access guide](https://github.com/RealYHD/hermes-agent-assistant/blob/main/docs/remote-access.md) before
exposing any Hermes surface beyond a trusted LAN or VPN.

Refresh or restart the Dashboard/Gateway, open **Relay → Pair new device**, and
scan the one-time QR from Android **Settings → Gateways → Access → Pair Relay**.
Leave mode on **Auto** for the recommended route discovery. The same dialog
shows a copyable invite for Desktop CLI clients:

```bash
hermes-relay pair --pair-qr "hermes-relay://pair?payload=…" --grant-tools
```

As alternatives, `hermes pair` renders the same Android QR and pasteable invite
in a terminal, while URL + six-character code and `--register-code` remain
manual fallbacks when QR or clipboard transfer is unavailable.

**Next:** [Android + Hermes-Relay Quick Start](https://github.com/RealYHD/hermes-agent-assistant/tree/main/docs) ·
[Desktop CLI pairing](https://github.com/RealYHD/hermes-agent-assistant/tree/main/docs) ·
[server, TLS, legacy install, and uninstall reference](https://github.com/RealYHD/hermes-agent-assistant/tree/main/docs)

**Requirements:** Android 8.0+ (SDK 26) · current upstream [hermes-agent](https://github.com/NousResearch/hermes-agent) with the Dashboard/Gateway enabled · Python 3.11+ when installing the Hermes Agent Assistant plugin. Direct API is optional; the Hermes Agent Assistant plugin is encouraged for the complete experience.

## Screenshots

<table>
  <tr>
    <td align="center" width="25%"><img src="assets/screenshots/01_voice_conversation.png" alt="Voice controls in chat" width="100%"><br><sub><b>Voice in chat</b></sub></td>
    <td align="center" width="25%"><img src="assets/screenshots/02_chat.png" alt="Streaming chat" width="100%"><br><sub><b>Streaming chat</b></sub></td>
    <td align="center" width="25%"><img src="assets/screenshots/03_voice.png" alt="Hands-free voice" width="100%"><br><sub><b>Hands-free voice</b></sub></td>
    <td align="center" width="25%"><img src="assets/screenshots/04_sessions.png" alt="Session history" width="100%"><br><sub><b>Session history</b></sub></td>
  </tr>
  <tr>
    <td align="center" width="25%"><img src="assets/screenshots/05_themes.png" alt="App themes" width="100%"><br><sub><b>App themes</b></sub></td>
    <td align="center" width="25%"><img src="assets/screenshots/06_manage.png" alt="Manage your agent" width="100%"><br><sub><b>Manage your agent</b></sub></td>
    <td align="center" width="25%"><img src="assets/screenshots/07_connections.png" alt="Gateways and routes" width="100%"><br><sub><b>Gateways &amp; routes</b></sub></td>
    <td align="center" width="25%"><img src="assets/screenshots/08_appearance.png" alt="Agent avatar &amp; skins" width="100%"><br><sub><b>Avatars &amp; skins</b></sub></td>
  </tr>
</table>

<p align="center">
  <img src="assets/screenshots/supplemental/15_git_workspace.png" alt="Native Git workspace showing repository changes, an inline diff, and staging controls" width="260"><br>
  <sub><b>Native Git workspace</b> — upstream session context with optional Relay discovery and operations</sub>
</p>

### Simplified Chinese

<table>
  <tr>
    <td align="center" width="33%"><img src="assets/screenshots/Zh01.jpg" alt="中文设置界面" width="100%"><br><sub><b>设置 — 全面汉化</b></sub></td>
    <td align="center" width="33%"><img src="assets/screenshots/Zh02.jpg" alt="中文管理界面" width="100%"><br><sub><b>管理 — 仪表盘汉化</b></sub></td>
    <td align="center" width="33%"><img src="assets/screenshots/Zh03.jpg" alt="中文导航界面" width="100%"><br><sub><b>导航菜单 — 简体中文</b></sub></td>
  </tr>
</table>

The Android app ships complete AI-assisted catalogs for **Deutsch**, **Español**,
**日本語**, **Português (Brasil)**, **Русский**, and **简体中文**. Choose a language from
**Settings → Appearance → Language**; translation status and fluent review are
tracked independently so community corrections remain easy to contribute.

<p align="center"><sub>▶ <a href="https://github.com/RealYHD/hermes-agent-assistant/tree/main/docs the demo</a> on the docs site</sub></p>

## Features

### Android

- **Streaming chat** — rides vanilla Hermes, preferring the dashboard gateway (`/api/ws`, live thinking) when signed in to Manage and falling back to API-server SSE otherwise, with live markdown, tool-call cards, session history, a searchable command palette, file attachments, quote-in-reply, conversation share, and send-while-streaming queuing.
- **Manage your agent** — the full Hermes dashboard, native: switch models from your provider catalog, manage keys (write-only, masked, rate-limited reveal), create and edit profiles including `SOUL.md`, and browse/install/update skills. One dashboard sign-in covers it all.
- **Hands-free voice** — talk on a vanilla install: speech rides your server's configured providers, unlocked by the same Manage sign-in. Relay-paired setups add per-profile voice and an opt-in provider-native Realtime Agent with background task handoff.
- **Works away from home** — add a Tailscale or public URL and the app roams automatically (LAN at home, fallback elsewhere). An unreachable server gets a diagnosis, not just a red dot.
- **Multi-Connection + profiles** — pair multiple Hermes servers (home + work, dev + prod) and switch in one tap; overlay a profile's model + `SOUL.md` per chat.
- **Device Control (Sideload + Hermes-Relay required)** — the agent can read the screen and act: tap, type, swipe, scroll, screenshots, clipboard, media keys, and batched macros. This is not included in the Google Play build. It is guarded by a per-app blocklist (banking/2FA blocked by default), destructive-verb confirmation, idle auto-disable, and a full activity log.
- **Notification companion** — opt-in access so the agent can triage, summarize, and route incoming notifications.
- **Security & pairing** — QR pairing, Android Keystore session storage (StrongBox-preferred), TOFU cert pinning, per-channel time-bound grants, user-chosen session TTL.
- **Stats for Nerds** — local-only analytics: TTFT, token usage, stream health, peak-time charts.

> Sideload builds add direct SMS, contact search, one-tap dialing, and location awareness — handy for fully hands-free intents like *"text Sam I'll be 10 minutes late."* See [Release tracks](https://github.com/RealYHD/hermes-agent-assistant/tree/main/docs).

## Hands on any machine — the Hermes-Relay CLI&nbsp;<sub>(deprecated)</sub>

> **Deprecated in this fork.** The official Hermes Desktop app already handles this use case: remote computer use (`device="user"`) drives your own machine's screen, files and terminal over the Desktop app connection, with per-machine consent gates. New setups should use Hermes Desktop instead of pairing a CLI host. The CLI binaries are kept only for wire compatibility and for headless machines where the Desktop app cannot run; the binary name `hermes-relay` is unchanged for compatibility.

> **Beta.** Self-contained CLI binaries ship for Windows x64, Linux x64/arm64, and macOS x64/arm64 — no Node required. Windows also has an optional compact management tray. Assets are unsigned during the experimental phase, so SmartScreen / Gatekeeper warnings are expected.

The agent's brain stays on the host; the CLI lets it call tools **on your machine** over the same WSS relay — `read_file`, `write_file`, `terminal`, `search_files`, `screenshot`, `clipboard`, `open_in_editor`, and more — behind a one-time consent gate, interactive diff approval for patches, and a `--no-tools` kill-switch.

```powershell
irm https://raw.githubusercontent.com/RealYHD/hermes-agent-assistant/main/desktop/scripts/install.ps1 | iex
```

```bash
hermes-relay pair --remote wss://<host>/api/plugins/hermes-relay/transport   # once
hermes-relay daemon start                      # background tool router — agent reaches you anytime
hermes-relay update                            # self-update via GitHub Releases
```

It pairs against the **same relay and credential store** as the Android app — pair once from either, both work. Tagged on the `desktop-v*` [release track](https://github.com/RealYHD/hermes-agent-assistant/releases?q=desktop), with historical releases still visible under `cli-v*`.

On Windows, the default installer adds the optional compact **Hermes-Relay CLI UI** tray popup for host selection and pairing, connection and daemon state, per-host Ask/Trusted/Full Access, local grant dialogs, authorized-client revocation, activity, settings, and emergency stop. `hermes-relay update` detects this bundle and updates the CLI and UI together; explicit CLI-only installations stay headless and continue using the standalone binary updater. The UI is a management surface only—chat, TUI, plugins, voice, and agent sessions remain CLI/upstream concerns.

<table>
  <tr>
    <td align="center" width="33%"><img src="assets/screenshots/desktop-ui/overview.png" alt="Hermes-Relay CLI UI connected overview" width="100%"><br><sub><b>Connection &amp; activity</b></sub></td>
    <td align="center" width="33%"><img src="assets/screenshots/desktop-ui/host-access.png" alt="Hermes-Relay CLI UI host access presets" width="100%"><br><sub><b>Per-host access</b></sub></td>
    <td align="center" width="33%"><img src="assets/screenshots/desktop-ui/settings.png" alt="Hermes-Relay CLI UI computer control and updates" width="100%"><br><sub><b>Control &amp; maintenance</b></sub></td>
  </tr>
</table>

Structured Windows computer control prefers a compatible local CUA Driver
runtime for window-targeted background actions and virtual per-session agent
cursors. It remains behind Hermes host policy, grants, targeting, audit, and
emergency stop; Windows input is an explicit compatibility backend. CUA is not
bundled or updated automatically, but the local CLI/UI can explicitly install,
check, or update its verified canonical package. It is never exposed as a raw
remote tool surface. See the [desktop tools guide](https://github.com/RealYHD/hermes-agent-assistant/tree/main/docs).

- **Docs:** [CLI guide](https://github.com/RealYHD/hermes-agent-assistant/tree/main/docs) · [`desktop/README.md`](desktop/README.md)
- **AI-agent setup recipe:** `/hermes-relay-desktop-setup`

## How It Works

```
Phone        (HTTP/WSS) --> Hermes Dashboard  (:9119)   [chat gateway, manage, vanilla voice, inbound files]
Phone        (HTTP/SSE) --> Hermes API Server (:8642)   [Direct API chat, sessions, runs]
Phone        (WSS/HTTP) --> Relay  (in-process under Dashboard :9119 /api/plugins/hermes-relay) [terminal, bridge, media enhancements, relay voice, sessions]
CLI          (WSS)      --> Relay  (same dashboard plugin transport)                            [machine tools, tui, terminal]
```

Standard connections keep Chat on the Hermes Dashboard/Gateway. Explicit API-only
connections use the upstream Direct API SSE path with an API key. Manage and Vanilla Hermes
voice ride the Hermes dashboard with its own one-time sign-in, so a vanilla
install needs no plugin for those surfaces or ordinary inbound files. The optional Hermes Agent Assistant plugin, served in-process by the webapp under `/api/plugins/hermes-relay`, adds
terminal, bridge phone control, media compatibility/metadata, machine tools, and
relay-side voice, which is preferred automatically when paired. One QR can
configure API, dashboard, and relay routes without merging their auth models.

## Documentation

| | |
|---|---|
| **[User Guide](https://github.com/RealYHD/hermes-agent-assistant/tree/main/docs)** | **Quick start, features, configuration — start here** |
| [Android](https://github.com/RealYHD/hermes-agent-assistant/tree/main/docs) | Android install + setup + features |
| [Hermes-Relay CLI](https://github.com/RealYHD/hermes-agent-assistant/tree/main/docs) | Pairing, subcommands, local tool routing |
| [Architecture](https://github.com/RealYHD/hermes-agent-assistant/tree/main/docs) | How the system works under the hood |
| [API Reference](https://github.com/RealYHD/hermes-agent-assistant/tree/main/docs) | Hermes API endpoints used by both surfaces |
| [Specification](docs/spec.md) | Full spec — protocol, UI, phases, dependencies |
| [Architecture Decisions](docs/decisions.md) | ADRs — framework, channels, auth, terminal |
| [Changelog](CHANGELOG.md) | Release history (`android-v*`, `server-v*`, `desktop-v*`; historical prefixes remain immutable) |

<details>
<summary><b>Install with an AI agent</b> — paste-ready prompt for Claude / GPT</summary>

<br>

If an AI assistant manages your server, paste this block into its chat and it will fetch the canonical setup recipe and walk you through install, pairing, and troubleshooting:

```text
You are helping me install and maintain Hermes-Relay (https://github.com/RealYHD/hermes-agent-assistant) — a native Android client + a CLI + a Python plugin for the Hermes AI agent platform.

Read the canonical setup recipe before acting:
  https://raw.githubusercontent.com/RealYHD/hermes-agent-assistant/main/skills/devops/hermes-relay-self-setup/SKILL.md

Then guide me through:
- Verifying hermes-agent is already installed (it's a prerequisite — Hermes Agent Assistant is a plugin, not standalone)
- Running the server-plugin install one-liner: `curl -fsSL https://raw.githubusercontent.com/RealYHD/hermes-agent-assistant/main/install.sh | bash`
- Connecting my phone by Vanilla Hermes API URL/key first, then optionally pairing Relay via `hermes pair` or `/hermes-relay-pair` for power tools; OR pairing my laptop via the Hermes-Relay CLI (`irm https://raw.githubusercontent.com/RealYHD/hermes-agent-assistant/main/desktop/scripts/install.ps1 | iex` on Windows, then `hermes-relay pair --remote wss://<host>/api/plugins/hermes-relay/transport`)
- Verifying with `hermes-status` (server) or `hermes-relay doctor` (CLI)

Always confirm before running shell commands. Never restart hermes-gateway without asking. If any step fails, consult the Troubleshooting section in the SKILL.md and ask me for the exact error.
```

Already installed? The same recipe is auto-loaded as a Hermes skill — invoke `/hermes-relay-self-setup` from any chat for re-setup or "is everything wired correctly?" checks.

</details>

## Development

```bash
# Android: open the repo root in Android Studio, wait for Gradle sync, Run (Shift+F10).
scripts/dev.bat build      # Build sideload debug APK
scripts/dev.bat compile    # Compile sideload Kotlin only
scripts/dev.bat test-one "com.hermesandroid.relay.SomeTest"  # Focused unit test
scripts/dev.bat install-fast  # arm64 phone build + install + launch
scripts/dev.bat release    # Build signed release APK
scripts/dev.bat bundle     # Build release AAB for Google Play
scripts/dev.bat run        # Build sideload + install + launch + logcat
scripts/dev.bat test       # Run sideload debug unit tests
scripts/dev.bat version    # Show current version
scripts/dev.bat relay      # Start the relay server (dev, no TLS)
```

Gateway, session, streaming, reconnect, or authoritative-history changes use
the reusable, on-demand [Gateway contract lab](docs/gateway-contract-testing.md).
It includes deterministic protocol scenarios, current-upstream conformance,
Android instrumentation, and opt-in physical-device certification; none of
those lanes is scheduled automatically.

### Tech Stack

| Component | Stack |
|-----------|-------|
| **Android app** | Kotlin 2.4, Jetpack Compose, Material 3, OkHttp |
| **Hermes-Relay CLI** | TypeScript, Bun-compiled native binary, Node ≥21 (source/dev), zero runtime deps |
| **Server / plugin** | Python 3.11+, aiohttp |
| **Serialization** | kotlinx.serialization (Android) |
| **Build** | AGP 9.3.1, Gradle 9.6.1, JVM toolchain 17 (Android); `tsc` + `bun build --compile` (CLI) |
| **CI/CD** | GitHub Actions — lint, build, test, APK artifact, CLI binaries per platform |
| **Min SDK** | 26 (Android 8.0) · Target SDK 36 |

<details>
<summary><b>Repository structure</b></summary>

```
hermes-relay/
├── app/                       # Android app (Kotlin + Jetpack Compose)
├── desktop/                   # Hermes-Relay CLI thin-client (TS + Bun-compiled binary)
├── relay_server/              # WSS server (Python + aiohttp; thin shim → plugin/relay)
├── plugin/                    # Hermes agent plugin
│   ├── relay/                 #   - canonical relay (server.py, channels/, media, voice, machine tools)
│   ├── tools/                 #   - android_* bridge + desktop_* tool handlers
│   └── pair.py                #   - QR pairing CLI + multi-endpoint payload builder
├── skills/devops/             # Hermes agent skills (pairing, self-setup, CLI setup recipes)
├── user-docs/                 # VitePress documentation site
├── docs/                      # Spec, decisions, security
├── scripts/                   # Dev helper scripts
├── .github/workflows/         # CI + release pipelines (ci-android / ci-plugin / ci-desktop)
└── gradle/                    # Wrapper (8.13) + version catalog
```

</details>

<details>
<summary><b>Running the server / plugin from a clone</b></summary>

<br>

End users should follow the [recommended Hermes-Relay setup](#4--recommended-pair-relay-for-the-complete-experience) above. For local development:

```bash
# The relay starts with the webapp host — there is no standalone process.
hermes dashboard                      # or start the gateway as you normally do

# Confirm the plugin ingress is up:
curl -fsS http://127.0.0.1:9119/api/plugins/hermes-relay/transport/health

# Live-edit the plugin against a local Hermes:
ln -s "$PWD/plugin" ~/.hermes/plugins/hermes-relay
```

`hermes relay start` is retired (it prints *in-process, served by the webapp*), and the
standalone Docker/systemd lanes are gone — `install.sh` removes any legacy
`hermes-relay.service` unit and revokes any legacy `tailscale serve --https=8767`
publication.

Then restart hermes and run `hermes pair` to verify. The 35 `android_*` and 25 `desktop_*` tools register regardless of hermes-agent version. See [docs/relay-server.md](docs/relay-server.md) for routes, auth, and full setup.

</details>

## Built for Hermes Agent

Hermes-Relay is built for [Hermes Agent](https://github.com/NousResearch/hermes-agent) — an open-source AI agent platform by [Nous Research](https://nousresearch.com). See the [Hermes Agent docs](https://hermes-agent.nousresearch.com) for server setup, gateway configuration, and plugin development.

## Questions, ideas, or bugs?

Use [GitHub Discussions](https://github.com/RealYHD/hermes-agent-assistant/discussions) for setup questions, early ideas, broader conversation, and things you are building with Hermes-Relay. If something is reproducibly broken or you have a specific, actionable feature request, [open an issue](https://github.com/RealYHD/hermes-agent-assistant/issues/new). This is an indie project and every report helps shape where it goes next.

## Star History

<a href="https://www.star-history.com/?repos=RealYHD%2Fhermes-agent-assistant&type=date&legend=top-left">
 <picture>
   <source media="(prefers-color-scheme: dark)" srcset="https://api.star-history.com/chart?repos=RealYHD/hermes-agent-assistant&type=date&theme=dark&legend=top-left&sealed_token=LpoTO7nnGWAwvnRyEeMuKowbf1fe6tQP9n6EbjX-9HTG0uGPrSD_OaNkloMDIM5ugTCg_14LB3XpQTx7v4fBn7PAtMZhO87iIlK5lo42Z31x8myptmcmnQ" />
   <source media="(prefers-color-scheme: light)" srcset="https://api.star-history.com/chart?repos=RealYHD/hermes-agent-assistant&type=date&legend=top-left&sealed_token=LpoTO7nnGWAwvnRyEeMuKowbf1fe6tQP9n6EbjX-9HTG0uGPrSD_OaNkloMDIM5ugTCg_14LB3XpQTx7v4fBn7PAtMZhO87iIlK5lo42Z31x8myptmcmnQ" />
   <img alt="Star History Chart" src="https://api.star-history.com/chart?repos=RealYHD/hermes-agent-assistant&type=date&legend=top-left&sealed_token=LpoTO7nnGWAwvnRyEeMuKowbf1fe6tQP9n6EbjX-9HTG0uGPrSD_OaNkloMDIM5ugTCg_14LB3XpQTx7v4fBn7PAtMZhO87iIlK5lo42Z31x8myptmcmnQ" />
 </picture>
</a>

## License

[MIT](LICENSE) — Copyright (c) 2026 [Axiom-Labs](https://codename-11.dev)

---

<p align="center">
  Built with the help of Humans and AI Agents<br><br>
  <a href="https://ko-fi.com/L4L31Q8LJ1"><img src="https://ko-fi.com/img/githubbutton_sm.svg" alt="Support on Ko-fi"></a>
</p>
