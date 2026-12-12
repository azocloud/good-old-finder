# Good Old Finder — Browser Extension

Cross-browser **Manifest V3** extension (Chrome & Firefox) built from TypeScript sources under `src/`. When you visit a matching `store.steampowered.com/app/<id>` page, it injects an **"Available on GOG"** button next to Steam's purchase block.

---

## Reproducible Firefox Build Instructions (AMO Review)

**Prerequisites:**
- **Node.js `>= 22`** and `npm`

**Build from the extracted source archive root:**

```bash
cd extension
npm ci
npm run build:firefox
```

**Output:** `extension/dist/firefox/`

### How the Build Works
1. `scripts/generate-icons.mjs` generates the `16×16`, `48×48`, and `128×128` PNG icons in `assets/icons/`.
2. `scripts/build.mjs` compiles `src/background.ts`, `src/content.ts`, and `src/popup/popup.ts` using `esbuild` (`bundle: true`, `format: 'iife'`, `minify: false` — unminified readable output).
3. `scripts/build.mjs` copies `../data/steam_to_gog.json` and `../data/steam_to_gog_potential.json` into `dist/firefox/data/` and merges `manifests/base.json` + `manifests/firefox.json` into `dist/firefox/manifest.json`.
4. `scripts/generate-licenses.mjs` generates `dist/firefox/data/licenses.json` completely offline using root `LICENSE`, `NOTICE`, `licenses/*.txt`, `extension/package.json` (`node_modules/`), and `../pipeline/pyproject.toml` + `../pipeline/uv.lock`. Those static metadata files are included alongside `extension/` in the AMO source archive solely so the build reproduces `dist/firefox/` offline with zero network calls.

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
