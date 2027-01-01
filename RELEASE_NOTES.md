# Hermes Agent Assistant Android v1.20.0

**Release Date:** January 1, 2027

## Download

> Installing on your phone? Download the sideload APK attached to this release and tap it. This fork is **sideload-only** — there is no Play distribution. Android may show a warning on first install because the build is debug-signed unless a release keystore is configured in CI.

Verify the download against `SHA256SUMS.txt`.

## Summary

First release of the RealYHD fork. Restores chat, edit/regenerate, and model switching against Hermes gateway v1.1.2+ (the session-authority protocol changes that broke the upstream app), fixes a voice-connect crash and a navigation replay bug, and simplifies the release pipeline to sideload-only.

## Fixed

- Every chat send was refused with `Gateway invalid_params` against Hermes v1.1.2+ — `prompt.submit` now carries a per-send `submission_id` (upstream #906).
- Edit/regenerate sent truncation parameters the canonical gateway contract forbids; it now fences a `session.mutate` rewind first, then submits plainly (upstream #911).
- The model picker used `config.set key=model`, which the canonical gateway refuses; it now uses revision-fenced `session.mutate operation='model'` with one conflict retry (upstream #911).
- Dashboard voice ticket-mint failures crashed the app; they now surface as recoverable voice errors with the standard TTS fallback (upstream #904).
- Navigation-route intents replayed when the activity was re-created, and archived sessions could be restored as the last session; both are fixed (upstream #917).

## Changed

- The `android-v*` release pipeline builds the sideload APK directly and attaches it to the GitHub Release (Obtainium/Komi-trackable); Play preflight, listing, and approval workflows are removed.
- Semantic-release now manages the plugin `server-v*` track.

## Install / Verify

- App version: **1.20.0** (versionCode **61**).
- Requires a Hermes gateway v1.1.2+ (session-authority aware). Legacy gateways keep the pre-authority frame behavior.
- Existing connections, profiles, sessions, history, and drafts are preserved.
- All five fixes are covered by unit tests (MockWebServer authority harness, voice routing, Robolectric nav latch). Physical-device verification against a live gateway is the remaining smoke test.
