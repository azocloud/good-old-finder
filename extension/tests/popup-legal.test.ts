// @vitest-environment jsdom
import { readFileSync } from 'node:fs';
import { dirname, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import {
  initPopupTabs,
  loadLegalNotices,
  renderLicensesBundle,
} from '../src/popup/popup.ts';
import type { LicensesBundle } from '../src/types.ts';

const currentFile = fileURLToPath(import.meta.url);
const popupHtmlPath = resolve(dirname(currentFile), '..', 'src', 'popup', 'popup.html');
const popupHtml = readFileSync(popupHtmlPath, 'utf8');

function createFixtureBundle(): LicensesBundle {
  return {
    version: 1,
    generated_at: '2026-12-11T14:00:00Z',
    project: {
      name: 'Good Old Finder',
      license: 'MIT',
      repository: 'https://github.com/azocloud/good-old-finder',
      notice: 'Copyright (c) 2026 azocloud\nIndependent open-source project.',
      license_text: 'MIT License\n\nPermission is hereby granted, free of charge...',
    },
    disclaimers: [
      'Good Old Finder is an independent, unofficial open-source project and is not affiliated with Valve Corporation (Steam) or GOG sp. z o.o. (GOG.com).',
    ],
    data_sources: [
      {
        name: 'kolioaris/steam-games',
        role: 'Initial offline title-only candidate index (local-only during pipeline seeding; raw dataset not redistributed)',
        license: 'CC-BY-NC-4.0',
        url: 'https://huggingface.co/datasets/kolioaris/steam-games',
        license_url: 'https://creativecommons.org/licenses/by-nc/4.0/',
        attribution: 'Seeded offline from kolioaris/steam-games under CC-BY-NC-4.0.',
        license_text: 'Attribution-NonCommercial 4.0 International\n\nCreative Commons Corporation...',
      },
      {
        name: 'vllm-sr/d3-mini (Decision 3.0)',
        role: 'Optional multimodal decision model used during offline pipeline verification',
        license: 'Apache-2.0',
        url: 'https://huggingface.co/vllm-sr/d3-mini',
        license_url: 'https://www.apache.org/licenses/LICENSE-2.0',
        attribution: 'Optional Decision 3.0 inference uses vllm-sr/d3-mini under Apache-2.0.',
        license_text: 'Apache License, Version 2.0, January 2004...',
      },
    ],
    libraries: [
      {
        name: 'esbuild',
        version: '0.25.4',
        scope: 'extension-build',
        license: 'MIT',
        repository: 'https://github.com/evanw/esbuild',
        license_text: 'The MIT License (MIT)\nCopyright (c) 2020 Evan Wallace',
      },
      {
        name: 'pydantic',
        version: '2.11.0',
        scope: 'pipeline-runtime',
        license: 'MIT',
        repository: 'javascript:alert(1)',
        license_text: 'The MIT License (MIT)\nCopyright (c) 2017-present Samuel Colvin',
      },
      {
        name: 'insecure-pkg',
        version: '1.0.0',
        scope: 'pipeline-runtime',
        license: 'MIT',
        repository: 'http://example.com/repo',
        license_text: 'MIT License',
      },
    ],
  };
}

function mountPopupBody(): void {
  const parsed = new DOMParser().parseFromString(popupHtml, 'text/html');
  document.body.replaceChildren(...Array.from(parsed.body.childNodes));
}

describe('popup accessible tabs and legal notices view', () => {
  beforeEach(() => {
    mountPopupBody();
  });

  it('switches tabs via click and keyboard (ArrowRight, ArrowLeft, Home, End)', () => {
    const activated: string[] = [];
    initPopupTabs(document, (tabId) => {
      activated.push(tabId);
    });

    const statusTab = document.getElementById('tab-status') as HTMLButtonElement;
    const legalTab = document.getElementById('tab-legal') as HTMLButtonElement;
    const statusPanel = document.getElementById('panel-status') as HTMLElement;
    const legalPanel = document.getElementById('panel-legal') as HTMLElement;

    expect(statusTab.getAttribute('aria-selected')).toBe('true');
    expect(statusTab.getAttribute('tabindex')).toBe('0');
    expect(legalTab.getAttribute('aria-selected')).toBe('false');
    expect(legalTab.getAttribute('tabindex')).toBe('-1');
    expect(statusPanel.hidden).toBe(false);
    expect(legalPanel.hidden).toBe(true);

    // Initial state has not activated any new tab yet
    expect(activated).toEqual([]);

    // Click legal tab
    legalTab.click();
    expect(legalTab.getAttribute('aria-selected')).toBe('true');
    expect(legalTab.getAttribute('tabindex')).toBe('0');
    expect(statusTab.getAttribute('aria-selected')).toBe('false');
    expect(statusTab.getAttribute('tabindex')).toBe('-1');
    expect(statusPanel.hidden).toBe(true);
    expect(legalPanel.hidden).toBe(false);
    expect(activated).toEqual(['tab-legal']);

    // ArrowLeft from legal -> status
    legalTab.dispatchEvent(new KeyboardEvent('keydown', { key: 'ArrowLeft', bubbles: true }));
    expect(statusTab.getAttribute('aria-selected')).toBe('true');
    expect(document.activeElement).toBe(statusTab);
    expect(statusPanel.hidden).toBe(false);
    expect(legalPanel.hidden).toBe(true);

    // ArrowRight from status -> legal
    statusTab.dispatchEvent(new KeyboardEvent('keydown', { key: 'ArrowRight', bubbles: true }));
    expect(legalTab.getAttribute('aria-selected')).toBe('true');
    expect(document.activeElement).toBe(legalTab);
    expect(statusPanel.hidden).toBe(true);
    expect(legalPanel.hidden).toBe(false);

    // Home -> status
    legalTab.dispatchEvent(new KeyboardEvent('keydown', { key: 'Home', bubbles: true }));
    expect(statusTab.getAttribute('aria-selected')).toBe('true');
    expect(document.activeElement).toBe(statusTab);
    expect(statusPanel.hidden).toBe(false);
    expect(legalPanel.hidden).toBe(true);

    // End -> legal
    statusTab.dispatchEvent(new KeyboardEvent('keydown', { key: 'End', bubbles: true }));
    expect(legalTab.getAttribute('aria-selected')).toBe('true');
    expect(document.activeElement).toBe(legalTab);
    expect(statusPanel.hidden).toBe(true);
    expect(legalPanel.hidden).toBe(false);
  });

  it('renders disclaimers, data sources, project license, libraries, and filters unsafe URLs', () => {
    const container = document.getElementById('legal-content') as HTMLElement;
    const bundle = createFixtureBundle();

    renderLicensesBundle(container, bundle);

    const text = container.textContent ?? '';
    expect(text).toContain('Valve Corporation (Steam)');
    expect(text).toContain('GOG sp. z o.o. (GOG.com)');
    expect(text).toContain('kolioaris/steam-games');
    expect(text).toContain('CC-BY-NC-4.0');
    expect(text).toContain('Attribution-NonCommercial 4.0 International');
    expect(text).toContain('vllm-sr/d3-mini (Decision 3.0)');
    expect(text).toContain('Apache-2.0');
    expect(text).toContain('Good Old Finder');
    expect(text).toContain('MIT License');
    expect(text).toContain('esbuild');
    expect(text).toContain('0.25.4');
    expect(text).toContain('extension-build');
    expect(text).toContain('pydantic');
    expect(text).toContain('2.11.0');
    expect(text).toContain('pipeline-runtime');

    // Verbatim <pre class="gof-license-text"> blocks inside <details>
    const preBlocks = container.querySelectorAll('details > pre.gof-license-text');
    expect(preBlocks.length).toBeGreaterThanOrEqual(5);
    const preTexts = Array.from(preBlocks).map((el) => el.textContent ?? '');
    expect(preTexts.some((item) => item.includes('Attribution-NonCommercial 4.0 International'))).toBe(
      true,
    );
    expect(preTexts.some((item) => item.includes('Apache License, Version 2.0'))).toBe(true);
    expect(preTexts.some((item) => item.includes('MIT License'))).toBe(true);
    expect(preTexts.some((item) => item.includes('Samuel Colvin'))).toBe(true);

    // Every rendered anchor must be https: with noopener noreferrer; javascript: and http: URLs must NOT be rendered
    const anchors = Array.from(container.querySelectorAll('a'));
    expect(anchors.length).toBeGreaterThanOrEqual(4);
    for (const anchor of anchors) {
      const href = anchor.getAttribute('href') ?? '';
      expect(href.startsWith('https://')).toBe(true);
      expect(href).not.toContain('javascript:');
      expect(href).not.toContain('http://example.com');
      expect(anchor.getAttribute('target')).toBe('_blank');
      expect(anchor.getAttribute('rel')).toBe('noopener noreferrer');
    }
  });

  it('loads data/licenses.json via getExtensionUrl and renders an accessible fallback on failure', async () => {
    const container = document.getElementById('legal-content') as HTMLElement;
    const bundle = createFixtureBundle();

    const getExtensionUrl = vi.fn((path: string) => `chrome-extension://test-id/${path}`);
    const fetchOk = vi.fn(async () => new Response(JSON.stringify(bundle), { status: 200 }));

    const loaded = await loadLegalNotices(container, {
      getExtensionUrl,
      fetchFn: fetchOk as unknown as typeof fetch,
    });
    expect(loaded).not.toBeNull();
    expect(getExtensionUrl).toHaveBeenCalledWith('data/licenses.json');
    expect(fetchOk).toHaveBeenCalledWith('chrome-extension://test-id/data/licenses.json');
    expect(container.textContent).toContain('kolioaris/steam-games');

    // Error fallback on HTTP failure
    const fetchFail = vi.fn(async () => new Response('Not Found', { status: 404 }));
    const failed = await loadLegalNotices(container, {
      getExtensionUrl,
      fetchFn: fetchFail as unknown as typeof fetch,
    });
    expect(failed).toBeNull();
    const alertEl = container.querySelector('[role="alert"]');
    expect(alertEl).not.toBeNull();
    expect(alertEl?.textContent).toContain('Unable to load bundled license information');
    expect(alertEl?.textContent).toContain('HTTP 404');

    // Error fallback on invalid JSON schema
    const fetchInvalid = vi.fn(async () => new Response(JSON.stringify({ bad: true }), { status: 200 }));
    const invalid = await loadLegalNotices(container, {
      getExtensionUrl,
      fetchFn: fetchInvalid as unknown as typeof fetch,
    });
    expect(invalid).toBeNull();
    expect(container.querySelector('[role="alert"]')?.textContent).toContain(
      'Invalid license bundle format',
    );
  });
});
