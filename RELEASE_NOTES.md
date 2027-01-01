# Hermes Agent Assistant Android v1.23.0

**Release Date:** January 1, 2027

## Download

> Installing on your phone? Download the sideload APK attached to this release and tap it. This fork is **sideload-only** — there is no Play distribution. Android may show a warning on first install because the build is debug-signed unless a release keystore is configured in CI.

Verify the download against `SHA256SUMS.txt`.

## Summary

The app adopts the **Nous Ink** identity from the launcher mark: a warm paper-light theme and an ink-dark inversion become the default brand, with an electric-blue accent on interactive elements and on every notification channel. App-identity copy is refreshed across headers, onboarding, and channel descriptions.

## Changed

- New default brand theme **Nous Ink**: paper `#F7F5F0` light surfaces with near-black ink, ink `#0B0B0D` dark inversion with cream glyphs, electric-blue `#0E18D6` accent; system splash follows day/night.
- Notification channels tinted with the brand accent (light and night variants): chat interactions, triggers, proactive messages, turn-complete, wake word, keep-alive, dashboard sign-in.
- Brand copy pass: header title, onboarding skip-setup text, and keep-alive description now say Hermes Agent Assistant; Relay remains the power-tool pairing feature name.
- Everything else carries over from 1.22.0 (launcher icon, rename, gateway-compatibility fixes).

## Install / Verify

- App version: **1.23.0** (versionCode **64**).
- Requires a Hermes gateway v1.1.2+ (session-authority aware). Legacy gateways keep the pre-authority frame behavior.
- If a differently-signed previous build is installed (e.g. an upstream debug build), uninstall it first — signature mismatch blocks update installs.