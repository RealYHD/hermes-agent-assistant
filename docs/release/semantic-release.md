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
- **The Android track is untouched by semantic-release** — `gradle/libs.versions.toml`,
  `scripts/bump-android-version.sh`, and `release-android.yml` keep their
  tag-driven flow. Since the sideload-only switch, `release-android.yml`
  builds the sideload APK and attaches it (with checksums) to the GitHub
  Release; the Play preflight/listing/approval workflows are removed.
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
| `.releaserc.json` | Plugin-scope config: commit-analyzer → release-notes-generator → changelog (`CHANGELOG.md`, `changelogTitle` keeps the preamble above new sections) → exec (`prepareCmd` runs the sync script with `${nextRelease.version}`) → `@semantic-release/git` (explicit asset list incl. `CHANGELOG.md`) → `@semantic-release/github`. No `branches` override — semantic-release defaults (which include `main`) apply. |
| `scripts/sync-release-version.py` | Writes `${nextRelease.version}` into the six plugin-owned metadata files, normalizes the fresh CHANGELOG heading to `## [Plugin <version>] - <date>`, and validates with `scripts/check-plugin-version-sync.py --expect`. |
| `package.json` (root, `"private": true`) + `package-lock.json` | Release tooling only. Pinned: `semantic-release@25.0.9`, `@semantic-release/exec@7.1.0`, `@semantic-release/git@11.0.1`, `@semantic-release/changelog@8.0.0`, `@commitlint/cli@21.3.0`, `@commitlint/config-conventional@21.3.0`. Not published, not part of the pnpm workspace contract. Both are force-added past the `.gitignore` root-manifest anchor (the same precedent as `user-docs/package.json`). |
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
- **Release notes are now automatic.** The published GitHub Release body
  comes from `@semantic-release/release-notes-generator` (conventional
  commits); `release-plugin.yml` only uploads wheel/sdist assets with
  `gh release upload` and no longer overwrites the body from
  `PLUGIN_RELEASE_NOTES.md` (the file remains for historical reference).
- **Root `package.json` vs `pnpm-lock.yaml`.** CI never runs pnpm at the
  repository root, so nothing breaks; but a manual `pnpm install` at the root
  would now want to re-lock against the new root `package.json`.
- **Extra CI run.** The release commit intentionally omits `[skip ci]` so the
  subsequent tag push is never suppressed; the follow-up run exits quickly
  with "no release" because the new tag already points at `HEAD`.

## Changelog and release notes (automatic)

Since the sideload-only switch, the plugin track's changelog and release
notes are generated from conventional commits:

- **GitHub Release body** — `@semantic-release/release-notes-generator`
  drafts it from `feat:`/`fix:`/`BREAKING CHANGE` commits;
  `@semantic-release/github` publishes it with the tag.
- **CHANGELOG.md** — `@semantic-release/changelog` prepends the generated
  notes below the file preamble (`changelogTitle`); `scripts/sync-release-version.py`
  then normalizes the fresh heading to this repo's `## [Plugin <version>] - <date>`
  convention (the heading `release-plugin.yml` validates). Hand-written
  history is preserved untouched. `CHANGELOG.md` is part of the
  `@semantic-release/git` asset list, so the generated section is committed
  with the version bump.
- **Assets** — `release-plugin.yml` no longer renders
  `PLUGIN_RELEASE_NOTES.md` into the release body; it uploads
  wheel/sdist/checksums with `gh release upload --clobber`, leaving the
  semantic-release body in place.

The Android track keeps its hand-written `RELEASE_NOTES.md` (validated by
`scripts/check-android-release-notes.py`) because it is not managed by
semantic-release.

## Commit linting

`commitlint.config.js` extends `@commitlint/config-conventional`:

- Every commit on a PR or pushed to `main` must use a conventional type
  (`feat`, `fix`, `chore`, `docs`, `ci`, …); scopes are free-form
  (`fix(android): …`, `fix(release): …`).
- semantic-release's own `chore(release): plugin X` commits are ignored
  (they embed the generated notes in the body); merge commits are ignored
  by commitlint defaults.
- `.github/workflows/ci-commits.yml` runs `commitlint --from <base> --to
  <head>` on pull requests and on pushes to `main` (falling back to a
  bounded `HEAD~25` window when the push base is unknown).
