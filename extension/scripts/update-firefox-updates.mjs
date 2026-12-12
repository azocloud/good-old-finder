import { createHash } from 'node:crypto';
import { existsSync } from 'node:fs';
import { mkdir, readFile, writeFile } from 'node:fs/promises';
import { dirname, resolve } from 'node:path';
import { URL } from 'node:url';

const OPTION_KEYS = new Set([
  '--addon-id',
  '--version',
  '--update-link',
  '--strict-min-version',
  '--xpi-path',
  '--sha256',
  '--existing',
  '--out',
]);

function parseArgs(argv) {
  const opts = {};
  for (let i = 0; i < argv.length; i += 1) {
    const arg = argv[i];
    if (!OPTION_KEYS.has(arg)) {
      throw new Error(`Unknown argument: ${arg}`);
    }
    const val = argv[i + 1];
    if (!val || val.startsWith('--')) {
      throw new Error(`Missing value for ${arg}`);
    }
    opts[arg.slice(2)] = val;
    i += 1;
  }
  return opts;
}

function requireOption(opts, key) {
  const value = opts[key]?.trim();
  if (!value) {
    throw new Error(`Missing required option --${key}`);
  }
  return value;
}

function validateHttpsUrl(rawUrl) {
  let parsed;
  try {
    parsed = new URL(rawUrl);
  } catch {
    throw new Error(`Invalid --update-link URL: ${rawUrl}`);
  }
  if (parsed.protocol !== 'https:') {
    throw new Error(`--update-link must use https: protocol (received "${parsed.protocol}")`);
  }
  return parsed.toString();
}

async function resolveSha256(opts) {
  if (opts['xpi-path'] && opts.sha256) {
    throw new Error('Specify either --xpi-path or --sha256, not both.');
  }
  if (opts['xpi-path']) {
    const xpiBytes = await readFile(resolve(opts['xpi-path']));
    return createHash('sha256').update(xpiBytes).digest('hex');
  }
  if (opts.sha256) {
    const hex = opts.sha256.trim().toLowerCase();
    if (!/^[0-9a-f]{64}$/.test(hex)) {
      throw new Error('--sha256 must be a 64-character hexadecimal SHA-256 digest.');
    }
    return hex;
  }
  throw new Error('Must specify either --xpi-path or --sha256.');
}

async function loadExistingManifest(existingPath) {
  if (!existingPath || !existsSync(existingPath)) {
    return { addons: {} };
  }
  const raw = await readFile(existingPath, 'utf8');
  if (!raw.trim()) {
    return { addons: {} };
  }
  const parsed = JSON.parse(raw);
  if (!parsed || typeof parsed !== 'object' || !parsed.addons || typeof parsed.addons !== 'object') {
    throw new Error(`Existing updates manifest at ${existingPath} must contain an "addons" object.`);
  }
  return parsed;
}

async function main() {
  const opts = parseArgs(process.argv.slice(2));
  const addonId = requireOption(opts, 'addon-id');
  const version = requireOption(opts, 'version');
  const updateLink = validateHttpsUrl(requireOption(opts, 'update-link'));
  const strictMinVersion = requireOption(opts, 'strict-min-version');
  const outPath = resolve(requireOption(opts, 'out'));
  const sha256Hex = await resolveSha256(opts);

  const manifest = await loadExistingManifest(opts.existing ? resolve(opts.existing) : null);
  const existingAddon = manifest.addons[addonId];
  const priorUpdates = Array.isArray(existingAddon?.updates) ? existingAddon.updates : [];
  const filteredUpdates = priorUpdates.filter(
    (entry) => entry && typeof entry === 'object' && entry.version !== version,
  );

  const nextEntry = {
    version,
    update_link: updateLink,
    update_hash: `sha256:${sha256Hex}`,
    applications: {
      gecko: {
        strict_min_version: strictMinVersion,
      },
    },
  };

  const nextManifest = {
    addons: {
      ...manifest.addons,
      [addonId]: {
        updates: [...filteredUpdates, nextEntry],
      },
    },
  };

  await mkdir(dirname(outPath), { recursive: true });
  await writeFile(outPath, `${JSON.stringify(nextManifest, null, 2)}\n`, 'utf8');
  console.log(`Updated Firefox updates manifest for ${addonId} v${version} at ${outPath}`);
}

try {
  await main();
} catch (error) {
  const message = error instanceof Error ? error.message : String(error);
  console.error(`Error: ${message}`);
  process.exitCode = 1;
}
