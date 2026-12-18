import { execFileSync, spawnSync } from 'node:child_process';
import { createHash } from 'node:crypto';
import { mkdtempSync, readFileSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { dirname, join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import { afterEach, describe, expect, it } from 'vitest';

const currentFile = fileURLToPath(import.meta.url);
const extensionRoot = resolve(dirname(currentFile), '..');
const checkVersionScript = resolve(extensionRoot, 'scripts', 'check-release-version.mjs');
const updateUpdatesScript = resolve(extensionRoot, 'scripts', 'update-firefox-updates.mjs');

const tempDirs: string[] = [];

function makeTempDir(): string {
  const dir = mkdtempSync(join(tmpdir(), 'gof-release-test-'));
  tempDirs.push(dir);
  return dir;
}

function parseGithubOutputs(content: string): Record<string, string> {
  const result: Record<string, string> = {};
  for (const line of content.split(/\r?\n/)) {
    const trimmed = line.trim();
    if (!trimmed) continue;
    const eqIdx = trimmed.indexOf('=');
    if (eqIdx === -1) continue;
    result[trimmed.slice(0, eqIdx)] = trimmed.slice(eqIdx + 1);
  }
  return result;
}

afterEach(() => {
  while (tempDirs.length > 0) {
    const dir = tempDirs.pop();
    if (dir) {
      rmSync(dir, { recursive: true, force: true });
    }
  }
});

describe('check-release-version.mjs', () => {
  it('allows release when pushed tag has a leading v matching base.json version', () => {
    const dir = makeTempDir();
    const outputFile = join(dir, 'github_output.txt');
    const summaryFile = join(dir, 'github_summary.md');

    const stdout = execFileSync(process.execPath, [checkVersionScript, '--tag', 'v0.2.0'], {
      env: {
        ...process.env,
        GITHUB_OUTPUT: outputFile,
        GITHUB_STEP_SUMMARY: summaryFile,
      },
      encoding: 'utf8',
    });

    expect(stdout).toContain('matches extension version "0.2.0"');
    const outputs = parseGithubOutputs(readFileSync(outputFile, 'utf8'));
    expect(outputs).toEqual({
      should_release: 'true',
      version: '0.2.0',
      tag: 'v0.2.0',
      normalized_tag: '0.2.0',
      package_in_sync: 'true',
    });
    expect(readFileSync(summaryFile, 'utf8')).toContain('proceeding with build, signing, and release');
  });

  it('allows release when pushed tag has no leading v', () => {
    const dir = makeTempDir();
    const outputFile = join(dir, 'github_output.txt');

    execFileSync(process.execPath, [checkVersionScript], {
      env: {
        ...process.env,
        GITHUB_REF_NAME: '0.2.0',
        GITHUB_OUTPUT: outputFile,
      },
      encoding: 'utf8',
    });

    const outputs = parseGithubOutputs(readFileSync(outputFile, 'utf8'));
    expect(outputs.should_release).toBe('true');
    expect(outputs.normalized_tag).toBe('0.2.0');
  });

  it('skips cleanly (exit 0, should_release=false) when tag version does not match', () => {
    const dir = makeTempDir();
    const outputFile = join(dir, 'github_output.txt');
    const summaryFile = join(dir, 'github_summary.md');

    const stdout = execFileSync(process.execPath, [checkVersionScript, '--tag', 'v0.3.0'], {
      env: {
        ...process.env,
        GITHUB_OUTPUT: outputFile,
        GITHUB_STEP_SUMMARY: summaryFile,
      },
      encoding: 'utf8',
    });

    expect(stdout).toContain('Skipping release: pushed tag "v0.3.0"');
    const outputs = parseGithubOutputs(readFileSync(outputFile, 'utf8'));
    expect(outputs.should_release).toBe('false');
    expect(outputs.version).toBe('0.2.0');
    expect(outputs.normalized_tag).toBe('0.3.0');
    expect(readFileSync(summaryFile, 'utf8')).toContain('Skipped cleanly');
  });

  it('strips at most one leading v and skips non-version tags cleanly', () => {
    const dir = makeTempDir();
    const outputFile = join(dir, 'github_output.txt');

    for (const tag of ['vv0.2.0', 'data-2026-12-12']) {
      writeFileSync(outputFile, '', 'utf8');
      execFileSync(process.execPath, [checkVersionScript, '--tag', tag], {
        env: {
          ...process.env,
          GITHUB_OUTPUT: outputFile,
        },
        encoding: 'utf8',
      });
      const outputs = parseGithubOutputs(readFileSync(outputFile, 'utf8'));
      expect(outputs.should_release).toBe('false');
    }
  });

  it('reports package_in_sync=false when package.json drifts from base.json', () => {
    const dir = makeTempDir();
    const baseManifest = join(dir, 'base.json');
    const packageJson = join(dir, 'package.json');
    const outputFile = join(dir, 'github_output.txt');

    writeFileSync(baseManifest, JSON.stringify({ version: '0.2.0' }), 'utf8');
    writeFileSync(packageJson, JSON.stringify({ version: '0.1.0' }), 'utf8');

    execFileSync(
      process.execPath,
      [
        checkVersionScript,
        '--tag',
        'v0.2.0',
        '--base-manifest',
        baseManifest,
        '--package-json',
        packageJson,
      ],
      {
        env: {
          ...process.env,
          GITHUB_OUTPUT: outputFile,
        },
        encoding: 'utf8',
      },
    );

    const outputs = parseGithubOutputs(readFileSync(outputFile, 'utf8'));
    expect(outputs.should_release).toBe('true');
    expect(outputs.package_in_sync).toBe('false');
  });
});

describe('update-firefox-updates.mjs', () => {
  const addonId = 'good-old-finder@azocloud.github.io';

  it('creates a valid updates.json from scratch using --xpi-path sha256 calculation', () => {
    const dir = makeTempDir();
    const xpiPath = join(dir, 'good-old-finder-firefox.xpi');
    const outPath = join(dir, 'site', 'updates.json');
    const xpiBytes = Buffer.from('signed-xpi-mock-payload-v0.1.0');
    writeFileSync(xpiPath, xpiBytes);
    const expectedSha = createHash('sha256').update(xpiBytes).digest('hex');

    execFileSync(
      process.execPath,
      [
        updateUpdatesScript,
        '--addon-id',
        addonId,
        '--version',
        '0.1.0',
        '--update-link',
        'https://github.com/azocloud/good-old-finder/releases/download/v0.1.0/good-old-finder-firefox.xpi',
        '--strict-min-version',
        '140.0',
        '--xpi-path',
        xpiPath,
        '--out',
        outPath,
      ],
      { encoding: 'utf8' },
    );

    const parsed = JSON.parse(readFileSync(outPath, 'utf8')) as {
      addons: Record<
        string,
        {
          updates: Array<{
            version: string;
            update_link: string;
            update_hash: string;
            applications: { gecko: { strict_min_version: string } };
          }>;
        }
      >;
    };

    expect(parsed.addons[addonId]?.updates).toEqual([
      {
        version: '0.1.0',
        update_link:
          'https://github.com/azocloud/good-old-finder/releases/download/v0.1.0/good-old-finder-firefox.xpi',
        update_hash: `sha256:${expectedSha}`,
        applications: {
          gecko: {
            strict_min_version: '140.0',
          },
        },
      },
    ]);
  });

  it('merges new versions while preserving prior entries and upserting duplicates', () => {
    const dir = makeTempDir();
    const existingPath = join(dir, 'existing-updates.json');
    const outPath = join(dir, 'updates.json');
    const shaV1 = 'a'.repeat(64);
    const shaV2 = 'B'.repeat(64);

    writeFileSync(
      existingPath,
      JSON.stringify({
        addons: {
          [addonId]: {
            updates: [
              {
                version: '0.1.0',
                update_link: 'https://github.com/azocloud/good-old-finder/releases/download/v0.1.0/good-old-finder-firefox.xpi',
                update_hash: `sha256:${shaV1}`,
                applications: { gecko: { strict_min_version: '140.0' } },
              },
              {
                version: '0.2.0',
                update_link: 'https://github.com/azocloud/good-old-finder/releases/download/v0.2.0/old.xpi',
                update_hash: `sha256:${'0'.repeat(64)}`,
                applications: { gecko: { strict_min_version: '140.0' } },
              },
            ],
          },
        },
      }),
      'utf8',
    );

    execFileSync(
      process.execPath,
      [
        updateUpdatesScript,
        '--addon-id',
        addonId,
        '--version',
        '0.2.0',
        '--update-link',
        'https://github.com/azocloud/good-old-finder/releases/download/v0.2.0/good-old-finder-firefox.xpi',
        '--strict-min-version',
        '140.0',
        '--sha256',
        shaV2,
        '--existing',
        existingPath,
        '--out',
        outPath,
      ],
      { encoding: 'utf8' },
    );

    const parsed = JSON.parse(readFileSync(outPath, 'utf8')) as {
      addons: Record<string, { updates: Array<{ version: string; update_hash: string; update_link: string }> }>;
    };
    const updates = parsed.addons[addonId]?.updates ?? [];
    expect(updates).toHaveLength(2);
    expect(updates[0]?.version).toBe('0.1.0');
    expect(updates[1]?.version).toBe('0.2.0');
    expect(updates[1]?.update_hash).toBe(`sha256:${'b'.repeat(64)}`);
    expect(updates[1]?.update_link).toBe(
      'https://github.com/azocloud/good-old-finder/releases/download/v0.2.0/good-old-finder-firefox.xpi',
    );
  });

  it('rejects non-HTTPS update links and malformed SHA-256 digests', () => {
    const dir = makeTempDir();
    const outPath = join(dir, 'updates.json');

    const badUrl = spawnSync(
      process.execPath,
      [
        updateUpdatesScript,
        '--addon-id',
        addonId,
        '--version',
        '0.1.0',
        '--update-link',
        'http://example.com/addon.xpi',
        '--strict-min-version',
        '140.0',
        '--sha256',
        'a'.repeat(64),
        '--out',
        outPath,
      ],
      { encoding: 'utf8' },
    );
    expect(badUrl.status).not.toBe(0);
    expect(badUrl.stderr).toContain('https:');

    const badHash = spawnSync(
      process.execPath,
      [
        updateUpdatesScript,
        '--addon-id',
        addonId,
        '--version',
        '0.1.0',
        '--update-link',
        'https://example.com/addon.xpi',
        '--strict-min-version',
        '140.0',
        '--sha256',
        'not-a-sha256',
        '--out',
        outPath,
      ],
      { encoding: 'utf8' },
    );
    expect(badHash.status).not.toBe(0);
    expect(badHash.stderr).toContain('64-character');
  });
});
