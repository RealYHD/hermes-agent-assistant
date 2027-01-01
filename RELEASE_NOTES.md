# Hermes Agent Assistant Android v1.24.0

**Release Date:** January 1, 2027

## Download

> Installing on your phone? Download the sideload APK attached to this release and tap it. This fork is **sideload-only** — there is no Play distribution. Builds since 1.23.0 are signed with the stable release keystore, so updates install over previous stable-key builds without uninstalling.

Verify the download against `SHA256SUMS.txt`.

## Summary

First-run setup now follows the selected brand theme: onboarding accents, the CTA gradient, the status dot, and hero tints read the active palette instead of hardcoded purple. The sphere intro and the system splash already follow light/dark.

## Changed

- Onboarding hooked into the active theme: accent, CTA gradient (Electric → ElectricMuted), status dot, and hero icon tints follow the brand palette in light and dark.
- Everything else carries over from 1.23.0 (Nous Ink default brand, branded notification accents, release-signed APKs).

## Install / Verify

- App version: **1.24.0** (versionCode **65**).
- Requires a Hermes gateway v1.1.2+ (session-authority aware). Legacy gateways keep the pre-authority frame behavior.
- Signed with the stable release keystore since 1.23.0 — no uninstall needed to update from a stable-key build.