# Hermes Agent Assistant Android v0.8.0

**Release Date:** January 1, 2027

## Download

> Installing on your phone? Download the sideload APK attached to this release and tap it. This fork is **sideload-only** — there is no Play distribution. Builds since 0.4.0 are signed with the stable release keystore, so updates install over previous stable-key builds without uninstalling.

Verify the download against `SHA256SUMS.txt`.

## Summary

The server-side plugin and its docs are rebranded to Hermes Agent Assistant — user-visible strings only, with every wire-compat identifier (routes, headers, pairing scheme, ports, config keys, tool names) byte-identical — and the Hermes-Relay CLI is marked deprecated: official Hermes Desktop remote computer use already covers the paired-machine use case.

## Changed

- Server plugin + dashboard bundle + docs: user-visible branding now "Hermes Agent Assistant"; fork attribution to ostrolucky/hermes-relay kept; no-affiliation note kept.
- README: CLI bullet, section banner and badge marked deprecated with the Hermes Desktop supersession reason; binary name `hermes-relay` unchanged for compat.
- Verified: plugin pytest 1712 passed / 4 skipped (2 pre-existing environmental failures), dashboard + desktop npm suites green; no Kotlin surface changes in this release.

## Install / Verify

- App version: **0.8.0** (versionCode **68**).
- Requires a Hermes gateway v1.1.2+ (session-authority aware). Legacy gateways keep the pre-authority frame behavior.
- Signed with the stable release keystore since 0.4.0 — no uninstall needed to update from a stable-key build.