const SUPPORTED_UI_LOCALES = new Set(['en', 'de', 'es', 'fr']);
const REFERRAL_TAG_TOKEN = '__GOF_REFERRAL_TAG__';
const REFERRAL_TAG_DISPLAY = '?utm_source=gof-good-old-finder-extension&utm_medium=referral';

export type SupportedUiLocale = 'en' | 'de' | 'es' | 'fr';

export function getUiLanguage(): SupportedUiLocale {
  const api = globalThis.browser ?? globalThis.chrome;
  try {
    const raw = api?.i18n?.getUILanguage?.();
    if (typeof raw === 'string' && raw.trim().length > 0) {
      const base = raw.trim().toLowerCase().split(/[-_]/)[0] ?? 'en';
      if (SUPPORTED_UI_LOCALES.has(base)) {
        return base as SupportedUiLocale;
      }
    }
  } catch {
    // Fall back to default locale.
  }
  return 'en';
}

function applyFallbackSubstitutions(
  template: string,
  substitutions?: string | string[],
): string {
  if (substitutions === undefined) {
    return template;
  }
  const list = Array.isArray(substitutions) ? substitutions : [substitutions];
  return template.replace(/\$(\d+)/g, (match, indexStr: string) => {
    const idx = Number.parseInt(indexStr, 10) - 1;
    const replacement = list[idx];
    return replacement !== undefined ? replacement : match;
  });
}

export function t(
  key: string,
  fallback: string,
  substitutions?: string | string[],
): string {
  const api = globalThis.browser ?? globalThis.chrome;
  try {
    const localized = api?.i18n?.getMessage?.(key, substitutions);
    if (typeof localized === 'string' && localized.length > 0) {
      return localized;
    }
  } catch {
    // Fall back to default English string outside extension runtime.
  }
  return applyFallbackSubstitutions(fallback, substitutions);
}

function renderReferralHint(doc: Document): void {
  const hintEl = doc.getElementById('referral-links-hint');
  if (!hintEl) {
    return;
  }
  const template = t(
    'settingReferralLinksHint',
    `Off by default. Strictly opt-in (no affiliate deal or commission). Appends $1 to Steam page GOG buttons so GOG can see visits came from this extension.`,
    [REFERRAL_TAG_TOKEN],
  );
  const parts = template.split(REFERRAL_TAG_TOKEN);
  const nodes: Node[] = [];
  parts.forEach((part, index) => {
    if (part.length > 0) {
      nodes.push(doc.createTextNode(part));
    }
    if (index < parts.length - 1) {
      const codeEl = doc.createElement('code');
      codeEl.textContent = REFERRAL_TAG_DISPLAY;
      nodes.push(codeEl);
    }
  });
  hintEl.replaceChildren(...nodes);
}

export function applyI18nToDocument(doc: Document = document): void {
  if (doc.documentElement) {
    doc.documentElement.lang = getUiLanguage();
  }

  for (const el of Array.from(doc.querySelectorAll<HTMLElement>('[data-i18n]'))) {
    const key = el.getAttribute('data-i18n');
    if (key) {
      el.textContent = t(key, el.textContent ?? '');
    }
  }

  for (const el of Array.from(doc.querySelectorAll<HTMLElement>('[data-i18n-aria-label]'))) {
    const key = el.getAttribute('data-i18n-aria-label');
    if (key) {
      el.setAttribute('aria-label', t(key, el.getAttribute('aria-label') ?? ''));
    }
  }

  for (const el of Array.from(doc.querySelectorAll<HTMLElement>('[data-i18n-title]'))) {
    const key = el.getAttribute('data-i18n-title');
    if (key) {
      el.setAttribute('title', t(key, el.getAttribute('title') ?? ''));
    }
  }

  const titleEl = doc.querySelector('title');
  if (titleEl) {
    const titleKey = titleEl.getAttribute('data-i18n');
    if (titleKey) {
      doc.title = t(titleKey, doc.title);
    }
  }

  renderReferralHint(doc);
}
