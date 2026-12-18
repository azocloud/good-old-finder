import { existsSync, readFileSync } from 'node:fs';
import { dirname, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import { describe, expect, it } from 'vitest';
import { validateSteamToGogData } from '../src/data-store.ts';

const currentFile = fileURLToPath(import.meta.url);
const extensionRoot = resolve(dirname(currentFile), '..');

const FORBIDDEN_FIELDS = new Set([
  'description',
  'short_description',
  'detailed_description',
  'about_the_game',
  'lead',
  'full',
  'whats_cool_about_it',
  'price',
  'price_overview',
  'screenshots',
  'header_image',
  'capsule_image',
  'coverHorizontal',
  'coverVertical',
  'logo',
  'galaxyBackgroundImage',
  'images',
  'reviews',
  'reviewsRating',
  'reviewsCount',
  'metacritic_score',
  'estimated_owners',
  'developers',
  'publishers',
  'tags',
  'genres',
  'categories',
]);

function readPngDimensions(filePath: string): { width: number; height: number } {
  const buf = readFileSync(filePath);
  const signature = [137, 80, 78, 71, 13, 10, 26, 10];
  for (let i = 0; i < signature.length; i += 1) {
    expect(buf[i]).toBe(signature[i]);
  }
  expect(buf.toString('ascii', 12, 16)).toBe('IHDR');
  return {
    width: buf.readUInt32BE(16),
    height: buf.readUInt32BE(20),
  };
}

interface LicensesBundleContract {
  version: number;
  generated_at: string;
  project: {
    name: string;
    license: string;
    repository: string;
    notice: string;
    license_text: string;
  };
  data_license: {
    name: string;
    scope: string;
    license: string;
    url: string;
    license_url: string;
    attribution: string;
    license_text: string;
  };
  disclaimers: string[];
  third_party_services: Array<{
    name: string;
    badge?: string;
    purpose: string;
    data_protection: string;
    url: string;
    privacy_policy_url: string;
  }>;
  data_sources: Array<{
    name: string;
    role: string;
    license: string;
    url: string;
    license_url: string;
    attribution: string;
    license_text: string;
  }>;
  libraries: Array<{
    name: string;
    version: string;
    scope: string;
    license: string;
    repository: string | null;
    license_text: string;
  }>;
}

function assertNoForbiddenFields(value: unknown): void {
  if (typeof value !== 'object' || value === null) {
    return;
  }
  if (Array.isArray(value)) {
    for (const item of value) {
      assertNoForbiddenFields(item);
    }
    return;
  }
  for (const [key, nested] of Object.entries(value)) {
    expect(FORBIDDEN_FIELDS.has(key)).toBe(false);
    assertNoForbiddenFields(nested);
  }
}

describe('built extension manifests and assets', () => {
  for (const target of ['chrome', 'firefox'] as const) {
    const distDir = resolve(extensionRoot, 'dist', target);

    it(`validates dist/${target} manifest, icons, popup, and bundled data`, () => {
      const manifestPath = resolve(distDir, 'manifest.json');
      expect(existsSync(manifestPath)).toBe(true);

      const manifest = JSON.parse(readFileSync(manifestPath, 'utf8')) as Record<string, unknown>;
      const baseManifest = JSON.parse(
        readFileSync(resolve(extensionRoot, 'manifests', 'base.json'), 'utf8'),
      ) as { version?: unknown };
      const packageJson = JSON.parse(
        readFileSync(resolve(extensionRoot, 'package.json'), 'utf8'),
      ) as { version?: unknown };
      expect(typeof baseManifest.version).toBe('string');
      expect(manifest.version).toBe(baseManifest.version);
      expect(packageJson.version).toBe(baseManifest.version);

      expect(manifest.manifest_version).toBe(3);
      expect(manifest.default_locale).toBe('en');
      expect(manifest.name).toBe('__MSG_extName__');
      expect(manifest.description).toBe('__MSG_extDescription__');
      expect((manifest.action as { default_title?: unknown } | undefined)?.default_title).toBe(
        '__MSG_extName__',
      );
      expect(manifest.permissions).toEqual(['storage']);
      expect(manifest.host_permissions).toBeUndefined();
      expect(manifest.optional_host_permissions).toEqual(['https://cdn.jsdelivr.net/*']);

      if (target === 'chrome') {
        expect(manifest.background).toEqual({ service_worker: 'background.js' });
      } else {
        expect(manifest.background).toEqual({ scripts: ['background.js'] });
        expect(manifest.browser_specific_settings).toEqual({
          gecko: {
            id: 'good-old-finder@azocloud.github.io',
            strict_min_version: '140.0',
            update_url:
              'https://cdn.jsdelivr.net/gh/azocloud/good-old-finder@main/extension/updates.json',
            data_collection_permissions: {
              required: ['none'],
            },
          },
          gecko_android: {
            strict_min_version: '142.0',
          },
        });
      }

      expect(existsSync(resolve(distDir, 'background.js'))).toBe(true);
      expect(existsSync(resolve(distDir, 'content.js'))).toBe(true);
      expect(existsSync(resolve(distDir, 'content.css'))).toBe(true);
      expect(existsSync(resolve(distDir, 'popup', 'popup.js'))).toBe(true);
      expect(existsSync(resolve(distDir, 'popup', 'themes.css'))).toBe(true);
      expect(existsSync(resolve(distDir, 'popup', 'popup.css'))).toBe(true);

      const popupHtmlPath = resolve(distDir, 'popup', 'popup.html');
      expect(existsSync(popupHtmlPath)).toBe(true);
      const popupHtml = readFileSync(popupHtmlPath, 'utf8');
      expect(popupHtml).not.toMatch(/<script(?![^>]*\bsrc=)[^>]*>/i);
      expect(popupHtml).not.toMatch(/\son[a-z]+\s*=/i);

      for (const size of [16, 48, 128] as const) {
        const iconPath = resolve(distDir, 'assets', 'icons', `icon-${size}.png`);
        expect(existsSync(iconPath)).toBe(true);
        expect(readPngDimensions(iconPath)).toEqual({ width: size, height: size });
      }

      const locales = ['en', 'de', 'es', 'fr'] as const;
      const manifestMsgKeys = Array.from(
        JSON.stringify(manifest).matchAll(/__MSG_([a-zA-Z0-9_@]+)__/g),
        (match) => match[1] as string,
      );
      expect(manifestMsgKeys.length).toBeGreaterThan(0);

      let enKeys: string[] | null = null;
      for (const locale of locales) {
        const messagesPath = resolve(distDir, '_locales', locale, 'messages.json');
        expect(existsSync(messagesPath)).toBe(true);
        const catalog = JSON.parse(readFileSync(messagesPath, 'utf8')) as Record<
          string,
          { message?: unknown; placeholders?: Record<string, { content?: unknown }> }
        >;
        const keys = Object.keys(catalog).sort();
        expect(keys.length).toBeGreaterThan(0);
        for (const key of keys) {
          expect(key).toMatch(/^[a-zA-Z0-9_@]+$/);
          const entry = catalog[key];
          expect(typeof entry?.message).toBe('string');
          expect((entry?.message as string).trim().length).toBeGreaterThan(0);
        }
        for (const msgKey of manifestMsgKeys) {
          expect(catalog[msgKey]).toBeDefined();
        }
        if (enKeys === null) {
          enKeys = keys;
        } else {
          expect(keys).toEqual(enKeys);
        }
      }

      const dataPath = resolve(distDir, 'data', 'steam_to_gog.json');
      expect(existsSync(dataPath)).toBe(true);
      const dataJson: unknown = JSON.parse(readFileSync(dataPath, 'utf8'));
      expect(validateSteamToGogData(dataJson)).not.toBeNull();
      assertNoForbiddenFields(dataJson);

      const potentialDataPath = resolve(distDir, 'data', 'steam_to_gog_potential.json');
      expect(existsSync(potentialDataPath)).toBe(true);
      const potentialJson: unknown = JSON.parse(readFileSync(potentialDataPath, 'utf8'));
      expect(validateSteamToGogData(potentialJson)).not.toBeNull();
      assertNoForbiddenFields(potentialJson);

      const licensesPath = resolve(distDir, 'data', 'licenses.json');
      expect(existsSync(licensesPath)).toBe(true);
      const licenses = JSON.parse(readFileSync(licensesPath, 'utf8')) as LicensesBundleContract;
      expect(licenses.version).toBe(1);
      expect(licenses.generated_at).toMatch(/^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$/);
      expect(licenses.project.name).toBe('Good Old Finder');
      expect(licenses.project.license).toBe('MIT');
      expect(licenses.project.license_text).toContain('MIT License');
      expect(licenses.project.license_text).toContain('Copyright (c) 2026 azocloud');
      expect(licenses.project.notice).toContain('kolioaris/steam-games');
      expect(licenses.project.notice).toContain('vllm-sr/d3-mini');
      expect(licenses.project.notice).toContain('CC-BY-4.0');

      expect(licenses.data_license.name).toContain('data/*.json');
      expect(licenses.data_license.license).toBe('CC-BY-4.0');
      expect(licenses.data_license.url).toBe('https://github.com/azocloud/good-old-finder/tree/main/data');
      expect(licenses.data_license.license_url).toBe('https://creativecommons.org/licenses/by/4.0/');
      expect(licenses.data_license.attribution).toContain('azocloud');
      expect(licenses.data_license.license_text).toContain('Attribution 4.0 International');
      expect(licenses.data_license.license_text).toContain('Creative Commons Corporation');
      expect(licenses.data_license.license_text).not.toContain('Attribution-NonCommercial');

      expect(licenses.disclaimers.length).toBeGreaterThanOrEqual(1);
      expect(licenses.disclaimers.join(' ')).toContain('Valve Corporation');
      expect(licenses.disclaimers.join(' ')).toContain('GOG');

      expect(licenses.third_party_services.map((s) => s.name)).toEqual([
        'jsDelivr CDN',
        'GitHub Releases',
      ]);
      const [jsdelivr, githubReleases] = licenses.third_party_services;
      expect(jsdelivr?.badge).toBe('CDN');
      expect(jsdelivr?.url).toBe('https://www.jsdelivr.com/');
      expect(jsdelivr?.privacy_policy_url).toBe('https://www.jsdelivr.com/terms');
      expect(jsdelivr?.data_protection.length).toBeGreaterThan(0);

      expect(githubReleases?.badge).toBe('Firefox Updates');
      expect(githubReleases?.purpose).toContain('.xpi');
      expect(githubReleases?.purpose).toContain('updates.json');
      expect(githubReleases?.url).toBe('https://github.com/azocloud/good-old-finder/releases');
      expect(githubReleases?.privacy_policy_url).toBe(
        'https://docs.github.com/en/site-policy/privacy-policies/github-general-privacy-statement',
      );
      expect(githubReleases?.data_protection).toContain('GitHub Privacy Statement');

      const steamGames = licenses.data_sources.find((d) => d.name === 'kolioaris/steam-games');
      expect(steamGames).toBeDefined();
      expect(steamGames?.license).toBe('CC-BY-NC-4.0');
      expect(steamGames?.license_text).toContain('Attribution-NonCommercial 4.0 International');
      expect(steamGames?.license_text).toContain('Creative Commons Corporation');

      const d3Mini = licenses.data_sources.find((d) => d.name.includes('vllm-sr/d3-mini'));
      expect(d3Mini).toBeDefined();
      expect(d3Mini?.license).toBe('Apache-2.0');
      expect(d3Mini?.license_text).toContain('Apache License');
      expect(d3Mini?.license_text).toContain('Version 2.0, January 2004');

      expect(licenses.libraries.length).toBeGreaterThan(0);
      const scopes = new Set(licenses.libraries.map((lib) => lib.scope));
      expect(scopes.has('extension-build')).toBe(true);
      expect(scopes.has('pipeline-runtime')).toBe(true);
      expect(scopes.has('pipeline-optional')).toBe(true);
      expect(licenses.libraries.some((lib) => lib.name === 'esbuild')).toBe(true);
      expect(licenses.libraries.some((lib) => lib.name === 'httpx')).toBe(true);
      expect(licenses.libraries.some((lib) => lib.name === 'google-genai')).toBe(true);
      expect(licenses.libraries.some((lib) => lib.name === 'transformers')).toBe(true);

      for (const lib of licenses.libraries) {
        expect(lib.name.length).toBeGreaterThan(0);
        expect(lib.version.length).toBeGreaterThan(0);
        expect(lib.scope.length).toBeGreaterThan(0);
        expect(lib.license.length).toBeGreaterThan(0);
        expect(lib.license_text.trim().length).toBeGreaterThan(0);
      }
    });
  }

  it('provides valid AMO reviewer approval_notes metadata', () => {
    const amoMetadataPath = resolve(extensionRoot, 'manifests', 'amo-metadata.json');
    expect(existsSync(amoMetadataPath)).toBe(true);
    const amoMetadata = JSON.parse(readFileSync(amoMetadataPath, 'utf8')) as {
      version?: { approval_notes?: unknown };
    };
    expect(typeof amoMetadata.version?.approval_notes).toBe('string');
    expect((amoMetadata.version?.approval_notes as string).trim().length).toBeGreaterThan(0);
  });
});
