import { cp, mkdir, readFile, rm, writeFile } from 'node:fs/promises';
import { dirname, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import esbuild from 'esbuild';
import { generateLicensesBundle } from './generate-licenses.mjs';

const currentFile = fileURLToPath(import.meta.url);
const extensionRoot = resolve(dirname(currentFile), '..');
const repoRoot = resolve(extensionRoot, '..');

function parseTargets(argv) {
  const idx = argv.indexOf('--target');
  if (idx === -1) {
    return ['chrome', 'firefox'];
  }
  const target = argv[idx + 1];
  if (target !== 'chrome' && target !== 'firefox') {
    throw new Error(`Invalid --target "${target ?? ''}". Expected "chrome" or "firefox".`);
  }
  return [target];
}

async function buildManifest(target, outDir) {
  const baseRaw = await readFile(resolve(extensionRoot, 'manifests', 'base.json'), 'utf8');
  const targetRaw = await readFile(resolve(extensionRoot, 'manifests', `${target}.json`), 'utf8');
  const base = JSON.parse(baseRaw);
  const override = JSON.parse(targetRaw);
  const merged = { ...base, ...override };
  await writeFile(resolve(outDir, 'manifest.json'), `${JSON.stringify(merged, null, 2)}\n`);
}

async function buildTarget(target) {
  const outDir = resolve(extensionRoot, 'dist', target);
  await rm(outDir, { recursive: true, force: true });
  await mkdir(resolve(outDir, 'popup'), { recursive: true });
  await mkdir(resolve(outDir, 'assets', 'icons'), { recursive: true });
  await mkdir(resolve(outDir, 'data'), { recursive: true });

  await esbuild.build({
    entryPoints: {
      background: resolve(extensionRoot, 'src', 'background.ts'),
      content: resolve(extensionRoot, 'src', 'content.ts'),
      'popup/popup': resolve(extensionRoot, 'src', 'popup', 'popup.ts'),
    },
    outdir: outDir,
    bundle: true,
    format: 'iife',
    platform: 'browser',
    target: target === 'chrome' ? ['chrome102'] : ['firefox121'],
    sourcemap: false,
    minify: false,
    logLevel: 'silent',
  });

  await cp(resolve(extensionRoot, 'src', 'content.css'), resolve(outDir, 'content.css'));
  await cp(
    resolve(extensionRoot, 'src', 'popup', 'popup.html'),
    resolve(outDir, 'popup', 'popup.html'),
  );
  await cp(
    resolve(extensionRoot, 'src', 'popup', 'themes.css'),
    resolve(outDir, 'popup', 'themes.css'),
  );
  await cp(
    resolve(extensionRoot, 'src', 'popup', 'popup.css'),
    resolve(outDir, 'popup', 'popup.css'),
  );
  await cp(resolve(extensionRoot, 'assets', 'icons'), resolve(outDir, 'assets', 'icons'), {
    recursive: true,
  });
  await cp(resolve(extensionRoot, '_locales'), resolve(outDir, '_locales'), {
    recursive: true,
  });
  await cp(
    resolve(repoRoot, 'data', 'steam_to_gog.json'),
    resolve(outDir, 'data', 'steam_to_gog.json'),
  );
  await cp(
    resolve(repoRoot, 'data', 'steam_to_gog_potential.json'),
    resolve(outDir, 'data', 'steam_to_gog_potential.json'),
  );

  const bundledDataPath = resolve(outDir, 'data', 'steam_to_gog.json');
  const licensesBundle = await generateLicensesBundle(repoRoot, extensionRoot, bundledDataPath);
  await writeFile(
    resolve(outDir, 'data', 'licenses.json'),
    `${JSON.stringify(licensesBundle, null, 2)}\n`,
    'utf8',
  );

  await buildManifest(target, outDir);
  console.log(`Built ${target} extension at ${outDir}`);
}

const targets = parseTargets(process.argv.slice(2));
for (const target of targets) {
  await buildTarget(target);
}
