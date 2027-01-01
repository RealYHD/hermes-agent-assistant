# semantic-release for the Plugin (`server-v*`) track

> New file — it documents the `feat/semantic-release` change without touching
> `RELEASE.md`. Read it together with `RELEASE.md` ("Release Tracks And
> Versioning"), which stays authoritative for all three surfaces.

## Scope decision: plugin track only

This repository ships three **independently versioned** surfaces
(`android-v*`, `server-v*`, `desktop-v*`). semantic-release is
single-version by nature: one tag format, one version file, one linear
version history. The least invasive integration that fits both facts is:

- **semantic-release automates the Plugin (`server-v*`) lane only.**
  It owns `pyproject.toml` + the plugin/dashboard metadata and creates
  `server-v<version>` tags from `main`.
- **The Android track is untouched** — `gradle/libs.versions.toml`,
  `scripts/bump-android-version.sh`, `approve-release-android.yml`,
  `release-android.yml`, and the Play preflight/approval gates behave
  exactly as documented in `RELEASE.md`.
- **The CLI+UI track is untouched** — `desktop/package.json`,
  `npm version`, `release-cli.yml`, and its approval gate are unchanged.

Rationale (also recorded in the `feat:` commit message): giving
semantic-release a bare `v${version}` tag format (the pattern used in the
owner's single-version repos) would collide with this repo's historical bare
`v*` Android tags and would bypass `release-plugin.yml`, which only triggers
on `server-v*`. Using `tagFormat: "server-v${version}"` keeps semantic-release
as *automation inside* the existing lane instead of a fourth parallel lane.

## What was added

| File | Purpose |
|---|---|
| `.releaserc.json` | Plugin-scope config: commit-analyzer → release-notes-generator → exec (`prepareCmd` runs the sync script with `${nextRelease.version}`) → `@semantic-release/git` (explicit asset list) → `@semantic-release/github`. No `branches` override — semantic-release defaults (which include `main`) apply. |
| `scripts/sync-release-version.py` | Writes `${nextRelease.version}` into the six plugin-owned metadata files and validates with `scripts/check-plugin-version-sync.py --expect`. |
| `package.json` (root, `"private": true`) + `package-lock.json` | Release tooling only. Pinned: `semantic-release@25.0.9`, `@semantic-release/exec@7.1.0`, `@semantic-release/git@11.0.1`. Not published, not part of the pnpm workspace contract. Both are force-added past the `.gitignore` root-manifest anchor (the same precedent as `user-docs/package.json`). |
| `.github/workflows/release-semantic.yml` | Push-to-`main` gated job with `contents/issues/pull-requests: write`; runs `npm ci && npx semantic-release`. |

`scripts/sync-release-version.py` updates exactly the files
`scripts/bump-plugin-version.sh` updates (`pyproject.toml`,
`plugin/relay/__init__.py`, `plugin/plugin.yaml`,
`plugin/dashboard/manifest.json`, `plugin/dashboard/package.json`,
`plugin/dashboard/package-lock.json`), so the manual bump script and the
automated sync are interchangeable.

## How the tracks coexist

1. Conventional commits (`feat:`/`fix:`/`chore:` …) accumulate on `dev` and
   merge to `main` as today.
2. On push to `main`, `release-semantic.yml` runs semantic-release. If there
   are releasable commits since the last `server-v*` tag, it computes the next
   plugin version, syncs the six metadata files, commits them
   (`chore(release): plugin <version>`), tags `server-v<version>`, and writes
   GitHub Release notes.
3. The **existing, unmodified** `.github/workflows/release-plugin.yml` fires
   on that `server-v*` tag, validates metadata + CHANGELOG heading, runs plugin
   tests, builds the wheel/sdist, and publishes the
   `Hermes-Relay Plugin v<version>` GitHub Release with artifacts.
4. Android and CLI+UI releases continue through their own bump scripts,
   approval workflows, and `android-v*` / `desktop-v*` tags — semantic-release
   never sees those lanes.
5. The manual plugin path still works: `bash scripts/bump-plugin-version.sh`
   plus the approval workflow remains valid, and semantic-release will simply
   pick up whatever `server-v*` tag is newest when it runs next.

## Known gaps / follow-ups (read before enabling)

- **CHANGELOG heading gate.** `release-plugin.yml` requires a
  `## [Plugin <version>]` heading in `CHANGELOG.md`. The sync script does not
  create it (that would diverge from the Keep-a-Changelog flow in
  `RELEASE.md`). Either add the heading as part of the release commit, or
  relax that check in `release-plugin.yml` in a follow-up change.
- **Branch protection.** `@semantic-release/git` pushes the version-sync
  commit straight to `main`. If the GitHub ruleset forbids direct pushes to
  `main` (see `RELEASE.md` "Branch protection"), the job will fail closed;
  the ruleset must allow the Actions bot identity for this job (or the lane
  must be re-pointed at `dev` + the existing approval flow).
- **Cross-surface commits.** The default commit-analyzer counts *every*
  `feat:`/`fix:` on `main`, including `fix(android): …` and
  `fix(desktop): …`, as a plugin release. Scope-filtered `releaseRules` are a
  possible follow-up; this change deliberately keeps the stock analyzer to
  match the established convention.
- **Release-note duplication.** semantic-release drafts notes from commits
  while `PLUGIN_RELEASE_NOTES.md` remains the hand-written body of record;
  the tag workflow's rendered notes win for the published Release.
- **Root `package.json` vs `pnpm-lock.yaml`.** CI never runs pnpm at the
  repository root, so nothing breaks; but a manual `pnpm install` at the root
  would now want to re-lock against the new root `package.json`.
- **Extra CI run.** The release commit intentionally omits `[skip ci]` so the
  subsequent tag push is never suppressed; the follow-up run exits quickly
  with "no release" because the new tag already points at `HEAD`.
