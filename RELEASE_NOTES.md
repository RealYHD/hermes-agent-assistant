# Hermes-Relay Android v1.22.0

**Release Date:** January 1, 2027

## Download

> Installing on your phone? Download the sideload APK attached to this release and tap it. This fork is **sideload-only** — there is no Play distribution. Android may show a warning on first install because the build is debug-signed unless a release keystore is configured in CI.

Verify the download against `SHA256SUMS.txt`.

## Summary

The launcher icon is now the **Hermes Agent Assistant** mark: the Nous Girl ink illustration holding a clipboard with a black checkmark, on an off-white adaptive background. Everything else carries over from 1.21.0 (rename, gateway-compatibility fixes).

## Changed

- New adaptive launcher icon: Nous Girl ink mark holding a clipboard (black checkmark) on off-white `#F7F5F0`; replaces the Chevron Compass foreground.
- All other surfaces unchanged from 1.21.0: label, connections, sessions, drafts carry over.

## Install / Verify

- App version: **1.22.0** (versionCode **63**).
- Requires a Hermes gateway v1.1.2+ (session-authority aware). Legacy gateways keep the pre-authority frame behavior.
- If a differently-signed previous build is installed (e.g. an upstream debug build), uninstall it first — signature mismatch blocks update installs.