// @vitest-environment jsdom
import { readFileSync } from 'node:fs';
import { dirname, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import { afterEach, describe, expect, it } from 'vitest';
import { injectGogButton } from '../src/button-injector.ts';
import { applyI18nToDocument, getUiLanguage, t } from '../src/i18n.ts';

const currentFile = fileURLToPath(import.meta.url);
const extensionRoot = resolve(dirname(currentFile), '..');
const popupHtml = readFileSync(resolve(extensionRoot, 'src', 'popup', 'popup.html'), 'utf8');

interface LocaleEntry {
  message: string;
  placeholders?: Record<string, { content: string }>;
}

function loadLocale(locale: 'en' | 'de' | 'es' | 'fr'): Record<string, LocaleEntry> {
  const path = resolve(extensionRoot, '_locales', locale, 'messages.json');
  return JSON.parse(readFileSync(path, 'utf8')) as Record<string, LocaleEntry>;
}

function formatLocaleMessage(
  catalog: Record<string, LocaleEntry>,
  key: string,
  substitutions?: string | string[],
): string {
  const entry = catalog[key];
  if (!entry) {
    return '';
  }
  const subs =
    substitutions === undefined
      ? []
      : Array.isArray(substitutions)
        ? substitutions
        : [substitutions];

  let result = entry.message;
  if (entry.placeholders) {
    for (const [name, def] of Object.entries(entry.placeholders)) {
      const value = def.content.replace(/\$(\d+)/g, (_, idxStr: string) => {
        const idx = Number.parseInt(idxStr, 10) - 1;
        return subs[idx] ?? '';
      });
      result = result.replace(new RegExp(`\\$${name}\\$`, 'gi'), value);
    }
  }
  return result;
}

const originalBrowser = globalThis.browser;
const originalChrome = globalThis.chrome;

function installMockI18n(locale: 'en' | 'de' | 'es' | 'fr', uiLanguage: string): void {
  const catalog = loadLocale(locale);
  globalThis.browser = {
    runtime: {
      getURL: (p: string) => p,
      sendMessage: async () => undefined,
      onMessage: { addListener: () => {} },
    },
    storage: {
      local: {
        get: async () => ({}),
        set: async () => {},
      },
    },
    i18n: {
      getMessage: (key, substitutions) => formatLocaleMessage(catalog, key, substitutions),
      getUILanguage: () => uiLanguage,
    },
  };
}

afterEach(() => {
  globalThis.browser = originalBrowser;
  globalThis.chrome = originalChrome;
});

describe('WebExtension i18n helper and _locales catalogs', () => {
  it('resolves supported browser UI languages with regional variants and defaults to en', () => {
    globalThis.browser = undefined;
    globalThis.chrome = undefined;
    expect(getUiLanguage()).toBe('en');

    installMockI18n('de', 'de-AT');
    expect(getUiLanguage()).toBe('de');

    installMockI18n('es', 'es-MX');
    expect(getUiLanguage()).toBe('es');

    installMockI18n('fr', 'fr_CA');
    expect(getUiLanguage()).toBe('fr');

    installMockI18n('en', 'ja-JP');
    expect(getUiLanguage()).toBe('en');
  });

  it('uses browser.i18n.getMessage when available and falls back safely otherwise', () => {
    globalThis.browser = undefined;
    globalThis.chrome = undefined;
    expect(t('msgThemeUpdated', 'Theme set to $1.', ['Dark'])).toBe('Theme set to Dark.');

    installMockI18n('es', 'es-ES');
    expect(t('msgThemeUpdated', 'Theme set to $1.', ['Oscuro'])).toBe('Tema establecido en Oscuro.');
    expect(t('nonExistentKey', 'Fallback text')).toBe('Fallback text');
  });

  it('references only valid message keys in popup.html and keeps placeholder keys aligned across locales', () => {
    const enCatalog = loadLocale('en');
    const parsed = new DOMParser().parseFromString(popupHtml, 'text/html');

    for (const attr of ['data-i18n', 'data-i18n-aria-label', 'data-i18n-title'] as const) {
      for (const el of Array.from(parsed.querySelectorAll(`[${attr}]`))) {
        const key = el.getAttribute(attr);
        expect(key).toBeTruthy();
        expect(enCatalog[key as string]).toBeDefined();
      }
    }

    for (const locale of ['de', 'es', 'fr'] as const) {
      const catalog = loadLocale(locale);
      expect(Object.keys(catalog).sort()).toEqual(Object.keys(enCatalog).sort());
      for (const [key, enEntry] of Object.entries(enCatalog)) {
        const enPlaceholders = Object.keys(enEntry.placeholders ?? {}).sort();
        const localePlaceholders = Object.keys(catalog[key]?.placeholders ?? {}).sort();
        expect(localePlaceholders).toEqual(enPlaceholders);
      }
    }
  });

  it('translates popup DOM, attributes, html lang, and safe referral code tag in German', () => {
    installMockI18n('de', 'de-DE');
    const parsed = new DOMParser().parseFromString(popupHtml, 'text/html');
    document.documentElement.lang = 'en';
    document.title = parsed.title;
    document.body.replaceChildren(...Array.from(parsed.body.childNodes));

    applyI18nToDocument(document);

    expect(document.documentElement.lang).toBe('de');
    expect(document.getElementById('tab-settings')?.textContent).toBe('Einstellungen');
    expect(document.getElementById('tab-legal')?.textContent).toBe('Rechtliches & Lizenzen');
    expect(document.getElementById('refresh-btn')?.textContent).toBe('Daten aktualisieren');
    expect(document.getElementById('open-tab-btn')?.getAttribute('aria-label')).toBe(
      'In einem vollständigen Browser-Tab öffnen',
    );
    expect(document.querySelector('.gof-popup-footer p')?.textContent).toBe(
      'Steht in keinerlei Verbindung zu Valve (Steam) oder GOG.',
    );

    const referralHint = document.getElementById('referral-links-hint');
    expect(referralHint?.textContent).toContain('Standardmäßig deaktiviert.');
    expect(referralHint?.querySelector('code')?.textContent).toBe(
      '?utm_source=gof-good-old-finder-extension&utm_medium=referral',
    );
  });

  it('translates injected Steam store page GOG buttons via browser.i18n', () => {
    installMockI18n('fr', 'fr-FR');
    document.body.innerHTML = `
      <div class="game_area_purchase_game">
        <div class="game_purchase_action">
          <div class="game_purchase_action_bg"></div>
        </div>
      </div>
    `;

    expect(
      injectGogButton(document, {
        gog_id: '1207664643',
        url: 'https://www.gog.com/fr/game/the_witcher_3_wild_hunt',
      }),
    ).toBe(true);
    const primaryBtn = document.querySelector<HTMLAnchorElement>('[data-gof-gog-button]');
    expect(primaryBtn?.querySelector('.gof-gog-label')?.textContent).toBe('Disponible sur GOG');
    expect(primaryBtn?.querySelector('.gof-sr-only')?.textContent).toBe(
      " (s'ouvre dans un nouvel onglet)",
    );

    document.body.innerHTML = `
      <div class="game_area_purchase_game">
        <div class="game_purchase_action">
          <div class="game_purchase_action_bg"></div>
        </div>
      </div>
    `;
    expect(
      injectGogButton(document, {
        gog_id: '999000',
        url: 'https://www.gog.com/fr/game/potential_game',
        tier: 'potential',
      }),
    ).toBe(true);
    const potentialBtn = document.querySelector<HTMLAnchorElement>('[data-gof-gog-button]');
    expect(potentialBtn?.querySelector('.gof-gog-label')?.textContent).toBe('Peut-être sur GOG');
    expect(potentialBtn?.getAttribute('aria-label')).toContain('correspondance potentielle');
  });
});
