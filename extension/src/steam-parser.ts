const STEAM_HOST = 'store.steampowered.com';
const STEAM_APP_PATH_RE = /^\/app\/([1-9]\d*)(?:\/|$)/;
const ALLOWED_GOG_HOSTS = new Set(['gog.com', 'www.gog.com']);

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

export function formatGogButtonUrl(rawUrl: string, enableReferralLinks: boolean): string | null {
  if (!isSafeGogUrl(rawUrl)) {
    return null;
  }
  if (!enableReferralLinks) {
    return rawUrl;
  }
  const parsed = new URL(rawUrl);
  parsed.searchParams.set('utm_source', GOG_REFERRAL_UTM_SOURCE);
  parsed.searchParams.set('utm_medium', GOG_REFERRAL_UTM_MEDIUM);
  return parsed.toString();
}
