import type { GogLanguage } from './types.ts';

const STEAM_HOST = 'store.steampowered.com';
const STEAM_APP_PATH_RE = /^\/app\/([1-9]\d*)(?:\/|$)/;
const ALLOWED_GOG_HOSTS = new Set(['gog.com', 'www.gog.com']);
export const GOG_LANGUAGES = ['en', 'de', 'pl', 'fr', 'ru', 'zh', 'es'] as const;
const ALLOWED_GOG_LANGUAGES = new Set<string>(GOG_LANGUAGES);
const GOG_EN_PATH_PREFIX_RE = /^\/en(\/|$)/i;

export function isGogLanguage(value: unknown): value is GogLanguage {
  return typeof value === 'string' && ALLOWED_GOG_LANGUAGES.has(value);
}

export function extractSteamAppId(rawUrl: string): string | null {
  if (!rawUrl || typeof rawUrl !== 'string') {
    return null;
  }

  let parsed: URL;
  try {
    parsed = new URL(rawUrl);
  } catch {
    return null;
  }

  if (parsed.protocol !== 'https:' || parsed.hostname.toLowerCase() !== STEAM_HOST) {
    return null;
  }

  const match = STEAM_APP_PATH_RE.exec(parsed.pathname);
  return match?.[1] ?? null;
}

export function isSafeGogUrl(rawUrl: string): boolean {
  if (!rawUrl || typeof rawUrl !== 'string') {
    return false;
  }

  let parsed: URL;
  try {
    parsed = new URL(rawUrl);
  } catch {
    return false;
  }

  if (parsed.protocol !== 'https:') {
    return false;
  }

  if (parsed.username !== '' || parsed.password !== '') {
    return false;
  }

  return ALLOWED_GOG_HOSTS.has(parsed.hostname.toLowerCase());
}

export const GOG_REFERRAL_UTM_SOURCE = 'gof-good-old-finder-extension';
export const GOG_REFERRAL_UTM_MEDIUM = 'referral';

export function formatGogButtonUrl(
  rawUrl: string,
  enableReferralLinks: boolean,
  gogLanguage: GogLanguage = 'en',
): string | null {
  if (!isSafeGogUrl(rawUrl)) {
    return null;
  }
  const safeLang: GogLanguage = isGogLanguage(gogLanguage) ? gogLanguage : 'en';
  if (!enableReferralLinks && safeLang === 'en') {
    return rawUrl;
  }
  const parsed = new URL(rawUrl);
  if (safeLang !== 'en') {
    parsed.pathname = parsed.pathname.replace(GOG_EN_PATH_PREFIX_RE, `/${safeLang}$1`);
  }
  if (enableReferralLinks) {
    parsed.searchParams.set('utm_source', GOG_REFERRAL_UTM_SOURCE);
    parsed.searchParams.set('utm_medium', GOG_REFERRAL_UTM_MEDIUM);
  }
  return parsed.toString();
}
