import { appendFile, readFile } from 'node:fs/promises';
import { dirname, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';

function parseArgs(argv) {
  const opts = {};
  for (let i = 0; i < argv.length; i += 1) {
    const arg = argv[i];
    if (arg === '--tag' || arg === '--base-manifest' || arg === '--package-json') {
      const val = argv[i + 1];
      if (!val || val.startsWith('--')) {
        throw new Error(`Missing value for ${arg}`);
      }
      opts[arg.slice(2)] = val;
      i += 1;
    } else {
      throw new Error(`Unknown argument: ${arg}`);
    }
  }
  return opts;
}

async function readVersionField(filePath, label) {
  const raw = await readFile(filePath, 'utf8');
  const parsed = JSON.parse(raw);
  if (!parsed || typeof parsed.version !== 'string' || parsed.version.trim().length === 0) {
    throw new Error(`Missing valid string "version" field in ${label} (${filePath})`);
  }
  return parsed.version.trim();
}

async function writeGithubOutputs(fields) {
  const outputPath = process.env.GITHUB_OUTPUT;
  if (!outputPath) {
    return;
  }
  const lines = Object.entries(fields).map(([key, value]) => {
    const safe = String(value).replace(/[\r\n]/g, '');
    return `${key}=${safe}`;
  });
  await appendFile(outputPath, `${lines.join('\n')}\n`, 'utf8');
}

async function writeStepSummary(markdown) {
  const summaryPath = process.env.GITHUB_STEP_SUMMARY;
  if (!summaryPath) {
    return;
  }
  await appendFile(summaryPath, `${markdown.trimEnd()}\n`, 'utf8');
}

async function main() {
  const currentFile = fileURLToPath(import.meta.url);
  const extensionRoot = resolve(dirname(currentFile), '..');
  const opts = parseArgs(process.argv.slice(2));

  const tag = (opts.tag ?? process.env.GITHUB_REF_NAME ?? '').trim();
  if (!tag) {
    throw new Error('No Git tag provided via --tag or GITHUB_REF_NAME.');
  }

  const baseManifestPath = resolve(
    opts['base-manifest'] ?? resolve(extensionRoot, 'manifests', 'base.json'),
  );
  const packageJsonPath = resolve(
    opts['package-json'] ?? resolve(extensionRoot, 'package.json'),
  );

  const manifestVersion = await readVersionField(baseManifestPath, 'base manifest');
  const packageVersion = await readVersionField(packageJsonPath, 'package.json');
  const packageInSync = packageVersion === manifestVersion;
  const normalizedTag = tag.replace(/^v/, '');
  const shouldRelease = normalizedTag === manifestVersion;

  if (shouldRelease) {
    console.log(
      `Tag "${tag}" matches extension version "${manifestVersion}". Proceeding with release.`,
    );
    if (!packageInSync) {
      console.warn(
        `Warning: extension/package.json version ("${packageVersion}") differs from extension/manifests/base.json ("${manifestVersion}").`,
      );
    }
    await writeStepSummary(
      `### Extension Release Version Gate\n\n- **Tag:** \`${tag}\`\n- **Extension Version:** \`${manifestVersion}\`\n- **Result:** Match — proceeding with build, signing, and release.\n`,
    );
  } else {
    console.log(
      `Skipping release: pushed tag "${tag}" (normalized: "${normalizedTag}") does not match extension version "${manifestVersion}" in extension/manifests/base.json.`,
    );
    await writeStepSummary(
      `### Extension Release Version Gate\n\n- **Tag:** \`${tag}\` (normalized: \`${normalizedTag}\`)\n- **Extension Version:** \`${manifestVersion}\`\n- **Result:** Skipped cleanly — tag does not match extension version.\n`,
    );
  }

  await writeGithubOutputs({
    should_release: shouldRelease,
    version: manifestVersion,
    tag,
    normalized_tag: normalizedTag,
    package_in_sync: packageInSync,
  });
}

try {
  await main();
} catch (error) {
  const message = error instanceof Error ? error.message : String(error);
  console.error(`Error: ${message}`);
  process.exitCode = 1;
}
