import { getExtensionUrl, storageGet, storageSet } from './browser-api.ts';
import { isSafeGogUrl } from './steam-parser.ts';
import type { DataSource, ExtensionStatus, GogMatch, SteamToGogData } from './types.ts';

export const REMOTE_DATA_URL =
  'https://raw.githubusercontent.com/azocloud/good-old-finder/main/data/steam_to_gog.json';
export const BUNDLED_DATA_PATH = 'data/steam_to_gog.json';
export const STORAGE_KEY = 'gof_dataset_cache';
export const DEFAULT_TTL_MS = 24 * 60 * 60 * 1000;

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

async function persistCache(
  data: SteamToGogData,
  source: 'bundled' | 'remote',
  deps: DataStoreDeps,
): Promise<StoredDatasetCache> {
  const cachedAt = new Date(deps.now()).toISOString();
  const payload: StoredDatasetCache = { data, cachedAt, source };
  await deps.storageSet({ [STORAGE_KEY]: payload });
  return payload;
}

function isCacheStale(cachedAt: string, nowMs: number, ttlMs: number): boolean {
  const cachedMs = Date.parse(cachedAt);
  if (Number.isNaN(cachedMs)) {
    return true;
  }
  return nowMs - cachedMs >= ttlMs;
}

export async function loadDataset(
  options: { forceRefresh?: boolean; ttlMs?: number } = {},
  deps: DataStoreDeps = defaultDeps,
): Promise<LoadedDataset> {
  const ttlMs = options.ttlMs ?? DEFAULT_TTL_MS;
  const storedRaw = await deps.storageGet([STORAGE_KEY]);
  const cached = parseStoredCache(storedRaw[STORAGE_KEY]);
  const stale = cached ? isCacheStale(cached.cachedAt, deps.now(), ttlMs) : true;

  if (cached && !options.forceRefresh && !stale) {
    return {
      data: cached.data,
      cachedAt: cached.cachedAt,
      source: 'cache',
      stale: false,
    };
  }

  if (options.forceRefresh || (cached && stale)) {
    const remote = await fetchValidatedDataset(REMOTE_DATA_URL, deps.fetchFn);
    if (remote) {
      const saved = await persistCache(remote, 'remote', deps);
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

  const bundledUrl = deps.getExtensionUrl(BUNDLED_DATA_PATH);
  const bundled = await fetchValidatedDataset(bundledUrl, deps.fetchFn);
  if (bundled) {
    const saved = await persistCache(bundled, 'bundled', deps);
    return {
      data: saved.data,
      cachedAt: saved.cachedAt,
      source: 'bundled',
      stale: false,
    };
  }

  throw new Error('Unable to load valid Steam-to-GOG dataset from cache, remote, or bundle.');
}

export async function lookupApp(
  appId: string,
  deps: DataStoreDeps = defaultDeps,
): Promise<GogMatch | null> {
  if (!APP_ID_RE.test(appId)) {
    return null;
  }
  const { data } = await loadDataset({}, deps);
  const match = data.matches[appId] ?? null;
  if (!match || !isSafeGogUrl(match.url)) {
    return null;
  }
  return match;
}

function toExtensionStatus(loaded: LoadedDataset): ExtensionStatus {
  return {
    indexedCount: Object.keys(loaded.data.matches).length,
    generatedAt: loaded.data.generated_at,
    lastSyncAt: loaded.cachedAt,
    source: loaded.source,
    stale: loaded.stale,
  };
}

export async function getStatus(deps: DataStoreDeps = defaultDeps): Promise<ExtensionStatus> {
  const loaded = await loadDataset({}, deps);
  return toExtensionStatus(loaded);
}

export async function refreshDataset(
  deps: DataStoreDeps = defaultDeps,
): Promise<{ status: ExtensionStatus; refreshed: boolean; warning?: string }> {
  const loaded = await loadDataset({ forceRefresh: true }, deps);
  const status = toExtensionStatus(loaded);
  if (loaded.source === 'remote') {
    return { status, refreshed: true };
  }
  return {
    status,
    refreshed: false,
    warning: 'Remote refresh failed or returned invalid data; kept fallback dataset.',
  };
}
