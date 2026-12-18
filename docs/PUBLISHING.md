# Publishing & Release Guide — Good Old Finder Extension

This document explains how the automated browser extension release pipeline works, what one-time repository configuration is required, how to cut new releases, how users receive updates, and how to migrate to public browser stores later.

---

## 1. How the Release Pipeline Works

The GitHub Actions workflow in [`.github/workflows/release.yml`](../.github/workflows/release.yml) runs automatically whenever a Git tag is pushed (`on.push.tags: ['*']`) and executes three sequential jobs:

1. **`version-gate` (Tag-to-Version Gate):**
   - Runs [`extension/scripts/check-release-version.mjs`](../extension/scripts/check-release-version.mjs) as the very first step.
   - Reads the authoritative extension version from [`extension/manifests/base.json`](../extension/manifests/base.json) and checks [`extension/package.json`](../extension/package.json) for sync (without ever mutating repository files).
   - Strips at most one optional leading `v` from the pushed Git tag (e.g., `v0.1.0` → `0.1.0`; `0.1.0` → `0.1.0`; `vv0.1.0` → `v0.1.0`).
   - **If the tag does not match** `base.json` (for example, `data-2026-12-12` or `v0.2.0` while `base.json` is `0.1.0`), it logs a clear mismatch notice, writes a summary, and **exits cleanly with status `0`**. Downstream build, signing, release, and `updates.json` jobs are skipped (`should_release == 'false'`).

2. **`build-and-release` (Build, Validate, Sign, and Release):**
   - Verifies that `extension/package.json` matches `extension/manifests/base.json` and that Mozilla AMO API credentials are configured.
   - Installs extension dependencies (`npm ci`) and runs `npm run lint`, `npm run typecheck`, `npm run build`, and `npm test` (validating both `dist/chrome` and `dist/firefox`, including the minimal-cache and license-bundle checks).
   - Runs Mozilla's `web-ext` linter (`npm run lint:firefox` / `make lint-firefox`) with `--self-hosted --warnings-as-errors` against `extension/dist/firefox`.
   - Packages `extension/dist/chrome/` into `good-old-finder-chrome.zip` (with `manifest.json` at the archive root) for free, persistent Chrome installation via Developer Mode.
   - Creates a clean source archive from committed `HEAD` (containing `README.md` at the archive root promoted from [`extension/README.md`](../extension/README.md), `extension/` with original TypeScript sources under `extension/src/`, `data/steam_to_gog*.json`, and license texts `LICENSE`, `NOTICE`, `licenses/`, while excluding `Makefile`, repo root docs, CI workflows, the entire `pipeline/` directory, `node_modules/`, and `dist/`) and signs `extension/dist/firefox` through Mozilla AMO's free **`--channel=unlisted`** API via `web-ext sign` (`WEB_EXT_API_KEY` / `WEB_EXT_API_SECRET` env vars, `--upload-source-code`, `--amo-metadata extension/manifests/amo-metadata.json`, and `--approval-timeout=900000`), producing `good-old-finder-firefox.xpi`.
   - Uploads `/tmp/release-artifacts/` via `actions/upload-artifact@v7` (`retention-days: 7`) immediately after signing so the signed `.xpi` is preserved even if a downstream step fails.
   - Creates (or updates) the GitHub Release for the matching tag and attaches the two artifacts using **stable, version-independent filenames**:
     - `good-old-finder-firefox.xpi`
     - `good-old-finder-chrome.zip`
   - Because filenames never change, `https://github.com/azocloud/good-old-finder/releases/latest/download/good-old-finder-firefox.xpi` and `.../good-old-finder-chrome.zip` always point to the newest release.

3. **`publish-updates` (Direct-Repo Firefox `updates.json` on `main`):**
   - Checks out the `main` branch, runs [`extension/scripts/update-firefox-updates.mjs`](../extension/scripts/update-firefox-updates.mjs) against [`extension/updates.json`](../extension/updates.json) to add/update the released version entry (with its tag-pinned `.xpi` HTTPS download URL, `sha256:` digest, and `strict_min_version`), commits and pushes the updated `extension/updates.json` back to `main`, and sends a best-effort purge request to `purge.jsdelivr.net`.
   - Firefox clients read `https://cdn.jsdelivr.net/gh/azocloud/good-old-finder@main/extension/updates.json`, matching `browser_specific_settings.gecko.update_url` in [`extension/manifests/firefox.json`](../extension/manifests/firefox.json). jsDelivr serves the manifest as `application/json` over HTTPS via CDN.
   - **No recursive workflow runs:** `.github/workflows/release.yml` only triggers on tag pushes (`on.push.tags`), pushes made using `GITHUB_TOKEN` never trigger GitHub Actions workflows, and the commit message includes `[skip ci]` so future branch workflows are also skipped.

---

## 2. One-Time Manual Setup Prerequisites

Complete these steps once in Mozilla Developer Hub and GitHub repository settings before pushing your first release tag:

### A. Generate Mozilla AMO API Credentials (Free)
1. Sign in to [Mozilla Add-on Developer Hub](https://addons.mozilla.org/developers/addon/api/key/) with a free Firefox/Mozilla account.
2. Under **Manage API Keys**, generate a new JWT key pair:
   - **JWT issuer** (e.g., `user:12345678:999`)
   - **JWT secret**
3. No paid developer fee is required for Firefox unlisted signing.

### B. Add GitHub Repository Secrets
In your GitHub repository, open **Settings → Secrets and variables → Actions → New repository secret** and create:
- `AMO_JWT_ISSUER` — your Mozilla AMO JWT issuer
- `AMO_JWT_SECRET` — your Mozilla AMO JWT secret

### C. Verify GitHub Actions Permissions
Open **Settings → Actions → General**:
- Ensure **Actions permissions** allow workflows to run in the repository.
- Under **Workflow permissions**, ensure workflows have read/write permissions (or leave the default if explicit per-job `permissions: contents: write` in `.github/workflows/release.yml` is permitted by your organization/repository policy). Both `build-and-release` (creating releases) and `publish-updates` (pushing `extension/updates.json` to `main`) require `contents: write`.

### D. `main` Branch Protection Note (If Enabled)
If you enable branch protection or rulesets on `main` (such as requiring pull requests or restricting direct pushes), `publish-updates` needs permission to push `extension/updates.json` directly to `main`. Either allow `github-actions[bot]` / GitHub Actions in the bypass list or keep direct pushes allowed for the repository's `GITHUB_TOKEN`.

---

## 3. Step-by-Step Guide: Cutting a New Release

1. **Bump the extension version in the repository** (do not rely on CI to rewrite versions):
   - Update `"version"` in [`extension/manifests/base.json`](../extension/manifests/base.json) (e.g., `"0.2.0"`).
   - Update `"version"` to the exact same value in [`extension/package.json`](../extension/package.json) (and optionally add an entry to [`CHROMEWEBSTORE.md`](../CHROMEWEBSTORE.md)).
2. **Verify locally before committing:**
   ```bash
   cd extension
   npm ci
   npm run lint
   npm run typecheck
   npm run build
   npm test
   npm run lint:firefox   # or `make lint-firefox` from repo root
   ```
   All checks—including `web-ext lint`—must pass with zero errors and zero warnings.
3. **Commit and merge to `main`:**
   ```bash
   git add extension/manifests/base.json extension/package.json
   git commit -m "chore(extension): bump version to 0.2.0"
   git push origin main
   ```
4. **Create and push the matching Git tag:**
   ```bash
   git tag v0.2.0
   git push origin v0.2.0
   ```
   (Both `v0.2.0` and `0.2.0` match `"0.2.0"` in `extension/manifests/base.json`.)
5. **Monitor the workflow run:**
   - Open the **Actions** tab → **Release Browser Extension** and confirm `version-gate`, `build-and-release`, and `publish-updates` all succeed.
   - Verify the GitHub Release page has both `good-old-finder-firefox.xpi` and `good-old-finder-chrome.zip`.
   - Verify [`extension/updates.json`](../extension/updates.json) on `main` (and `https://cdn.jsdelivr.net/gh/azocloud/good-old-finder@main/extension/updates.json`) contains the new version, `sha256:` hash, and GitHub Release `.xpi` URL. *(Note: the workflow triggers a best-effort `purge.jsdelivr.net` request immediately after pushing to `main`; if skipped or delayed, jsDelivr refreshes `@main` automatically on its CDN TTL.)*

### Common Pitfalls & Troubleshooting

| Symptom | Cause | Fix |
|---------|-------|-----|
| Workflow completes green in ~10s without building | Pushed tag did not match `extension/manifests/base.json` `version` | Expected behavior for non-release tags. Bump `base.json` + `package.json` first, commit, and push a matching tag. |
| `build-and-release` fails on `package_in_sync` | `extension/package.json` and `extension/manifests/base.json` have different `version` values | Align both files, commit, and push a new matching tag. |
| AMO error: *"Version X.Y.Z already exists"* | Mozilla AMO permanently reserves every uploaded version number (even if a prior run failed or was cancelled) | Bump `version` in `base.json` and `package.json` (e.g., `0.1.1`), commit, and tag `v0.1.1`. Never reuse a failed AMO version. |
| `publish-updates` fails on `git push origin HEAD:main` | Branch protection or ruleset on `main` blocks direct pushes from `github-actions[bot]`, or `GITHUB_TOKEN` lacks write permission | Allow `github-actions[bot]` to bypass branch protection on `main` and ensure Actions `contents: write` is enabled in **Settings → Actions → General**. |
| AMO error: `401 Unauthorized` — `"Error decoding signature."` | `AMO_JWT_ISSUER` was recognized by AMO, but HMAC-SHA256 verification against `AMO_JWT_SECRET` failed (mismatched/truncated secret, accidental whitespace/newline, or copied from a different key pair) | Re-copy the matching **JWT secret** (or revoke and generate a fresh key pair at [Mozilla Add-on Developer Hub](https://addons.mozilla.org/developers/addon/api/key/)) and update both `AMO_JWT_ISSUER` and `AMO_JWT_SECRET` in GitHub Secrets. Because the upload was rejected before registration, the version number is **not** consumed on AMO. |
| `web-ext sign` times out waiting for approval | AMO queued the submission for manual review (common on the very first submission of a new add-on ID) | Wait for Mozilla's review email; once approved, re-run or bump patch version to download/publish cleanly. |

---

## 4. Reproducible Firefox Build Instructions (AMO Source Review)

Good Old Finder compiles TypeScript sources via `esbuild` (`bundle: true`, `minify: false`, `format: 'iife'`) and generates `dist/firefox/data/licenses.json` deterministically from committed project metadata. The workflow uploads a clean source ZIP via `--upload-source-code` (containing `README.md` at the archive root promoted from [`extension/README.md`](../extension/README.md), `extension/`, `data/steam_to_gog*.json`, and license text files `LICENSE`, `NOTICE`, `licenses/` — never `Makefile`, repo root docs, CI workflows, or `pipeline/`) so Mozilla reviewers can reproduce `extension/dist/firefox/` offline:

- **Build environment:** Ubuntu 24.04 LTS with **Node.js `24.14.0`** and **npm `11.9.0`** (matching Mozilla's default reviewer environment; pinned via `volta` in `extension/package.json` for local dev and via `actions/setup-node@v7` in `.github/workflows/release.yml`). Output is platform-independent across ARM64 and x86_64.
- **Build commands from the extracted source archive root:**
  ```bash
  cd extension
  npm ci
  npm run build:firefox
  ```
- **Output directory:** `extension/dist/firefox/` (matches the contents of the signed `.xpi` excluding Mozilla's `META-INF/` signature files with zero `diff -ru` differences, including `data/licenses.json`).

---

## 5. How Users Receive Updates

- **Extension Code & Manifest Updates:**
  - **Firefox (`>= 140.0`):** Firefox periodically checks `https://cdn.jsdelivr.net/gh/azocloud/good-old-finder@main/extension/updates.json` (configured via `browser_specific_settings.gecko.update_url`), verifies the `sha256:` digest and Mozilla's signature on the `.xpi`, and updates the extension automatically in the background. Users can also trigger an immediate check in `about:addons` → gear icon → **Check for Updates**.
  - **Chrome / Chromium:** Because the Chrome build is distributed outside the Chrome Web Store as a Developer Mode unpacked package, Chrome does **not** auto-update it. Users update manually by downloading the latest `good-old-finder-chrome.zip`, extracting it over the same folder on disk (overwriting existing files), and clicking **Reload** on the extension card at `chrome://extensions/`.
- **Game Match Catalog (`steam_to_gog.json`) Updates:**
  - Independently of extension version releases, **both** Firefox and Chrome extensions bundle a local catalog snapshot and allow manual refreshes via **Refresh Data** in the popup. Users can also opt in to automatic 24-hour catalog checks from jsDelivr CDN under **Settings → Automatic catalog updates** (disabled by default for privacy).

---

## 6. Migrating to Public Browser Stores Later

### Migrating Firefox to Public Mozilla Add-ons (AMO Listed)
1. **Keep the exact same Add-on ID:** Preserve `"id": "good-old-finder@azocloud.github.io"` in [`extension/manifests/firefox.json`](../extension/manifests/firefox.json) so existing users keep their settings and upgrade seamlessly.
2. **Remove `update_url`:** Public AMO listings **prohibit** `update_url` in `manifest.json`. Remove `"update_url"` from `extension/manifests/firefox.json` (and update `extension/tests/manifest.test.ts`).
3. **Switch `web-ext sign` to `--channel=listed`:** Update `.github/workflows/release.yml` so new releases submit to the public AMO channel (you may also provide `--amo-metadata` for store listing text), and remove `--self-hosted` from `lint:firefox` (`web-ext lint`) alongside removing `update_url` so `addons-linter` enforces public AMO rules.
4. **Seamlessly migrate existing self-hosted users onto AMO updates:**
   - Note that Mozilla does not allow switching an existing unlisted add-on ID directly if you created a separate public ID, so prefer publishing the listed version under the **same** ID if permitted by AMO, or follow Mozilla's transfer flow.
   - Once the first listed version (without `update_url`) is approved and hosted on `addons.mozilla.org`, publish **one final update** to [`extension/updates.json`](../extension/updates.json) on `main` whose `update_link` points to the public AMO `.xpi` download URL (with its matching `sha256:` hash).
   - Existing self-hosted Firefox users will automatically download that release via `updates.json`; because the newly installed manifest has no `update_url`, Firefox automatically switches those users to AMO's built-in updater for all future releases without requiring manual reinstallation.
   - After a transition period, retire the `publish-updates` job in `.github/workflows/release.yml`.

### Migrating Chrome to the Chrome Web Store
1. Register a Chrome Web Store developer account (one-time \$5 registration fee).
2. Complete the remaining screenshots and store assets tracked in [`CHROMEWEBSTORE.md`](../CHROMEWEBSTORE.md).
3. Upload `good-old-finder-chrome.zip` directly in the Chrome Developer Dashboard (`manifest.json` is already at the zip root, and the extension already includes `CHROMEWEBSTORE.md` justifications and the in-popup **Legal & Licenses** tab).
4. Optionally automate uploads in `.github/workflows/release.yml` via the Chrome Web Store Publish API, and update the Chrome **Install** button in [`README.md`](../README.md) to point to your Chrome Web Store listing URL.
