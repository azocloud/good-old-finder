import { getExtensionUrl, storageGet, storageSet } from './browser-api.ts';
import { formatGogButtonUrl, isSafeGogUrl } from './steam-parser.ts';
import type {
  DataSource,
  ExtensionSettings,
  ExtensionStatus,
  GogMatch,
  SteamToGogData,
  ThemePreference,
} from './types.ts';

export const REMOTE_DATA_URL =
  'https://cdn.jsdelivr.net/gh/azocloud/good-old-finder@main/data/steam_to_gog.json';
export const REMOTE_POTENTIAL_DATA_URL =
  'https://cdn.jsdelivr.net/gh/azocloud/good-old-finder@main/data/steam_to_gog_potential.json';
export const BUNDLED_DATA_PATH = 'data/steam_to_gog.json';
export const BUNDLED_POTENTIAL_DATA_PATH = 'data/steam_to_gog_potential.json';
export const STORAGE_KEY = 'gof_dataset_cache';
export const POTENTIAL_STORAGE_KEY = 'gof_potential_dataset_cache';
export const SETTINGS_STORAGE_KEY = 'gof_settings';
export const DEFAULT_TTL_MS = 24 * 60 * 60 * 1000;

export const DEFAULT_SETTINGS: ExtensionSettings = {
  includePotentialMatches: false,
  autoUpdateCatalog: false,
  enableReferralLinks: false,
  theme: 'system',
};

export type DatasetKind = 'primary' | 'potential';

const APP_ID_RE = /^[1-9]\d*$/;

export interface StoredDatasetCache {
  data: SteamToGogData;
  cachedAt: string;
  source: 'bundled' | 'remote';
}

export interface LoadedDataset {
  data: SteamToGogData;
  cachedAt: string;
  source: DataSource;
  stale: boolean;
}

export interface DataStoreDeps {
  storageGet: (keys: string[]) => Promise<Record<string, unknown>>;
  storageSet: (items: Record<string, unknown>) => Promise<void>;
  getExtensionUrl: (path: string) => string;
  fetchFn: typeof fetch;
  now: () => number;
}

const defaultDeps: DataStoreDeps = {
  storageGet,
  storageSet,
  getExtensionUrl,
  fetchFn: (input, init) => globalThis.fetch(input, init),
  now: () => Date.now(),
};

function isPlainObject(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value);
}

export function validateSteamToGogData(raw: unknown): SteamToGogData | null {
  if (!isPlainObject(raw)) {
    return null;
  }

  if (raw.version !== 1) {
    return null;
  }

  if (typeof raw.generated_at !== 'string' || Number.isNaN(Date.parse(raw.generated_at))) {
    return null;
  }

  if (!isPlainObject(raw.matches)) {
    return null;
  }

  const sanitizedMatches: Record<string, GogMatch> = {};
  for (const [appId, entry] of Object.entries(raw.matches)) {
    if (!APP_ID_RE.test(appId) || !isPlainObject(entry)) {
      return null;
    }
    if (typeof entry.gog_id !== 'string' || entry.gog_id.trim() === '') {
      return null;
    }
    if (typeof entry.url !== 'string' || !isSafeGogUrl(entry.url)) {
      return null;
    }
    sanitizedMatches[appId] = {
      gog_id: entry.gog_id,
      url: entry.url,
    };
  }

  return {
    version: 1,
    generated_at: raw.generated_at,
    matches: sanitizedMatches,
  };
}

function parseStoredCache(raw: unknown): StoredDatasetCache | null {
  if (!isPlainObject(raw)) {
    return null;
  }
  if (typeof raw.cachedAt !== 'string' || Number.isNaN(Date.parse(raw.cachedAt))) {
    return null;
  }
  if (raw.source !== 'bundled' && raw.source !== 'remote') {
    return null;
  }
  const data = validateSteamToGogData(raw.data);
  if (!data) {
    return null;
  }
  return {
    data,
    cachedAt: raw.cachedAt,
    source: raw.source,
  };
}

async function fetchValidatedDataset(url: string, fetchFn: typeof fetch): Promise<SteamToGogData | null> {
  try {
    const response = await fetchFn(url, { cache: 'no-store' });
    if (!response.ok) {
      return null;
    }
    const json: unknown = await response.json();
    return validateSteamToGogData(json);
  } catch {
    return null;
  }
}

function datasetLocations(kind: DatasetKind): {
  storageKey: string;
  remoteUrl: string;
  bundledPath: string;
} {
  if (kind === 'potential') {
    return {
      storageKey: POTENTIAL_STORAGE_KEY,
      remoteUrl: REMOTE_POTENTIAL_DATA_URL,
      bundledPath: BUNDLED_POTENTIAL_DATA_PATH,
    };
  }
  return {
    storageKey: STORAGE_KEY,
    remoteUrl: REMOTE_DATA_URL,
    bundledPath: BUNDLED_DATA_PATH,
  };
}

async function persistCache(
  storageKey: string,
  data: SteamToGogData,
  source: 'bundled' | 'remote',
  deps: DataStoreDeps,
): Promise<StoredDatasetCache> {
  const cachedAt = new Date(deps.now()).toISOString();
  const payload: StoredDatasetCache = { data, cachedAt, source };
  await deps.storageSet({ [storageKey]: payload });
  return payload;
}

function isCacheStale(cachedAt: string, nowMs: number, ttlMs: number): boolean {
  const cachedMs = Date.parse(cachedAt);
  if (Number.isNaN(cachedMs)) {
    return true;
  }
  return nowMs - cachedMs >= ttlMs;
}

function isThemePreference(value: unknown): value is ThemePreference {
  return value === 'system' || value === 'light' || value === 'dark';
}

function normalizeSettings(raw: unknown): ExtensionSettings {
  if (!isPlainObject(raw)) {
    return { ...DEFAULT_SETTINGS };
  }
  return {
    includePotentialMatches:
      typeof raw.includePotentialMatches === 'boolean'
        ? raw.includePotentialMatches
        : DEFAULT_SETTINGS.includePotentialMatches,
    autoUpdateCatalog:
      typeof raw.autoUpdateCatalog === 'boolean'
        ? raw.autoUpdateCatalog
        : DEFAULT_SETTINGS.autoUpdateCatalog,
    enableReferralLinks:
      typeof raw.enableReferralLinks === 'boolean'
        ? raw.enableReferralLinks
        : DEFAULT_SETTINGS.enableReferralLinks,
    theme: isThemePreference(raw.theme) ? raw.theme : DEFAULT_SETTINGS.theme,
  };
}

export async function getSettings(deps: DataStoreDeps = defaultDeps): Promise<ExtensionSettings> {
  const storedRaw = await deps.storageGet([SETTINGS_STORAGE_KEY]);
  return normalizeSettings(storedRaw[SETTINGS_STORAGE_KEY]);
}

export async function setSettings(
  patch: Partial<ExtensionSettings>,
  deps: DataStoreDeps = defaultDeps,
): Promise<ExtensionSettings> {
  const current = await getSettings(deps);
  const normalized = normalizeSettings({ ...current, ...patch });
  await deps.storageSet({ [SETTINGS_STORAGE_KEY]: normalized });
  return normalized;
}

export async function loadDatasetByKind(
  kind: DatasetKind,
  options: { forceRefresh?: boolean; allowAutoRefresh?: boolean; ttlMs?: number } = {},
  deps: DataStoreDeps = defaultDeps,
): Promise<LoadedDataset> {
  const ttlMs = options.ttlMs ?? DEFAULT_TTL_MS;
  const allowAutoRefresh = options.allowAutoRefresh ?? false;
  const { storageKey, remoteUrl, bundledPath } = datasetLocations(kind);
  const storedRaw = await deps.storageGet([storageKey]);
  const cached = parseStoredCache(storedRaw[storageKey]);
  const stale = cached ? isCacheStale(cached.cachedAt, deps.now(), ttlMs) : true;

  if (cached && !options.forceRefresh && (!stale || !allowAutoRefresh)) {
    return {
      data: cached.data,
      cachedAt: cached.cachedAt,
      source: 'cache',
      stale: false,
    };
  }

  if (options.forceRefresh || (allowAutoRefresh && cached && stale)) {
    const remote = await fetchValidatedDataset(remoteUrl, deps.fetchFn);
    if (remote) {
      const saved = await persistCache(storageKey, remote, 'remote', deps);
      return {
        data: saved.data,
        cachedAt: saved.cachedAt,
        source: 'remote',
        stale: false,
      };
    }
    if (cached) {
      return {
        data: cached.data,
        cachedAt: cached.cachedAt,
        source: 'cache',
        stale,
      };
    }
  }

  const bundledUrl = deps.getExtensionUrl(bundledPath);
  const bundled = await fetchValidatedDataset(bundledUrl, deps.fetchFn);
  if (bundled) {
    const saved = await persistCache(storageKey, bundled, 'bundled', deps);
    return {
      data: saved.data,
      cachedAt: saved.cachedAt,
      source: 'bundled',
      stale: false,
    };
  }

  throw new Error(`Unable to load valid ${kind} Steam-to-GOG dataset from cache, remote, or bundle.`);
}

export async function loadDataset(
  options: { forceRefresh?: boolean; allowAutoRefresh?: boolean; ttlMs?: number } = {},
  deps: DataStoreDeps = defaultDeps,
): Promise<LoadedDataset> {
  return loadDatasetByKind('primary', options, deps);
}

export async function lookupApp(
  appId: string,
  deps: DataStoreDeps = defaultDeps,
): Promise<GogMatch | null> {
  if (!APP_ID_RE.test(appId)) {
    return null;
  }
  const settings = await getSettings(deps);
  const loadOptions = { allowAutoRefresh: settings.autoUpdateCatalog };
  const { data } = await loadDataset(loadOptions, deps);
  const primaryMatch = data.matches[appId] ?? null;
  if (primaryMatch) {
    const formattedUrl = formatGogButtonUrl(primaryMatch.url, settings.enableReferralLinks);
    if (formattedUrl) {
      return { ...primaryMatch, url: formattedUrl, tier: 'primary' };
    }
  }

  if (!settings.includePotentialMatches) {
    return null;
  }

  try {
    const potential = await loadDatasetByKind('potential', loadOptions, deps);
    const potentialMatch = potential.data.matches[appId] ?? null;
    if (potentialMatch) {
      const formattedUrl = formatGogButtonUrl(potentialMatch.url, settings.enableReferralLinks);
      if (formattedUrl) {
        return { ...potentialMatch, url: formattedUrl, tier: 'potential' };
      }
    }
  } catch {
    return null;
  }
  return null;
}

function toExtensionStatus(
  loaded: LoadedDataset,
  settings: ExtensionSettings,
  potentialIndexedCount: number,
): ExtensionStatus {
  return {
    indexedCount: Object.keys(loaded.data.matches).length,
    potentialIndexedCount,
    includePotentialMatches: settings.includePotentialMatches,
    autoUpdateCatalog: settings.autoUpdateCatalog,
    enableReferralLinks: settings.enableReferralLinks,
    theme: settings.theme,
    generatedAt: loaded.data.generated_at,
    lastSyncAt: loaded.cachedAt,
    source: loaded.source,
    stale: loaded.stale,
  };
}

async function getPotentialCount(
  includePotentialMatches: boolean,
  options: { forceRefresh?: boolean; allowAutoRefresh?: boolean },
  deps: DataStoreDeps,
): Promise<number> {
  if (!includePotentialMatches) {
    return 0;
  }
  try {
    const loaded = await loadDatasetByKind('potential', options, deps);
    return Object.keys(loaded.data.matches).length;
  } catch {
    return 0;
  }
}

export async function getStatus(deps: DataStoreDeps = defaultDeps): Promise<ExtensionStatus> {
  const settings = await getSettings(deps);
  const loadOptions = { allowAutoRefresh: settings.autoUpdateCatalog };
  const [loaded, potentialCount] = await Promise.all([
    loadDataset(loadOptions, deps),
    getPotentialCount(settings.includePotentialMatches, loadOptions, deps),
  ]);
  return toExtensionStatus(loaded, settings, potentialCount);
}

export async function refreshDataset(
  deps: DataStoreDeps = defaultDeps,
): Promise<{ status: ExtensionStatus; refreshed: boolean; warning?: string }> {
  const [loaded, settings] = await Promise.all([
    loadDataset({ forceRefresh: true }, deps),
    getSettings(deps),
  ]);
  const potentialCount = await getPotentialCount(
    settings.includePotentialMatches,
    { forceRefresh: true },
    deps,
  );
  const status = toExtensionStatus(loaded, settings, potentialCount);
  if (loaded.source === 'remote') {
    return { status, refreshed: true };
  }
  return {
    status,
    refreshed: false,
    warning: 'Remote refresh failed or returned invalid data; kept fallback dataset.',
  };
}
