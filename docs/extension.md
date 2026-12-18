# Browser Extension (`extension/`)

The **Good Old Finder** browser extension is a cross-browser **Manifest V3** TypeScript extension targeting **Chrome** and **Firefox (`>= 140.0`)**.

---

## 1. Architecture & Modules

All source files live under `extension/src/`:

- `types.ts` — Shared TypeScript interfaces (`SteamToGogData`, `GogMatch`, `ThemePreference`, `ExtensionSettings`, `ProjectLicenseInfo`, `DataLicenseInfo`, `ThirdPartyServiceEntry`, `DataSourceLicenseEntry`, `LibraryLicenseEntry`, `LicensesBundle`, and runtime message types: `LOOKUP_APP`, `GET_STATUS`, `REFRESH_DATA`, `SET_PREFERENCES`).
- `browser-api.ts` — Typed cross-browser WebExtension wrapper around `globalThis.browser ?? globalThis.chrome`.
- `steam-parser.ts` — Pure URL helpers:
  - `extractSteamAppId(url)` extracts numeric Steam App IDs from `https://store.steampowered.com/app/<id>/...`.
  - `isSafeGogUrl(url)` strictly validates `https:` URLs on `gog.com` or `www.gog.com`.
  - `formatGogButtonUrl(url, enableReferralLinks)` returns plain GOG URLs by default, or appends `?utm_source=gof-good-old-finder-extension&utm_medium=referral` only when opted in.
- `idb-store.ts` — Browser IndexedDB wrapper (`gof_steam_to_gog_db`) storing `primary_matches`, `potential_matches`, and `meta` (`dataset_meta`) for O(1) key lookups. Always replaces datasets via full `deleteDatabase()` + atomic bulk insert rather than incremental diffing.
- `data-store.ts` — Persists small user settings (`gof_settings`) in `storage.local` and manages the IndexedDB lookup catalog: seeds from bundled `data/steam_to_gog*.json` on first load or extension version update (`onInstalled` + manifest version check), keeps automatic 24-hour background refresh from jsDelivr **disabled by default** for privacy (`autoUpdateCatalog: false`), and on manual **Refresh Data** always deletes the IndexedDB database before repopulating from remote (or cleanly restoring the bundled local files if the network request fails).
- `background.ts` — Ephemeral-safe MV3 background script/service worker handling `LOOKUP_APP`, `GET_STATUS`, `REFRESH_DATA`, and `SET_PREFERENCES`.
- `button-injector.ts` — Pure DOM helper targeting the primary Steam purchase block (`.game_area_purchase_game:not(.demo_above_purchase) .game_purchase_action` with fallbacks `.game_purchase_action`, `.game_area_purchase_game`).
  - Idempotent via `[data-gof-gog-button]`.
  - Wraps `<a class="gof-gog-btn" target="_blank" rel="noopener noreferrer">` (labeled **"Available on GOG"**, or **"Possibly on GOG"** with `.gof-gog-btn--potential` when `tier === 'potential'`) inside `<div class="gof-gog-action-bg" data-gof-gog-wrapper="true">`.
  - Checks `:scope > .game_purchase_action_bg` and calls `insertBefore(wrapper, existingActionBg)` when present (falling back to `appendChild(wrapper)`), placing the GOG button cleanly to the left of Steam's `[price | Add to Cart]` block so it aligns with Steam's purchase row without overlapping `.game_area_purchase_platform` OS icons.
  - Performs **zero DOM mutations** when the App ID is unmatched or the URL fails `isSafeGogUrl`.
- `content.ts` & `content.css` — Runs on `https://store.steampowered.com/app/*`, queries the background script via `LOOKUP_APP`, and injects the button inside `requestAnimationFrame` only when matched.
  - `.gof-gog-action-bg` matches Steam's `.game_purchase_action_bg` dimensions (`height: 32px`, `box-sizing: content-box`, `padding: 2px` → `36px` outer height, `margin-inline-end: 6px`).
  - `.gof-gog-btn` and `.gof-gog-btn--potential` are strictly sized to `height: 32px` (`box-sizing: border-box`, even under `@media (pointer: coarse)`) with a fixed warm burnt-orange palette (`#c2490d`, hover `#d15311`; independent of the popup's theme setting), accessible contrast, `:focus-visible` outline, `aria-description` on potential matches, `prefers-reduced-motion`, `prefers-contrast: more`, and `forced-colors: active` support.
- `popup/popup.html`, `popup/popup.ts`, `popup/legal-view.ts`, `popup/themes.css`, `popup/popup.css` — MV3-compliant three-tab popup UI (zero inline scripts or handlers) supporting both compact popup (`360px`) and full browser tab (`?view=tab`, opened via the top-right pop-out button using `tabs.create` without needing extra manifest permissions), neutral light/dark themes plus a WCAG AAA **High Contrast** theme, skip-to-content link, `aria-describedby` form hints, `>= 24×24px` target sizes, `prefers-reduced-motion` / `prefers-contrast` / `forced-colors` support, and a WAI-ARIA `role="tablist"`:
  - **Status** tab (`#tab-status` / `#panel-status`): Shows the indexed game count (with a hover/focus/click warning icon when automatic catalog updates are disabled), potential matches count or `Disabled` (with a hover/focus/click info icon when disabled), dataset generation timestamp (`Data generated`), last sync timestamp (`Last sync`), active data source (`bundled` / `IndexedDB cache` / `Remote (jsDelivr)`), and a manual **Refresh Data** button (`aria-busy`).
  - **Settings** tab (`#tab-settings` / `#panel-settings`): Custom **Theme** dropdown (`System` / `Light` / `Dark` / `High Contrast`), opt-in **Automatic catalog updates** (off by default for privacy), opt-in **Include potential matches**, opt-in **Append referral tag to GOG links** (`?utm_source=gof-good-old-finder-extension&utm_medium=referral`, off by default, no affiliate deal), and a privacy summary card.
  - **Legal & Licenses** tab (`#tab-legal` / `#panel-legal`): Supports click and keyboard navigation (`ArrowLeft`, `ArrowRight`, `Home`, `End`) toggling `aria-selected`, `tabindex`, focus, and `hidden` panels. On first activation, lazily loads `getExtensionUrl('data/licenses.json')` inside a vertically scrollable container (`max-block-size: 380px; overflow-x: hidden; overflow-y: auto;`) with full line-wrapping for long license text/badges and renders **Disclaimers** (including a direct link to the GitHub project repository `https://github.com/azocloud/good-old-finder`), **Third-Party Services & Data Protection** (jsDelivr CDN, GitHub Releases), **Data Sources & Attribution** (`kolioaris/steam-games` CC-BY-NC-4.0, `vllm-sr/d3-mini` Apache-2.0), **Project License** (MIT + `NOTICE`), **Data License** (CC-BY-4.0 for `data/*.json`), and a collapsed-by-default **Used Libraries** `<details>` section using strictly safe DOM APIs (`createElement`/`textContent`, zero `innerHTML`, strict `https:` links only, and `[role="alert"]` error fallback).

---

## 2. Manifests & Permissions

Base and browser-specific manifests live in `extension/manifests/`:
- `base.json` — Shared MV3 metadata, `permissions: ["storage"]`, `optional_host_permissions: ["https://cdn.jsdelivr.net/*"]` (requested at runtime only when the user manually clicks **Refresh Data** or enables **Automatic catalog updates**, never at install time), content script on `https://store.steampowered.com/app/*`.
- `chrome.json` — Chrome MV3 `background.service_worker` configuration.
- `firefox.json` — Firefox MV3 `background.scripts` configuration + `browser_specific_settings.gecko` (`id`: `good-old-finder@azocloud.github.io`, `strict_min_version`: `"140.0"`, `update_url`: `"https://cdn.jsdelivr.net/gh/azocloud/good-old-finder@main/extension/updates.json"`, `data_collection_permissions`: `{ "required": ["none"] }`) and `browser_specific_settings.gecko_android` (`strict_min_version`: `"142.0"`).

---

## 3. Build & Asset Scripts

- `extension/assets/icons/` — Committed `16×16`, `48×48`, and `128×128` PNG extension icons copied into each target bundle during build.
- `extension/scripts/generate-licenses.mjs` — Exports `generateLicensesBundle(repoRoot, extensionRoot)` (also runnable via `npm run generate:licenses`) with zero network calls at build time, compiling root `LICENSE`, `NOTICE`, `licenses/CC-BY-4.0.txt`, `licenses/CC-BY-NC-4.0.txt`, `licenses/APACHE-2.0.txt`, `extension/package.json` + `node_modules/`, and `pipeline/pyproject.toml` + `.venv/*.dist-info` (with `pipeline/uv.lock` fallback) into a `version: 1` `LicensesBundle` JSON payload.
- `extension/scripts/build.mjs` — Uses `esbuild` to bundle Chrome and Firefox targets into:
  - `extension/dist/chrome/`
  - `extension/dist/firefox/`
  copying the repository root `data/steam_to_gog.json` and `data/steam_to_gog_potential.json` into each build directory and automatically generating `dist/<target>/data/licenses.json` during `npm run build`, `npm run build:chrome`, `npm run build:firefox`, and `make build-extension`.

---

## 4. Development & Testing

```bash
cd extension
npm install
npm run typecheck
npm run lint
npm run build        # builds both Chrome and Firefox into extension/dist/
npm run build:chrome
npm run build:firefox
npm run lint:firefox # validates dist/firefox with Mozilla web-ext lint (or `make lint-firefox` from repo root)
npm test             # runs Vitest + jsdom suite
```

See [PUBLISHING.md](PUBLISHING.md) for automated release packaging, Mozilla AMO unlisted signing, and Firefox `updates.json` deployment.
