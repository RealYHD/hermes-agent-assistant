# Hermes Agent Assistant Android v0.7.0

**Release Date:** January 1, 2027

## Download

> Installing on your phone? Download the sideload APK attached to this release and tap it. This fork is **sideload-only** — there is no Play distribution. Builds since 0.4.0 are signed with the stable release keystore, so updates install over previous stable-key builds without uninstalling.

Verify the download against `SHA256SUMS.txt`.

## Summary

First release under the fork's own 0.x numbering. The launcher glyph now holds a phone instead of a clipboard and inverts with day/night like the app; the remaining old-theme surfaces are mapped onto the brand palette; the README is repositioned as the phone side of your Hermes agent with a new brand banner, fork attribution and a no-affiliation line.

## Changed

- Launcher icon: phone-glyph ink mark (clipboard retired), adaptive background paper by day / ink by night, cream glyph variant for night.
- In-app icon surfaces (onboarding hero, about tile) tint the glyph with the active palette.
- Theme sweep: status and category colors across badges, banners, wizard, timeline, voice and QR surfaces read `RelayRefresh.Green/Amber/Danger` and palette accents; terminal + webview host on brand ink-dark.
- README: repositioned copy, new banner, fork attribution to ostrolucky/hermes-relay, no-affiliation note, Play badge dropped.
- Versioning reset: fork releases renumbered to 0.x; versionCode stays monotonic.

## Install / Verify

- App version: **0.7.0** (versionCode **67**).
- Requires a Hermes gateway v1.1.2+ (session-authority aware). Legacy gateways keep the pre-authority frame behavior.
- Signed with the stable release keystore since 0.4.0 — no uninstall needed to update from a stable-key build.