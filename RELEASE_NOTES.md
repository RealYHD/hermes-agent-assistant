# Hermes Agent Assistant Android v1.25.0

**Release Date:** January 1, 2027

## Download

> Installing on your phone? Download the sideload APK attached to this release and tap it. This fork is **sideload-only** — there is no Play distribution. Builds since 1.23.0 are signed with the stable release keystore, so updates install over previous stable-key builds without uninstalling.

Verify the download against `SHA256SUMS.txt`.

## Summary

The last of the old-brand surfaces are on the palette. The getting-started hero no longer shows the baked purple-on-black logo: it draws the launcher glyph tinted with the active palette. The terminal shell and its webview host move from the old `#1A1A2E` to brand ink-dark, and the destructive-action scrim and about tile read the themed background.

## Changed

- Getting-started hero: launcher glyph on a themed disc replaces `onboarding_hero_option1.png`.
- Terminal shell background and WebView host color: `#1A1A2E` → brand ink-dark `#0B0B0D` (terminal stays dark by design for xterm).
- Destructive-action scrim and about tile background follow `RelayRefresh.Background`.
- IDE preview backgrounds aligned (developer surfaces only).
- Everything else carries over from 1.24.0 (onboarding theme hook, Nous Ink default brand, release-signed APKs).

## Install / Verify

- App version: **1.25.0** (versionCode **66**).
- Requires a Hermes gateway v1.1.2+ (session-authority aware). Legacy gateways keep the pre-authority frame behavior.
- Signed with the stable release keystore since 1.23.0 — no uninstall needed to update from a stable-key build.