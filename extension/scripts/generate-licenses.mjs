import { existsSync } from 'node:fs';
import { mkdir, readdir, readFile, writeFile } from 'node:fs/promises';
import { dirname, join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';

const DISCLAIMERS = [
  'Good Old Finder is an independent, unofficial open-source project and is not affiliated with, endorsed by, or sponsored by Valve Corporation (Steam) or GOG sp. z o.o. (GOG.com). All trademarks are the property of their respective owners.',
];

const THIRD_PARTY_SERVICES = [
  {
    name: 'jsDelivr CDN (Prospect One)',
    purpose:
      'Optional delivery of static game-index JSON files (when you click Refresh Data or opt into automatic catalog updates) and Firefox self-hosted extension update checks.',
    data_protection:
      'Automatic catalog updates are disabled by default. When contacted, jsDelivr processes standard HTTP connection metadata (such as IP address, user agent, and requested static file path) to serve cached files. Good Old Finder never sends visited Steam pages, browsing history, or user identifiers.',
    url: 'https://www.jsdelivr.com/',
    privacy_policy_url: 'https://www.jsdelivr.com/terms',
  },
];

const PIPELINE_FALLBACKS = {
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

const normalizePyName = (name) => name.trim().toLowerCase().replace(/[-_.]+/g, '-');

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

function parsePyprojectDeps(tomlText) {
  const extractArray = (sectionRegex, key) => {
    const sectionMatch = tomlText.match(sectionRegex);
    if (!sectionMatch) return [];
    const arrMatch = sectionMatch[0].match(new RegExp(`^${key}\\s*=\\s*\\[([\\s\\S]*?)\\]`, 'm'));
    if (!arrMatch) return [];
    return [...arrMatch[1].matchAll(/"([^"]+)"/g)].map((m) => {
      const spec = m[1].trim();
      const nameMatch = spec.match(/^([A-Za-z0-9_.-]+)/);
      return nameMatch ? nameMatch[1] : spec;
    });
  };
  const optionalSeen = new Set();
  const optionalDeps = [];
  for (const extraKey of ['decision-model', 'decision-model-rocm']) {
    for (const name of extractArray(
      /\[project\.optional-dependencies\][\s\S]*?(?=\n\[|$)/,
      extraKey,
    )) {
      const norm = normalizePyName(name);
      if (optionalSeen.has(norm)) continue;
      optionalSeen.add(norm);
      optionalDeps.push({ name, scope: 'pipeline-optional' });
    }
  }
  return [
    ...extractArray(/\[project\][\s\S]*?(?=\n\[|$)/, 'dependencies').map((name) => ({
      name,
      scope: 'pipeline-runtime',
    })),
    ...optionalDeps,
  ];
}

function parseUvLockVersions(lockText) {
  const versions = new Map();
  for (const block of lockText.split(/^\[\[package\]\]\s*$/m)) {
    const nameMatch = block.match(/^name\s*=\s*"([^"]+)"/m);
    const verMatch = block.match(/^version\s*=\s*"([^"]+)"/m);
    if (nameMatch && verMatch) versions.set(normalizePyName(nameMatch[1]), verMatch[1]);
  }
  return versions;
}

function parseDistMetadata(metadataText) {
  const headerBlock = metadataText.split(/\r?\n\r?\n/, 1)[0] ?? '';
  const headers = new Map();
  const projectUrls = [];
  const classifiers = [];
  let lastKey = null;
  for (const line of headerBlock.split(/\r?\n/)) {
    if (/^[ \t]+/.test(line) && lastKey) {
      headers.set(lastKey, `${headers.get(lastKey) ?? ''}\n${line.trim()}`.trim());
      continue;
    }
    const idx = line.indexOf(':');
    if (idx === -1) continue;
    const key = line.slice(0, idx).trim();
    const val = line.slice(idx + 1).trim();
    lastKey = key;
    if (key === 'Project-URL') projectUrls.push(val);
    else if (key === 'Classifier') classifiers.push(val);
    else if (!headers.has(key)) headers.set(key, val);
  }
  let license = headers.get('License-Expression') ?? '';
  const rawLicense = headers.get('License') ?? '';
  if (!license && rawLicense && !/^copyright\b/i.test(rawLicense) && rawLicense.length <= 80) {
    license = rawLicense;
  }
  if (!license) {
    const cls = classifiers.find((c) => c.startsWith('License :: OSI Approved :: '));
    if (cls) license = cls.split('::').pop().trim().replace(/\s+License$/i, '');
  }
  let repo = null;
  for (const label of ['Repository', 'Source', 'Source Code', 'Code', 'GitHub', 'Homepage']) {
    const hit = projectUrls.find((u) => u.toLowerCase().startsWith(`${label.toLowerCase()},`));
    if (hit) {
      repo = normalizeRepoUrl(hit.slice(hit.indexOf(',') + 1));
      if (repo) break;
    }
  }
  if (!repo) repo = normalizeRepoUrl(headers.get('Home-page') ?? headers.get('Home-Page'));
  return { version: headers.get('Version') ?? null, license: license || null, repository: repo };
}

async function findDistInfoMap(pipelineRoot) {
  const map = new Map();
  const libDir = resolve(pipelineRoot, '.venv', 'lib');
  if (!existsSync(libDir)) return map;
  for (const pyDir of (await readdir(libDir, { withFileTypes: true })).filter(
    (d) => d.isDirectory() && d.name.startsWith('python'),
  )) {
    const sitePackages = join(libDir, pyDir.name, 'site-packages');
    if (!existsSync(sitePackages)) continue;
    for (const entry of await readdir(sitePackages, { withFileTypes: true })) {
      if (!entry.isDirectory() || !entry.name.endsWith('.dist-info')) continue;
      const stem = entry.name.slice(0, -'.dist-info'.length);
      const dashIdx = stem.lastIndexOf('-');
      if (dashIdx > 0) map.set(normalizePyName(stem.slice(0, dashIdx)), join(sitePackages, entry.name));
    }
  }
  return map;
}

async function collectPipelineLibraries(pipelineRoot) {
  const pyprojectPath = resolve(pipelineRoot, 'pyproject.toml');
  if (!existsSync(pyprojectPath)) {
    return Object.entries(PIPELINE_FALLBACKS).map(([key, info]) => {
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
  const pyprojectText = await readFile(pyprojectPath, 'utf8');
  const lockPath = resolve(pipelineRoot, 'uv.lock');
  const lockVersions = existsSync(lockPath)
    ? parseUvLockVersions(await readFile(lockPath, 'utf8'))
    : new Map();
  const distInfoMap = await findDistInfoMap(pipelineRoot);
  const results = [];
  for (const { name, scope } of parsePyprojectDeps(pyprojectText)) {
    const norm = normalizePyName(name);
    const fallback = PIPELINE_FALLBACKS[norm] ?? { license: 'UNKNOWN', repository: null };
    const distDir = distInfoMap.get(norm);
    let version = lockVersions.get(norm) ?? 'unknown';
    let license = fallback.license;
    let repository = fallback.repository;
    let licenseText = null;
    if (distDir) {
      const metaPath = join(distDir, 'METADATA');
      if (existsSync(metaPath)) {
        const parsed = parseDistMetadata(await readFile(metaPath, 'utf8'));
        version = parsed.version ?? version;
        license = parsed.license ?? license;
        repository = parsed.repository ?? repository;
      }
      licenseText =
        (await readFirstLicenseFile(join(distDir, 'licenses'))) ??
        (await readFirstLicenseFile(distDir));
    }
    results.push({
      name,
      version,
      scope,
      license,
      repository,
      license_text:
        licenseText ||
        `SPDX-License-Identifier: ${license}. Pinned version ${version} from pipeline/uv.lock (install pipeline/.venv for full bundled distribution license text).`,
    });
  }
  return results;
}

export async function generateLicensesBundle(repoRoot, extensionRoot) {
  const [projectLicense, noticeText, ccByNcText, apache2Text, extPkgRaw] = await Promise.all([
    readFile(resolve(repoRoot, 'LICENSE'), 'utf8'),
    readFile(resolve(repoRoot, 'NOTICE'), 'utf8'),
    readFile(resolve(repoRoot, 'licenses', 'CC-BY-NC-4.0.txt'), 'utf8'),
    readFile(resolve(repoRoot, 'licenses', 'APACHE-2.0.txt'), 'utf8'),
    readFile(resolve(extensionRoot, 'package.json'), 'utf8'),
  ]);
  const extLibraries = await collectExtensionLibraries(extensionRoot, JSON.parse(extPkgRaw));
  const pyLibraries = await collectPipelineLibraries(resolve(repoRoot, 'pipeline'));
  return {
    version: 1,
    generated_at: new Date().toISOString().replace(/\.\d{3}Z$/, 'Z'),
    project: {
      name: 'Good Old Finder',
      license: 'MIT',
      repository: 'https://github.com/azocloud/good-old-finder',
      notice: noticeText.trim(),
      license_text: projectLicense.trim(),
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
