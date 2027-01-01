# Hermes-Relay Android v1.21.0

**Release Date:** January 1, 2027

## Download

> Installing on your phone? Download the sideload APK attached to this release and tap it. This fork is **sideload-only** — there is no Play distribution. Android may show a warning on first install because the build is debug-signed unless a release keystore is configured in CI.

Verify the download against `SHA256SUMS.txt`.

## Summary

The app is renamed to **Hermes Agent Assistant**. This release carries the gateway-compatibility fixes from 1.20.0 (chat sends, edit/regenerate, and model switching against Hermes gateway v1.1.2+) plus the rename across every shipped locale.

## Changed

- Launcher label, about screen, notification companion, and accessibility service renamed to **Hermes Agent Assistant** (de, es, ja, pt-BR, ru, zh-Hans included).
- Package id, connections, sessions, and drafts are unchanged — update installs carry over.

## Install / Verify

- App version: **1.21.0** (versionCode **62**).
- Requires a Hermes gateway v1.1.2+ (session-authority aware). Legacy gateways keep the pre-authority frame behavior.
- If a differently-signed previous build is installed (e.g. an upstream debug build), uninstall it first — signature mismatch blocks update installs.
