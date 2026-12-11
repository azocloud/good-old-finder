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
      expect(manifest.manifest_version).toBe(3);
      expect(manifest.permissions).toEqual(['storage']);
      expect(manifest.host_permissions).toEqual([
        'https://raw.githubusercontent.com/azocloud/good-old-finder/*',
      ]);

      if (target === 'chrome') {
        expect(manifest.background).toEqual({ service_worker: 'background.js' });
      } else {
        expect(manifest.background).toEqual({ scripts: ['background.js'] });
        expect(manifest.browser_specific_settings).toEqual({
          gecko: {
            id: 'good-old-finder@azocloud.github.io',
            strict_min_version: '121.0',
          },
        });
      }

      expect(existsSync(resolve(distDir, 'background.js'))).toBe(true);
      expect(existsSync(resolve(distDir, 'content.js'))).toBe(true);
      expect(existsSync(resolve(distDir, 'content.css'))).toBe(true);
      expect(existsSync(resolve(distDir, 'popup', 'popup.js'))).toBe(true);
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
    });
  }
});
