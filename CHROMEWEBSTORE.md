# Chrome Web Store Listing — Good Old Finder

> Last Updated: 2026-12-18

## Store Listing

**Extension Name**
Good Old Finder

**Short Description**
Shows an "Available on GOG" button directly on Steam game pages when a DRM-free GOG version exists.

**Detailed Description**
Good Old Finder helps PC gamers discover DRM-free GOG releases while browsing the Steam store.

Key Features
Displays a clean "Available on GOG" button next to the purchase options on matching Steam game pages
Opens the exact matching GOG store page in a new tab with one click
Leaves unmatched Steam pages completely untouched
Includes a lightweight three-tab popup (**Status** | **Settings** | **Legal & Licenses**) with light/dark theme support, indexed game counts, a manual Refresh button, privacy-first opt-in settings (automatic catalog updates off by default, potential matches, optional referral link tags), third-party service disclosures, and bundled open-source licenses & data-source attributions
Works offline using a built-in game catalog with optional updates from the open-source repository

How to Use
1. Install Good Old Finder in your browser.
2. Browse any game page on the Steam Store.
3. If the game is available DRM-free on GOG, click the orange "Available on GOG" button near the Buy or Add to Cart section to open its GOG store page.
4. Click the Good Old Finder toolbar icon anytime to view catalog status, refresh the game list, or review third-party licenses and attributions in the Legal & Licenses tab.

Privacy and Permissions
Good Old Finder checks game matches entirely on your device using a static, open-source catalog file. It never tracks your browsing history, collects personal information, or sends the Steam pages you visit to any external server.

Support and Source Code
Good Old Finder is open source. Report missing or mismatched games, view the catalog, or contribute on GitHub at https://github.com/azocloud/good-old-finder/issues

**Category**
Shopping

**Single Purpose**
Displays a direct link to the matching DRM-free GOG store page when viewing an eligible game on Steam.

**Primary Language**
English

## Graphics & Assets

| Asset | Dimensions | Status | Filename |
|-------|-----------|--------|----------|
| Store Icon | 128×128 PNG | ✅ Ready | `extension/assets/icons/icon-128.png` |
| Screenshot 1 | 1280×800 or 640×400 | ⬜ Not created | |
| Screenshot 2 | 1280×800 or 640×400 | ⬜ Not created | |
| Screenshot 3 | 1280×800 or 640×400 | ⬜ Not created | |
| Small Promo Tile | 440×280 | ⬜ Not created | |
| Marquee Promo Tile | 1400×560 | ⬜ Not created | |

### Screenshot Notes
- Screenshot 1: Steam store game page (e.g., The Witcher 3: Wild Hunt) showing the orange "Available on GOG" button cleanly integrated next to the Steam purchase area.
- Screenshot 2: Extension toolbar popup showing the **Status**, **Settings** (theme, opt-in automatic updates, potential matches, opt-in referral tag, privacy info), and **Legal & Licenses** tabs.
- Screenshot 3: Side-by-side comparison showing an unmatched Steam game page remaining completely unmodified.

## Permissions Justification

| Permission | Type | Justification |
|------------|------|---------------|
| `storage` | permissions | Stores user preferences (theme, GOG link language, optional features) locally in `storage.local` while the game catalog is cached locally in IndexedDB so lookups work instantly and offline without network access. |
| `https://cdn.jsdelivr.net/*` | optional_host_permissions | Not requested at install time. Requested at runtime only when the user manually clicks "Refresh Data" or enables "Automatic catalog updates" in Settings, allowing the extension to fetch updated `data/steam_to_gog.json` (and `data/steam_to_gog_potential.json`) catalog snapshots from jsDelivr CDN. |

## Privacy & Data Use

### Data Collection

**Does the extension collect user data?** No

| Data Type | Collected? | Transmitted Off-Device? | Purpose | Shared with Third Parties? |
|-----------|-----------|------------------------|---------|---------------------------|
| Personally identifiable info | No | No | N/A | No |
| Health info | No | No | N/A | No |
| Financial info | No | No | N/A | No |
| Authentication info | No | No | N/A | No |
| Personal communications | No | No | N/A | No |
| Location | No | No | N/A | No |
| Web history | No | No | N/A | No |
| User activity | No | No | N/A | No |
| Website content | No | No | N/A | No |

### Data Use Certification
- [x] Data is NOT sold to third parties
- [x] Data is NOT used for purposes unrelated to the extension's core functionality
- [x] Data is NOT used for creditworthiness or lending purposes

## Privacy Policy

**Privacy Policy URL**
https://github.com/azocloud/good-old-finder/blob/main/docs/licenses-and-data.md

> Summary: Good Old Finder does not collect, store, or transmit any personal data, browsing history, or visited URLs. All Steam App ID lookups happen locally on the user's device against the bundled or cached `steam_to_gog.json` mapping file.

## Distribution

**Visibility**: Public
**Regions**: All regions

## Developer Info

**Publisher Name**
azocloud

**Contact Email**
See GitHub repository maintainer contact at https://github.com/azocloud/good-old-finder

**Support URL / Email**
https://github.com/azocloud/good-old-finder/issues

**Homepage URL**
https://github.com/azocloud/good-old-finder

## Version History

| Version | Date | Changes | Status |
|---------|------|---------|--------|
| 0.2.0 | 2026-12-18 | Move jsDelivr CDN to `optional_host_permissions` (prompted only on manual refresh or enabling automatic catalog updates), add GOG link language setting, add automatic i18n localization (`en`, `de`, `es`, `fr`), and include `google-genai` in the bundled license manifest | Draft |
| 0.1.0 | 2026-12-11 | Initial Chrome & Firefox MV3 release | Published |

## Review Notes

### Known Issues / Limitations
- The content script runs only on `https://store.steampowered.com/app/*` and reads only the Steam App ID from the current page URL to perform a local dictionary lookup. No page data or browsing history is transmitted anywhere.
- Each release package (`dist/chrome` and `dist/firefox`) automatically bundles a build-time `data/licenses.json` file (generated by `extension/scripts/generate-licenses.mjs` from root `LICENSE`, `NOTICE`, `licenses/CC-BY-4.0.txt`, `licenses/CC-BY-NC-4.0.txt`, `licenses/APACHE-2.0.txt`, and declared runtime/build dependencies) and displays it in the popup's **Legal & Licenses** tab without any network requests.
- Store screenshots (`1280×800`) and a direct public privacy policy page should be finalized before Chrome Web Store submission.
