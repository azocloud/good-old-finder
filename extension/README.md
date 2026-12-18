# Good Old Finder — Browser Extension

Cross-browser **Manifest V3** extension (Chrome & Firefox) built from TypeScript sources under `src/`. When you visit a matching `store.steampowered.com/app/<id>` page, it injects an **"Available on GOG"** button next to Steam's purchase block.

---

## Reproducible Firefox Build Instructions (Mozilla AMO Review)

### Build Environment

- **Operating System:** Ubuntu 24.04 LTS (Linux, x86_64). Matches Mozilla's default reviewer environment (`Ubuntu 24.04.4 LTS`, `Node 24.14.0`, `npm 11.9.0`); `extension/package-lock.json` includes multi-architecture optional dependencies (including `@esbuild/linux-arm64`), and the build output is platform-independent and reproduces byte-for-byte identically on both **ARM64** and **x86_64**.
- **Required Runtime Versions:**
  - **Node.js `24.14.0`** — [https://nodejs.org/en/download](https://nodejs.org/en/download)
  - **npm `11.9.0`** (bundled with Node.js `24.14.0`) — [https://docs.npmjs.com/downloading-and-installing-node-js-and-npm](https://docs.npmjs.com/downloading-and-installing-node-js-and-npm)
  - *(Optional local version manager)* **Volta** — [https://volta.sh/](https://volta.sh/) automatically selects Node `24.14.0` and npm `11.9.0` via the `volta` field in `extension/package.json`.
- **Open-Source Build Tools (all installed locally from `extension/package-lock.json`, no commercial or web-based tools):**
  - `esbuild` (MIT) — bundles TypeScript sources into readable, unminified IIFE JavaScript (`minify: false`, no obfuscation).
  - `typescript` (Apache-2.0) — static type checking (`npm run typecheck`).
  - `web-ext` (MPL-2.0) — optional local validation (`npm run lint:firefox`).

### Commands to Reproduce the Exact Extension Build

From the extracted source archive root:

```bash
cd extension
npm ci
npm run build:firefox
```

- **Relative build output directory:** `extension/dist/firefox/`
- Every file in `extension/dist/firefox/` matches the submitted `.xpi` (excluding Mozilla's `META-INF/` signature directory) with zero `diff -ru` differences.

### Source Archive Contents & How the Build Works

The source archive contains everything required to reproduce the build cleanly offline after `npm ci` (with `extension/node_modules/` and `extension/dist/` excluded):

- `README.md` (at the source archive root; stored at `extension/README.md` in Git) — these build instructions.
- `extension/` — all TypeScript/HTML/CSS sources (`src/`), manifests (`manifests/`), custom PNG icons (`assets/icons/`), build scripts (`scripts/build.mjs`, `scripts/generate-licenses.mjs`), `package.json`, and `package-lock.json`.
- `data/steam_to_gog.json` and `data/steam_to_gog_potential.json` — static Steam-to-GOG ID/URL lookup tables bundled into `dist/firefox/data/`.
- `LICENSE`, `NOTICE`, and `licenses/` — project (MIT), custom data (CC BY 4.0), and data-source license texts bundled into `dist/firefox/data/licenses.json`.

**Build steps performed by `npm run build:firefox` (`scripts/build.mjs`):**
1. Compiles `src/background.ts`, `src/content.ts`, and `src/popup/popup.ts` with `esbuild` (`bundle: true`, `format: 'iife'`, `platform: 'browser'`, `target: ['firefox121']`, `minify: false`, `sourcemap: false`).
2. Copies static assets (`src/content.css`, `src/popup/popup.html`, `src/popup/themes.css`, `src/popup/popup.css`, and the committed `16×16`, `48×48`, and `128×128` PNG icons from `assets/icons/`).
3. Copies `../data/steam_to_gog.json` and `../data/steam_to_gog_potential.json` into `dist/firefox/data/`.
4. Runs `scripts/generate-licenses.mjs` deterministically offline to produce `dist/firefox/data/licenses.json` from `LICENSE`, `NOTICE`, `licenses/*.txt`, `extension/package.json` (`node_modules/`), and the static `generated_at` JSON field inside `dist/firefox/data/steam_to_gog.json` (never filesystem `mtime` or wall-clock time).
5. Merges `manifests/base.json` and `manifests/firefox.json` into `dist/firefox/manifest.json`.

---

## Local Verification Commands

```bash
cd extension
npm run lint          # ESLint check across src/, tests/, scripts/
npm run typecheck     # TypeScript typecheck (tsc --noEmit)
npm run build         # Build both Chrome and Firefox into dist/
npm run lint:firefox  # Validate dist/firefox with Mozilla web-ext lint
npm test              # Run Vitest unit & manifest contract tests
```
