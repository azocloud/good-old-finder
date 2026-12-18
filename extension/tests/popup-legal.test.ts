// @vitest-environment jsdom
import { readFileSync } from 'node:fs';
import { dirname, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import {
  applyGogLanguagePreference,
  applyThemePreference,
  handleAutoUpdateChange,
  handleRefresh,
  initPopupTabs,
  initTooltips,
  initViewMode,
  loadLegalNotices,
  renderLicensesBundle,
  renderStatus,
} from '../src/popup/popup.ts';
import type { ExtensionStatus, LicensesBundle } from '../src/types.ts';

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
    data_license: {
      name: 'Good Old Finder Catalog Data (data/*.json)',
      scope: 'All custom JSON files in the data/ directory.',
      license: 'CC-BY-4.0',
      url: 'https://github.com/azocloud/good-old-finder/tree/main/data',
      license_url: 'https://creativecommons.org/licenses/by/4.0/',
      attribution:
        'Copyright (c) 2026 azocloud — Good Old Finder. Licensed under Creative Commons Attribution 4.0 International (CC BY 4.0).',
      license_text: 'Attribution 4.0 International\n\nCreative Commons Corporation...',
    },
    disclaimers: [
      'Good Old Finder is an independent, unofficial open-source project and is not affiliated with Valve Corporation (Steam) or GOG sp. z o.o. (GOG.com).',
    ],
    third_party_services: [
      {
        name: 'jsDelivr CDN',
        badge: 'CDN',
        purpose: 'Optional delivery of static game-index JSON files and Firefox update manifests.',
        data_protection:
          'Automatic catalog updates are off by default; when contacted, jsDelivr processes standard HTTP connection metadata only.',
        url: 'https://www.jsdelivr.com/',
        privacy_policy_url: 'https://www.jsdelivr.com/terms',
      },
      {
        name: 'GitHub Releases',
        badge: 'Firefox Updates',
        purpose:
          'Delivers signed Firefox .xpi extension update packages from the latest GitHub Release after updates.json is fetched from jsDelivr.',
        data_protection:
          'Only contacted on Firefox when downloading an extension update; GitHub processes standard HTTP connection metadata under the GitHub Privacy Statement.',
        url: 'https://github.com/azocloud/good-old-finder/releases',
        privacy_policy_url:
          'https://docs.github.com/en/site-policy/privacy-policies/github-general-privacy-statement',
      },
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

  it('switches across all three tabs (Status -> Settings -> Legal) via click and keyboard', () => {
    const activated: string[] = [];
    initPopupTabs(document, (tabId) => {
      activated.push(tabId);
    });

    const tabs = Array.from(document.querySelectorAll<HTMLButtonElement>('[role="tab"]'));
    expect(tabs.map((tab) => tab.id)).toEqual(['tab-status', 'tab-settings', 'tab-legal']);

    const statusTab = document.getElementById('tab-status') as HTMLButtonElement;
    const settingsTab = document.getElementById('tab-settings') as HTMLButtonElement;
    const legalTab = document.getElementById('tab-legal') as HTMLButtonElement;
    const statusPanel = document.getElementById('panel-status') as HTMLElement;
    const settingsPanel = document.getElementById('panel-settings') as HTMLElement;
    const legalPanel = document.getElementById('panel-legal') as HTMLElement;

    expect(statusTab.getAttribute('aria-selected')).toBe('true');
    expect(statusTab.getAttribute('tabindex')).toBe('0');
    expect(settingsTab.getAttribute('aria-selected')).toBe('false');
    expect(settingsTab.getAttribute('tabindex')).toBe('-1');
    expect(legalTab.getAttribute('aria-selected')).toBe('false');
    expect(legalTab.getAttribute('tabindex')).toBe('-1');
    expect(statusPanel.hidden).toBe(false);
    expect(settingsPanel.hidden).toBe(true);
    expect(legalPanel.hidden).toBe(true);

    // Initial state has not activated any new tab yet
    expect(activated).toEqual([]);

    // Click Settings tab (second tab)
    settingsTab.click();
    expect(settingsTab.getAttribute('aria-selected')).toBe('true');
    expect(settingsTab.getAttribute('tabindex')).toBe('0');
    expect(statusPanel.hidden).toBe(true);
    expect(settingsPanel.hidden).toBe(false);
    expect(legalPanel.hidden).toBe(true);
    expect(document.title).toBe('Settings | Good Old Finder');
    expect(activated).toEqual(['tab-settings']);

    // ArrowRight from Settings -> Legal
    settingsTab.dispatchEvent(new KeyboardEvent('keydown', { key: 'ArrowRight', bubbles: true }));
    expect(legalTab.getAttribute('aria-selected')).toBe('true');
    expect(document.activeElement).toBe(legalTab);
    expect(document.title).toBe('Legal & Licenses | Good Old Finder');
    expect(statusPanel.hidden).toBe(true);
    expect(settingsPanel.hidden).toBe(true);
    expect(legalPanel.hidden).toBe(false);

    // ArrowLeft from Legal -> Settings
    legalTab.dispatchEvent(new KeyboardEvent('keydown', { key: 'ArrowLeft', bubbles: true }));
    expect(settingsTab.getAttribute('aria-selected')).toBe('true');
    expect(document.activeElement).toBe(settingsTab);
    expect(settingsPanel.hidden).toBe(false);

    // Home -> Status
    settingsTab.dispatchEvent(new KeyboardEvent('keydown', { key: 'Home', bubbles: true }));
    expect(statusTab.getAttribute('aria-selected')).toBe('true');
    expect(document.activeElement).toBe(statusTab);
    expect(statusPanel.hidden).toBe(false);

    // End -> Legal
    statusTab.dispatchEvent(new KeyboardEvent('keydown', { key: 'End', bubbles: true }));
    expect(legalTab.getAttribute('aria-selected')).toBe('true');
    expect(document.activeElement).toBe(legalTab);
    expect(legalPanel.hidden).toBe(false);
  });

  it('omits subtitle, shows updated footer, and applies theme overrides via custom dropdown', () => {
    expect(document.body.textContent ?? '').not.toContain('Steam to GOG store link index');

    const footerText = (document.querySelector('.gof-popup-footer')?.textContent ?? '').trim();
    expect(footerText).toBe('Not affiliated with Valve (Steam) or GOG.');

    const themeSelect = document.getElementById('theme-select') as HTMLSelectElement;
    expect(themeSelect).not.toBeNull();
    expect(themeSelect.tagName).toBe('SELECT');
    expect(document.querySelectorAll('input[name="gof-theme"]')).toHaveLength(0);

    applyThemePreference('dark', document);
    expect(document.querySelector<HTMLMetaElement>('meta[name="color-scheme"]')?.content).toBe(
      'dark',
    );
    expect(document.documentElement.dataset.theme).toBe('dark');
    expect(themeSelect.value).toBe('dark');

    applyThemePreference('light', document);
    expect(document.querySelector<HTMLMetaElement>('meta[name="color-scheme"]')?.content).toBe(
      'light',
    );
    expect(document.documentElement.dataset.theme).toBe('light');
    expect(themeSelect.value).toBe('light');

    applyThemePreference('high-contrast', document);
    expect(document.querySelector<HTMLMetaElement>('meta[name="color-scheme"]')?.content).toBe(
      'dark',
    );
    expect(document.documentElement.dataset.theme).toBe('high-contrast');
    expect(themeSelect.value).toBe('high-contrast');

    applyThemePreference('system', document);
    expect(document.querySelector<HTMLMetaElement>('meta[name="color-scheme"]')?.content).toBe(
      'light dark',
    );
    expect(document.documentElement.dataset.theme).toBeUndefined();
    expect(themeSelect.value).toBe('system');
  });

  it('supports full-tab view mode (?view=tab), skip link, and aria-describedby on settings controls', () => {
    const openTabBtn = document.getElementById('open-tab-btn') as HTMLButtonElement;
    expect(openTabBtn).not.toBeNull();
    expect(openTabBtn.getAttribute('aria-label')).toBe('Open in full browser tab');

    // Popup mode (default)
    window.history.replaceState({}, '', '/popup/popup.html');
    expect(initViewMode(document)).toBe(false);
    expect(document.documentElement.dataset.view).toBeUndefined();
    expect(openTabBtn.hidden).toBe(false);

    // Full browser tab mode
    window.history.replaceState({}, '', '/popup/popup.html?view=tab');
    expect(initViewMode(document)).toBe(true);
    expect(document.documentElement.dataset.view).toBe('tab');
    expect(openTabBtn.hidden).toBe(true);
    window.history.replaceState({}, '', '/');

    // Skip link targets main landmark
    const skipLink = document.querySelector<HTMLAnchorElement>('a.gof-skip-link');
    expect(skipLink?.getAttribute('href')).toBe('#main-content');
    expect(document.getElementById('main-content')?.getAttribute('tabindex')).toBe('-1');

    // Every settings control programmatically references its visible hint
    for (const [controlId, hintId] of [
      ['theme-select', 'theme-system-hint'],
      ['gog-language-select', 'gog-language-hint'],
      ['auto-update-toggle', 'auto-update-hint'],
      ['include-potential-toggle', 'include-potential-hint'],
      ['referral-links-toggle', 'referral-links-hint'],
    ] as const) {
      const control = document.getElementById(controlId);
      const hint = document.getElementById(hintId);
      expect(control?.getAttribute('aria-describedby')).toBe(hintId);
      expect(hint).not.toBeNull();
    }
  });

  it('offers all supported GOG link languages and updates hint without changing UI language', () => {
    const langSelect = document.getElementById('gog-language-select') as HTMLSelectElement;
    const langHint = document.getElementById('gog-language-hint') as HTMLElement;
    expect(langSelect).not.toBeNull();
    expect(langSelect.tagName).toBe('SELECT');
    expect(Array.from(langSelect.options).map((option) => option.value)).toEqual([
      'en',
      'de',
      'pl',
      'fr',
      'ru',
      'zh',
      'es',
    ]);
    expect(langSelect.value).toBe('en');

    applyGogLanguagePreference('de', document);
    expect(langSelect.value).toBe('de');
    expect(langHint.textContent).toContain('gog.com/de/game/...');
    expect(langHint.textContent).toContain('Does not change extension UI language');

    applyGogLanguagePreference('zh', document);
    expect(langSelect.value).toBe('zh');
    expect(langHint.textContent).toContain('gog.com/zh/game/...');

    // Falls back safely to 'en' if status omits gogLanguage (e.g. stale background worker)
    applyGogLanguagePreference(undefined as unknown as 'en', document);
    expect(langSelect.value).toBe('en');
    expect(langHint.textContent).toContain('gog.com/en/game/...');

    renderStatus(
      {
        indexedCount: 10,
        potentialIndexedCount: 0,
        includePotentialMatches: false,
        autoUpdateCatalog: false,
        enableReferralLinks: false,
        theme: undefined as unknown as 'system',
        gogLanguage: undefined as unknown as 'en',
        generatedAt: null,
        lastSyncAt: null,
        source: 'bundled',
        stale: false,
      },
      document,
    );
    expect(langSelect.value).toBe('en');
    expect((document.getElementById('theme-select') as HTMLSelectElement).value).toBe('system');
  });

  it('shows warning icon when auto-updates are off and info icon when potential matches are off', () => {
    initTooltips(document);

    const baseStatus: ExtensionStatus = {
      indexedCount: 742,
      potentialIndexedCount: 0,
      includePotentialMatches: false,
      autoUpdateCatalog: false,
      enableReferralLinks: false,
      theme: 'system',
      gogLanguage: 'en',
      generatedAt: '2026-12-11T20:55:00Z',
      lastSyncAt: '2026-12-11T20:55:00Z',
      source: 'bundled',
      stale: false,
    };

    renderStatus(baseStatus, document);

    const autoUpdateWarning = document.getElementById('auto-update-warning') as HTMLElement;
    const potentialInfo = document.getElementById('potential-disabled-info') as HTMLElement;
    const potentialCount = document.getElementById('potential-count') as HTMLElement;
    const dataGenerated = document.getElementById('data-generated') as HTMLElement;
    const dataSource = document.getElementById('data-source') as HTMLElement;

    expect(autoUpdateWarning.hidden).toBe(false);
    expect(potentialInfo.hidden).toBe(false);
    expect(potentialCount.textContent).toBe('Disabled');
    expect(dataGenerated.textContent).not.toBe('—');
    expect(dataGenerated.textContent).not.toBe('Never');
    expect(dataSource.textContent).toBe('bundled');
    expect(document.getElementById('tip-auto-update')?.textContent).toContain(
      'Automatic catalog updates are disabled',
    );
    expect(document.getElementById('tip-potential-info')?.textContent).toContain(
      'Potential matches are disabled',
    );

    // Click toggle + Escape dismissal + aria-expanded sync
    const warnTrigger = autoUpdateWarning.querySelector('button') as HTMLButtonElement;
    expect(warnTrigger.getAttribute('aria-expanded')).toBe('false');
    warnTrigger.click();
    expect(autoUpdateWarning.classList.contains('is-open')).toBe(true);
    expect(warnTrigger.getAttribute('aria-expanded')).toBe('true');
    warnTrigger.focus();
    document.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true }));
    expect(autoUpdateWarning.classList.contains('is-open')).toBe(false);
    expect(autoUpdateWarning.classList.contains('is-dismissed')).toBe(true);
    expect(warnTrigger.getAttribute('aria-expanded')).toBe('false');

    // Enabling both hides both icons and shows numeric potential count
    renderStatus(
      {
        ...baseStatus,
        autoUpdateCatalog: true,
        includePotentialMatches: true,
        potentialIndexedCount: 15,
        gogLanguage: 'de',
      },
      document,
    );
    expect(autoUpdateWarning.hidden).toBe(true);
    expect(potentialInfo.hidden).toBe(true);
    expect(potentialCount.textContent).toBe('15');
    expect((document.getElementById('gog-language-select') as HTMLSelectElement).value).toBe('de');
    expect(document.getElementById('gog-language-hint')?.textContent).toContain('gog.com/de/game/...');
  });

  it('renders disclaimers (with GitHub repo link), third-party services, data sources, project license, libraries, and filters unsafe URLs', () => {
    const container = document.getElementById('legal-content') as HTMLElement;
    const bundle = createFixtureBundle();

    renderLicensesBundle(container, bundle);

    const headings = Array.from(container.querySelectorAll('h2.gof-legal-heading')).map(
      (el) => el.textContent,
    );
    expect(headings).toEqual([
      'Disclaimers',
      'Third-Party Services & Data Protection',
      'Data Sources & Attribution',
      'Project License',
      'Data License',
      'Used Libraries',
    ]);

    const repoLinks = Array.from(container.querySelectorAll<HTMLAnchorElement>('a')).filter(
      (a) => a.getAttribute('href') === 'https://github.com/azocloud/good-old-finder',
    );
    expect(repoLinks.length).toBeGreaterThanOrEqual(2);

    const librariesDetails = container.querySelector<HTMLDetailsElement>(
      'details.gof-libraries-details',
    );
    expect(librariesDetails).not.toBeNull();
    expect(librariesDetails?.open).toBe(false);
    expect(librariesDetails?.querySelector('summary')?.textContent).toBe(
      `Show used libraries (${bundle.libraries.length})`,
    );

    const text = container.textContent ?? '';
    expect(text).toContain('Valve Corporation (Steam)');
    expect(text).toContain('GOG sp. z o.o. (GOG.com)');
    expect(text).toContain('jsDelivr CDN');
    expect(text).not.toContain('Prospect One');
    expect(text).toContain('Automatic catalog updates are off by default');
    expect(text).toContain('GitHub Releases');
    expect(text).toContain('Firefox Updates');
    expect(text).toContain('GitHub Privacy Statement');
    expect(text).toContain('kolioaris/steam-games');
    expect(text).toContain('CC-BY-NC-4.0');
    expect(text).toContain('Attribution-NonCommercial 4.0 International');
    expect(text).toContain('vllm-sr/d3-mini (Decision 3.0)');
    expect(text).toContain('Apache-2.0');
    expect(text).toContain('Good Old Finder');
    expect(text).toContain('MIT License');
    expect(text).toContain('Good Old Finder Catalog Data (data/*.json)');
    expect(text).toContain('CC-BY-4.0');
    expect(text).toContain('Attribution 4.0 International');
    expect(text).toContain('esbuild');
    expect(text).toContain('0.25.4');
    expect(text).toContain('extension-build');
    expect(text).toContain('pydantic');
    expect(text).toContain('2.11.0');
    expect(text).toContain('pipeline-runtime');

    // Verbatim <pre class="gof-license-text"> blocks inside <details>
    const preBlocks = container.querySelectorAll('details > pre.gof-license-text');
    expect(preBlocks.length).toBeGreaterThanOrEqual(6);
    const preTexts = Array.from(preBlocks).map((el) => el.textContent ?? '');
    expect(preTexts.some((item) => item.includes('Attribution-NonCommercial 4.0 International'))).toBe(
      true,
    );
    expect(preTexts.some((item) => item.includes('Apache License, Version 2.0'))).toBe(true);
    expect(preTexts.some((item) => item.includes('MIT License'))).toBe(true);
    expect(preTexts.some((item) => item.includes('Attribution 4.0 International'))).toBe(true);
    expect(preTexts.some((item) => item.includes('Samuel Colvin'))).toBe(true);

    const renderedLinks = Array.from(container.querySelectorAll<HTMLAnchorElement>('a')).map(
      (a) => a.getAttribute('href'),
    );
    expect(renderedLinks).toContain('https://github.com/azocloud/good-old-finder/releases');
    expect(renderedLinks).toContain(
      'https://docs.github.com/en/site-policy/privacy-policies/github-general-privacy-statement',
    );
    expect(renderedLinks).toContain('https://github.com/azocloud/good-old-finder/tree/main/data');
    expect(renderedLinks).toContain('https://creativecommons.org/licenses/by/4.0/');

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

  it('requests optional jsDelivr permission synchronously on Refresh Data and Automatic catalog updates', async () => {
    const refreshBtn = document.getElementById('refresh-btn') as HTMLButtonElement;
    const statusMsg = document.getElementById('status-message') as HTMLElement;
    const autoToggle = document.getElementById('auto-update-toggle') as HTMLInputElement;
    const settingsMsg = document.getElementById('settings-message') as HTMLElement;

    // 1. Denied on Refresh Data: does not send REFRESH_DATA and shows error.
    const order: string[] = [];
    const sendMessage = vi.fn(async () => ({ ok: true }));
    await handleRefresh(refreshBtn, {
      requestPermission: () => {
        order.push('requestPermission');
        return Promise.resolve(false);
      },
      setPendingAction: async () => {
        order.push('setPendingAction');
      },
      clearPendingAction: async () => {
        order.push('clearPendingAction');
      },
      sendMessage: sendMessage as never,
    });
    expect(order[0]).toBe('requestPermission');
    expect(sendMessage).not.toHaveBeenCalled();
    expect(refreshBtn.disabled).toBe(false);
    expect(statusMsg.textContent).toContain('Access to jsDelivr CDN was not granted');
    expect(statusMsg.classList.contains('is-error')).toBe(true);

    // 2. Denied on enabling autoUpdateCatalog: reverts toggle and does not persist preference.
    autoToggle.checked = true;
    const updatePref = vi.fn(async (_patch: Record<string, unknown>) => {});
    await handleAutoUpdateChange(autoToggle, {
      requestPermission: async () => false,
      setPendingAction: async () => {},
      clearPendingAction: async () => {},
      updatePref: updatePref as never,
    });
    expect(autoToggle.checked).toBe(false);
    expect(autoToggle.disabled).toBe(false);
    expect(updatePref).not.toHaveBeenCalled();
    expect(settingsMsg.textContent).toContain('Automatic catalog updates remain disabled');

    // 3. Granted on enabling autoUpdateCatalog: persists preference.
    autoToggle.checked = true;
    await handleAutoUpdateChange(autoToggle, {
      requestPermission: async () => true,
      setPendingAction: async () => {},
      clearPendingAction: async () => {},
      updatePref: updatePref as never,
    });
    expect(updatePref).toHaveBeenCalledTimes(1);
    expect(updatePref.mock.calls[0]?.[0]).toEqual({ autoUpdateCatalog: true });

    // 4. Disabling autoUpdateCatalog: does NOT request permission.
    autoToggle.checked = false;
    const requestOnDisable = vi.fn(async () => true);
    await handleAutoUpdateChange(autoToggle, {
      requestPermission: requestOnDisable,
      updatePref: updatePref as never,
    });
    expect(requestOnDisable).not.toHaveBeenCalled();
    expect(updatePref).toHaveBeenCalledTimes(2);
    expect(updatePref.mock.calls[1]?.[0]).toEqual({ autoUpdateCatalog: false });
  });
});
