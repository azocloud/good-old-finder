import { existsSync } from 'node:fs';
import { mkdir, readdir, readFile, writeFile } from 'node:fs/promises';
import { dirname, join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';

const DISCLAIMERS = [
  'Good Old Finder is an independent, unofficial open-source project and is not affiliated with, endorsed by, or sponsored by Valve Corporation (Steam) or GOG sp. z o.o. (GOG.com). All trademarks are the property of their respective owners.',
];

const THIRD_PARTY_SERVICES = [
  {
    name: 'jsDelivr CDN',
    badge: 'CDN',
    purpose:
      'Optional delivery of static game-index JSON files (when you click Refresh Data or enable automatic catalog updates). The Firefox version also uses jsDelivr to fetch the update manifest (updates.json) when checking for extension updates.',
    data_protection:
      'Automatic catalog updates are disabled by default. When contacted, jsDelivr processes standard HTTP connection metadata (such as IP address, user agent, and requested static file path) to serve cached files. Good Old Finder never sends visited Steam pages, browsing history, or user identifiers.',
    url: 'https://www.jsdelivr.com/',
    privacy_policy_url: 'https://www.jsdelivr.com/terms',
  },
  {
    name: 'GitHub Releases',
    badge: 'Firefox Updates',
    purpose:
      'Delivers the signed Firefox extension package (.xpi) for automatic updates. While jsDelivr serves the update manifest (updates.json) to check for newer versions, Firefox downloads the actual extension update package directly from the latest GitHub Release.',
    data_protection:
      'Only contacted on Firefox when an extension update is available and downloaded (or if you manually download a release). When downloading the .xpi file, GitHub processes standard HTTP connection metadata (such as IP address, user agent, and requested release file path) under the GitHub Privacy Statement. Good Old Finder never sends visited Steam pages, browsing history, or user identifiers.',
    url: 'https://github.com/azocloud/good-old-finder/releases',
    privacy_policy_url:
      'https://docs.github.com/en/site-policy/privacy-policies/github-general-privacy-statement',
  },
];

const PIPELINE_LIBRARIES = {
  httpx: {
    version: '0.29.0',
    scope: 'pipeline-runtime',
    license: 'BSD-3-Clause',
    repository: 'https://github.com/encode/httpx',
  },
  polars: {
    version: '2.2.0',
    scope: 'pipeline-runtime',
    license: 'MIT',
    repository: 'https://github.com/pola-rs/polars',
  },
  rapidfuzz: {
    version: '3.14.7',
    scope: 'pipeline-runtime',
    license: 'MIT',
    repository: 'https://github.com/rapidfuzz/RapidFuzz',
  },
  pillow: {
    displayName: 'Pillow',
    version: '13.0.0',
    scope: 'pipeline-runtime',
    license: 'MIT-CMU',
    repository: 'https://github.com/python-pillow/Pillow',
  },
  imagehash: {
    version: '4.3.2',
    scope: 'pipeline-runtime',
    license: 'BSD-2-Clause',
    repository: 'https://github.com/JohannesBuchner/imagehash',
  },
  beautifulsoup4: {
    version: '4.15.0',
    scope: 'pipeline-runtime',
    license: 'MIT',
    repository: 'https://www.crummy.com/software/BeautifulSoup/bs4/',
  },
  pydantic: {
    version: '2.14.4',
    scope: 'pipeline-runtime',
    license: 'MIT',
    repository: 'https://github.com/pydantic/pydantic',
  },
  rich: {
    version: '15.0.0',
    scope: 'pipeline-runtime',
    license: 'MIT',
    repository: 'https://github.com/Textualize/rich',
  },
  typer: {
    version: '0.29.3',
    scope: 'pipeline-runtime',
    license: 'MIT',
    repository: 'https://github.com/fastapi/typer',
  },
  'google-genai': {
    version: '3.11.0',
    scope: 'pipeline-runtime',
    license: 'Apache-2.0',
    repository: 'https://github.com/googleapis/python-genai',
  },
  transformers: {
    version: '5.17.0',
    scope: 'pipeline-optional',
    license: 'Apache-2.0',
    repository: 'https://github.com/huggingface/transformers',
  },
  torch: {
    version: '2.14.1+rocm7.2',
    scope: 'pipeline-optional',
    license: 'BSD-3-Clause',
    repository: 'https://github.com/pytorch/pytorch',
  },
  torchvision: {
    version: '0.29.1+rocm7.2',
    scope: 'pipeline-optional',
    license: 'BSD-3-Clause',
    repository: 'https://github.com/pytorch/vision',
  },
  'triton-rocm': {
    version: '3.8.0',
    scope: 'pipeline-optional',
    license: 'MIT',
    repository: 'https://github.com/triton-lang/triton',
  },
  'flash-linear-attention': {
    version: '0.6.1',
    scope: 'pipeline-optional',
    license: 'MIT',
    repository: 'https://github.com/fla-org/flash-linear-attention',
  },
  'opencv-python-headless': {
    version: '5.1.0.95',
    scope: 'pipeline-optional',
    license: 'MIT',
    repository: 'https://github.com/opencv/opencv-python',
  },
  safetensors: {
    version: '0.8.0',
    scope: 'pipeline-optional',
    license: 'Apache-2.0',
    repository: 'https://github.com/huggingface/safetensors',
  },
  accelerate: {
    version: '1.16.0',
    scope: 'pipeline-optional',
    license: 'Apache-2.0',
    repository: 'https://github.com/huggingface/accelerate',
  },
  'huggingface-hub': {
    version: '1.33.0',
    scope: 'pipeline-optional',
    license: 'Apache-2.0',
    repository: 'https://github.com/huggingface/huggingface_hub',
  },
};

function normalizeRepoUrl(raw, fallbackHomepage) {
  const candidate = typeof raw === 'string' ? raw : raw?.url;
  const source = (candidate || fallbackHomepage || '').trim();
  if (!source) return null;
  if (/^[a-zA-Z0-9_.-]+\/[a-zA-Z0-9_.-]+$/.test(source)) return `https://github.com/${source}`;
  if (source.startsWith('github:')) {
    return `https://github.com/${source.slice('github:'.length).replace(/\.git$/, '')}`;
  }
  const cleaned = source
    .replace(/^git\+/, '')
    .replace(/^git:\/\//, 'https://')
    .replace(/^ssh:\/\/git@github\.com\//, 'https://github.com/')
    .replace(/\.git$/, '');
  return /^https?:\/\//i.test(cleaned) ? cleaned : null;
}

const compareLibraries = (a, b) =>
  a.scope !== b.scope
    ? a.scope < b.scope ? -1 : 1
    : a.name !== b.name
      ? a.name < b.name ? -1 : 1
      : 0;

async function readFirstLicenseFile(dirPath) {
  if (!existsSync(dirPath)) return null;
  const entries = await readdir(dirPath, { withFileTypes: true });
  const candidates = entries
    .filter((e) => e.isFile() && /^(licen[cs]e|copying)(\..+)?$/i.test(e.name))
    .map((e) => e.name)
    .sort((a, b) => {
      const diff = (/^licen[cs]e/i.test(a) ? 0 : 1) - (/^licen[cs]e/i.test(b) ? 0 : 1);
      return diff !== 0 ? diff : a.length - b.length || (a < b ? -1 : a > b ? 1 : 0);
    });
  return candidates.length > 0 ? (await readFile(join(dirPath, candidates[0]), 'utf8')).trim() : null;
}

async function collectExtensionLibraries(extensionRoot, pkgJson) {
  const scopes = [
    ['extension-runtime', pkgJson.dependencies ?? {}],
    ['extension-build', pkgJson.devDependencies ?? {}],
  ];
  const nodeModulesDir = resolve(extensionRoot, 'node_modules');
  const results = [];
  for (const [scope, deps] of scopes) {
    for (const pkgName of Object.keys(deps)) {
      const pkgDir = resolve(nodeModulesDir, pkgName);
      let version = String(deps[pkgName] ?? 'unknown');
      let license = 'UNKNOWN';
      let repository = null;
      let licenseText = null;
      const pkgMetaPath = join(pkgDir, 'package.json');
      if (existsSync(pkgMetaPath)) {
        const meta = JSON.parse(await readFile(pkgMetaPath, 'utf8'));
        version = String(meta.version ?? version);
        if (typeof meta.license === 'string') license = meta.license;
        else if (meta.license && typeof meta.license.type === 'string') license = meta.license.type;
        repository = normalizeRepoUrl(meta.repository, meta.homepage);
        licenseText = await readFirstLicenseFile(pkgDir);
      }
      results.push({
        name: pkgName,
        version,
        scope,
        license,
        repository,
        license_text: licenseText || `SPDX-License-Identifier: ${license} (${pkgName}@${version})`,
      });
    }
  }
  return results;
}

function collectPipelineLibraries() {
  return Object.entries(PIPELINE_LIBRARIES).map(([key, info]) => {
    const displayName = info.displayName ?? key;
    return {
      name: displayName,
      version: info.version,
      scope: info.scope,
      license: info.license,
      repository: info.repository,
      license_text: `SPDX-License-Identifier: ${info.license} (${displayName}@${info.version})`,
    };
  });
}

async function resolveDeterministicTimestamp(datasetPath) {
  if (datasetPath && existsSync(datasetPath)) {
    try {
      const parsed = JSON.parse(await readFile(datasetPath, 'utf8'));
      if (typeof parsed?.generated_at === 'string') {
        const dt = new Date(parsed.generated_at);
        if (!Number.isNaN(dt.getTime())) {
          return dt.toISOString().replace(/\.\d{3}Z$/, 'Z');
        }
      }
    } catch {
      // Fall through to current UTC timestamp if dataset JSON is unavailable.
    }
  }
  return new Date().toISOString().replace(/\.\d{3}Z$/, 'Z');
}

export async function generateLicensesBundle(
  repoRoot,
  extensionRoot,
  datasetPath = resolve(repoRoot, 'data', 'steam_to_gog.json'),
) {
  const [projectLicense, noticeText, ccBy4Text, ccByNcText, apache2Text, extPkgRaw, generatedAt] =
    await Promise.all([
      readFile(resolve(repoRoot, 'LICENSE'), 'utf8'),
      readFile(resolve(repoRoot, 'NOTICE'), 'utf8'),
      readFile(resolve(repoRoot, 'licenses', 'CC-BY-4.0.txt'), 'utf8'),
      readFile(resolve(repoRoot, 'licenses', 'CC-BY-NC-4.0.txt'), 'utf8'),
      readFile(resolve(repoRoot, 'licenses', 'APACHE-2.0.txt'), 'utf8'),
      readFile(resolve(extensionRoot, 'package.json'), 'utf8'),
      resolveDeterministicTimestamp(datasetPath),
    ]);
  const extLibraries = await collectExtensionLibraries(extensionRoot, JSON.parse(extPkgRaw));
  const pyLibraries = collectPipelineLibraries();
  return {
    version: 1,
    generated_at: generatedAt,
    project: {
      name: 'Good Old Finder',
      license: 'MIT',
      repository: 'https://github.com/azocloud/good-old-finder',
      notice: noticeText.trim(),
      license_text: projectLicense.trim(),
    },
    data_license: {
      name: 'Good Old Finder Catalog Data (data/*.json)',
      scope:
        'All custom JSON files in the data/ directory (including steam_to_gog.json, steam_to_gog_potential.json, gog_catalog_cache.json, unmatched_gog.json, and manual_overrides.json).',
      license: 'CC-BY-4.0',
      url: 'https://github.com/azocloud/good-old-finder/tree/main/data',
      license_url: 'https://creativecommons.org/licenses/by/4.0/',
      attribution:
        'Copyright (c) 2026 azocloud — Good Old Finder (https://github.com/azocloud/good-old-finder). Licensed under Creative Commons Attribution 4.0 International (CC BY 4.0).',
      license_text: ccBy4Text.trim(),
    },
    disclaimers: DISCLAIMERS,
    third_party_services: THIRD_PARTY_SERVICES,
    data_sources: [
      {
        name: 'kolioaris/steam-games',
        role: 'Initial offline title-only candidate index (local-only during pipeline seeding; raw dataset not redistributed)',
        license: 'CC-BY-NC-4.0',
        url: 'https://huggingface.co/datasets/kolioaris/steam-games',
        license_url: 'https://creativecommons.org/licenses/by-nc/4.0/',
        attribution:
          'kolioaris/steam-games dataset (Hugging Face community dataset), used strictly offline and locally for title-only candidate indexing during initial seeding.',
        license_text: ccByNcText.trim(),
      },
      {
        name: 'vllm-sr/d3-mini (Decision 3.0)',
        role: 'Optional multimodal decision model used during offline pipeline verification',
        license: 'Apache-2.0',
        url: 'https://huggingface.co/vllm-sr/d3-mini',
        license_url: 'https://www.apache.org/licenses/LICENSE-2.0',
        attribution:
          'vllm-sr/d3-mini (Decision 3.0) model via Hugging Face / vLLM Semantic Router, licensed under Apache-2.0.',
        license_text: apache2Text.trim(),
      },
    ],
    libraries: [...extLibraries, ...pyLibraries].sort(compareLibraries),
  };
}

const currentFile = fileURLToPath(import.meta.url);
if (process.argv[1] && resolve(process.argv[1]) === currentFile) {
  const extensionRoot = resolve(dirname(currentFile), '..');
  const repoRoot = resolve(extensionRoot, '..');
  const args = process.argv.slice(2);
  const outIdx = args.indexOf('--out');
  const outPath =
    outIdx !== -1 && args[outIdx + 1]
      ? resolve(args[outIdx + 1])
      : resolve(extensionRoot, 'dist', 'licenses.json');
  const bundle = await generateLicensesBundle(repoRoot, extensionRoot);
  await mkdir(dirname(outPath), { recursive: true });
  await writeFile(outPath, `${JSON.stringify(bundle, null, 2)}\n`, 'utf8');
  console.log(`Generated licenses bundle (${bundle.libraries.length} libraries) at ${outPath}`);
}
