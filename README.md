# Good Old Finder

![Banner](./assets/logo_with_product-name.png)

[![Install for Firefox](https://img.shields.io/badge/Firefox-Install_Extension-FF7139?style=for-the-badge&logo=firefox-browser&logoColor=white)](https://github.com/azocloud/good-old-finder/releases/latest/download/good-old-finder-firefox.xpi)
[![Download for Chrome](https://img.shields.io/badge/Chrome-Download_ZIP-4285F4?style=for-the-badge&logo=google-chrome&logoColor=white)](https://github.com/azocloud/good-old-finder/releases/latest/download/good-old-finder-chrome.zip)
![Version](https://img.shields.io/github/downloads/azocloud/good-old-finder/total?style=for-the-badge)
![Version](https://img.shields.io/github/package-json/v/azocloud/good-old-finder?filename=extension%2Fpackage.json&style=for-the-badge)

Direct links: [Firefox `.xpi` (latest)](https://github.com/azocloud/good-old-finder/releases/latest/download/good-old-finder-firefox.xpi) · [Chrome `.zip` (latest)](https://github.com/azocloud/good-old-finder/releases/latest/download/good-old-finder-chrome.zip) · [All Releases](https://github.com/azocloud/good-old-finder/releases)

**Good Old Finder** is an open-source browser extension and automated matching pipeline that lets you know when a game on the Steam Store is also available DRM-free on **GOG.com**.

When you visit a matching `store.steampowered.com/app/<id>` page, the extension displays a clean **"Available on GOG"** button right next to Steam's purchase block. When a game is not on GOG, your Steam page is left completely untouched.

---

## Install information

Use the buttons above to download the correct version for your browser.

### Firefox (`>= 140.0`): Direct Install with Auto-Updates
1. Click **Install for Firefox** above (or download `good-old-finder-firefox.xpi`, open `about:addons`, click the gear icon, and choose **Install Add-on From File…**).
2. Confirm the prompt to add **Good Old Finder**.
3. The Mozilla-signed extension stays installed permanently across browser restarts and **updates automatically** via GitHub Releases (jsDelivr).

### Chrome / Chromium: Permanent Developer Mode Install (requires manual updates)
1. Click **Download for Chrome** above (`good-old-finder-chrome.zip`) and extract it to a **permanent folder** on your computer (do not delete or move this folder after loading).
2. Open `chrome://extensions/` and enable **Developer mode** (top right).
3. Click **Load unpacked** and select the extracted folder (containing `manifest.json`).
4. The extension stays installed permanently across browser restarts. When a new release is published, download the latest ZIP, extract it over the same folder, and click **Reload** on `chrome://extensions/` (you can refresh the game catalog anytime in the popup, or opt in to automatic 24-hour updates in **Settings**).

---

## How It Works

The extension uses a local copy of the id matching data between gog and steam. All requests to external sites are opt-in.

This data is updated and can be loaded into the extension without updating the extension itself.

---

## Quickstart Development

### Prerequisites
- **Python `>= 3.12`** and [`uv`](https://docs.astral.sh/uv/) (for the data pipeline)
- **Node.js `24.14.0`** and **npm `11.9.0`** (for the browser extension; auto-selected if [Volta](https://volta.sh/) is installed)

### Setup & Verify Everything

```bash
# Install pipeline and extension dependencies
make setup

# Run all unit tests & checks
make test
make lint
make check-file-limits

# Build Chrome, Firefox Manifest V3 extension bundles
make build-extension
```

---

## Loading the Unpacked Extension

Build both targets first:

```bash
make build-extension
```

### Chrome / Chromium
1. Open `chrome://extensions/`
2. Enable **Developer mode** (top right)
3. Click **Load unpacked** and select `extension/dist/chrome/`

### Firefox (`>= 140.0`)
1. Open `about:debugging#/runtime/this-firefox`
2. Click **Load Temporary Add-on…**
3. Select `extension/dist/firefox/manifest.json`

See [docs/extension.md](docs/extension.md), [docs/PUBLISHING.md](docs/PUBLISHING.md), and [CHROMEWEBSTORE.md](CHROMEWEBSTORE.md) for extension architecture, automated release signing, and store listing details.

---

## Licenses & Data Policy Summary

- **Source Code License (MIT):** The software and source code of Good Old Finder (browser extension, pipeline, build scripts, and documentation) are licensed under the **MIT License** ([LICENSE](LICENSE)).
- **Custom Data License (CC BY 4.0):** All custom JSON data files in the `data/` directory (`data/*.json`, including `steam_to_gog.json`, `steam_to_gog_potential.json`, `gog_catalog_cache.json`, `unmatched_gog.json`, and `manual_overrides.json`) are licensed under **Creative Commons Attribution 4.0 International (CC BY 4.0)** — full license text at [licenses/CC-BY-4.0.txt](licenses/CC-BY-4.0.txt) ([human-readable summary](https://creativecommons.org/licenses/by/4.0/)). When reusing or sharing these data files, please provide attribution to **Good Old Finder (azocloud)** with a link to this repository and indicate if changes were made.
- **Third-Party Notices & Attributions:** Third-party attributions and independent project/trademark disclaimers live in [NOTICE](NOTICE), with verbatim official license texts committed offline at [licenses/CC-BY-NC-4.0.txt](licenses/CC-BY-NC-4.0.txt) (`kolioaris/steam-games`) and [licenses/APACHE-2.0.txt](licenses/APACHE-2.0.txt) (`vllm-sr/d3-mini`).
- **Strict Minimal-Cache and No-Redistribution Invariant:** Committed `data/*.json` files NEVER store descriptions, prices, screenshots, reviews, tags, or developer lists. A runtime storage guard rejects any forbidden field before writing, including in the local-only, gitignored `match_log.sqlite3` (`data/match_log.sqlite3*`, `*.sqlite3*`) audit log.
