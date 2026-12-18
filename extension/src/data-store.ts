import {
  getExtensionUrl,
  getExtensionVersion,
  hasRemoteCatalogPermission,
  storageGet,
  storageSet,
} from './browser-api.ts';
import { t } from './i18n.ts';
import {
  createIndexedDbStore,
  type DatasetMeta,
  type IdbDatasetStore,
} from './idb-store.ts';
import { formatGogButtonUrl, isGogLanguage, isSafeGogUrl } from './steam-parser.ts';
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
export const SETTINGS_STORAGE_KEY = 'gof_settings';
export const PENDING_PERMISSION_ACTION_KEY = 'gof_pending_permission_action';
export const PENDING_PERMISSION_TTL_MS = 5 * 60 * 1000;
export const DEFAULT_TTL_MS = 24 * 60 * 60 * 1000;

export type PendingPermissionAction = 'refresh' | 'enable_auto_update';

export const DEFAULT_SETTINGS: ExtensionSettings = {
  includePotentialMatches: false,
  autoUpdateCatalog: false,
  enableReferralLinks: false,
  theme: 'system',
  gogLanguage: 'en',
};

const APP_ID_RE = /^[1-9]\d*$/;

export interface EnsuredDatabase {
  meta: DatasetMeta;
  source: DataSource;
  stale: boolean;
}

export interface DataStoreDeps {
  storageGet: (keys: string[]) => Promise<Record<string, unknown>>;
  storageSet: (items: Record<string, unknown>) => Promise<void>;
  getExtensionUrl: (path: string) => string;
  getExtensionVersion: () => string;
  hasRemotePermission: () => Promise<boolean>;
  fetchFn: typeof fetch;
  now: () => number;
  idbStore: IdbDatasetStore;
}

const defaultIdbStore = createIndexedDbStore();

const defaultDeps: DataStoreDeps = {
  storageGet,
  storageSet,
  getExtensionUrl,
  getExtensionVersion,
  hasRemotePermission: hasRemoteCatalogPermission,
  fetchFn: (input, init) => globalThis.fetch(input, init),
  now: () => Date.now(),
  idbStore: defaultIdbStore,
};

let pendingWrite: Promise<DatasetMeta> | null = null;

function isPlainObject(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value);
}

function isThemePreference(value: unknown): value is ThemePreference {
  return value === 'system' || value === 'light' || value === 'dark' || value === 'high-contrast';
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
    gogLanguage: isGogLanguage(raw.gogLanguage) ? raw.gogLanguage : DEFAULT_SETTINGS.gogLanguage,
  };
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

async function fetchValidatedDataset(
  url: string,
  fetchFn: typeof fetch,
): Promise<SteamToGogData | null> {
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

async function loadBundledDatasets(
  deps: DataStoreDeps,
): Promise<{ primary: SteamToGogData; potential: SteamToGogData | null }> {
  const [primary, potential] = await Promise.all([
    fetchValidatedDataset(deps.getExtensionUrl(BUNDLED_DATA_PATH), deps.fetchFn),
    fetchValidatedDataset(deps.getExtensionUrl(BUNDLED_POTENTIAL_DATA_PATH), deps.fetchFn),
  ]);
  if (!primary) {
    throw new Error('Unable to load valid bundled primary Steam-to-GOG dataset.');
  }
  return { primary, potential };
}

function isCacheStale(cachedAt: string, nowMs: number, ttlMs: number): boolean {
  const cachedMs = Date.parse(cachedAt);
  if (Number.isNaN(cachedMs)) {
    return true;
  }
  return nowMs - cachedMs >= ttlMs;
}

async function serializeWrite(task: () => Promise<DatasetMeta>): Promise<DatasetMeta> {
  while (pendingWrite !== null) {
    try {
      await pendingWrite;
    } catch {
      // Previous write failed; proceed with our write attempt.
    }
  }
  const run = task();
  pendingWrite = run;
  try {
    return await run;
  } finally {
    if (pendingWrite === run) {
      pendingWrite = null;
    }
  }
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

export async function setPendingPermissionAction(
  action: PendingPermissionAction,
  deps: DataStoreDeps = defaultDeps,
): Promise<void> {
  await deps.storageSet({
    [PENDING_PERMISSION_ACTION_KEY]: {
      action,
      createdAt: deps.now(),
    },
  });
}

export async function clearPendingPermissionAction(
  deps: DataStoreDeps = defaultDeps,
): Promise<void> {
  await deps.storageSet({ [PENDING_PERMISSION_ACTION_KEY]: null });
}

export async function consumePendingPermissionAction(
  deps: DataStoreDeps = defaultDeps,
): Promise<PendingPermissionAction | null> {
  const storedRaw = await deps.storageGet([PENDING_PERMISSION_ACTION_KEY]);
  const entry = storedRaw[PENDING_PERMISSION_ACTION_KEY];
  if (!isPlainObject(entry)) {
    return null;
  }
  await clearPendingPermissionAction(deps);
  const action = entry.action;
  const createdAt = entry.createdAt;
  if (
    (action !== 'refresh' && action !== 'enable_auto_update') ||
    typeof createdAt !== 'number'
  ) {
    return null;
  }
  if (deps.now() - createdAt > PENDING_PERMISSION_TTL_MS) {
    return null;
  }
  return action;
}

export async function reseedFromBundle(deps: DataStoreDeps = defaultDeps): Promise<DatasetMeta> {
  return serializeWrite(async () => {
    const { primary, potential } = await loadBundledDatasets(deps);
    return deps.idbStore.replaceDatabase(primary, potential, {
      extensionVersion: deps.getExtensionVersion(),
      cachedAt: new Date(deps.now()).toISOString(),
      source: 'bundled',
    });
  });
}

export async function ensureDatabase(
  options: { allowAutoRefresh?: boolean; ttlMs?: number } = {},
  deps: DataStoreDeps = defaultDeps,
): Promise<EnsuredDatabase> {
  const ttlMs = options.ttlMs ?? DEFAULT_TTL_MS;
  const allowAutoRefresh = options.allowAutoRefresh ?? false;
  const currentVersion = deps.getExtensionVersion();
  const meta = await deps.idbStore.getMeta();

  if (!meta || meta.extensionVersion !== currentVersion) {
    const seededMeta = await reseedFromBundle(deps);
    return {
      meta: seededMeta,
      source: 'bundled',
      stale: false,
    };
  }

  const stale = isCacheStale(meta.cachedAt, deps.now(), ttlMs);
  if (!allowAutoRefresh || !stale) {
    return {
      meta,
      source: meta.source === 'bundled' ? 'bundled' : 'cache',
      stale: false,
    };
  }

  if (!(await deps.hasRemotePermission())) {
    return {
      meta,
      source: meta.source === 'bundled' ? 'bundled' : 'cache',
      stale: false,
    };
  }

  const [remotePrimary, remotePotential] = await Promise.all([
    fetchValidatedDataset(REMOTE_DATA_URL, deps.fetchFn),
    fetchValidatedDataset(REMOTE_POTENTIAL_DATA_URL, deps.fetchFn),
  ]);

  if (remotePrimary) {
    const fallbackPotential =
      remotePotential ??
      (await fetchValidatedDataset(deps.getExtensionUrl(BUNDLED_POTENTIAL_DATA_PATH), deps.fetchFn));
    const nextMeta = await serializeWrite(() =>
      deps.idbStore.replaceDatabase(remotePrimary, fallbackPotential, {
        extensionVersion: currentVersion,
        cachedAt: new Date(deps.now()).toISOString(),
        source: 'remote',
      }),
    );
    return {
      meta: nextMeta,
      source: 'remote',
      stale: false,
    };
  }

  return {
    meta,
    source: 'cache',
    stale: true,
  };
}

export async function lookupApp(
  appId: string,
  deps: DataStoreDeps = defaultDeps,
): Promise<GogMatch | null> {
  if (!APP_ID_RE.test(appId)) {
    return null;
  }

  const settings = await getSettings(deps);
  await ensureDatabase({ allowAutoRefresh: settings.autoUpdateCatalog }, deps);

  const primaryMatch = await deps.idbStore.getMatch('primary', appId);
  if (primaryMatch) {
    const formattedUrl = formatGogButtonUrl(
      primaryMatch.url,
      settings.enableReferralLinks,
      settings.gogLanguage,
    );
    if (formattedUrl) {
      return { ...primaryMatch, url: formattedUrl, tier: 'primary' };
    }
  }

  if (!settings.includePotentialMatches) {
    return null;
  }

  const potentialMatch = await deps.idbStore.getMatch('potential', appId);
  if (potentialMatch) {
    const formattedUrl = formatGogButtonUrl(
      potentialMatch.url,
      settings.enableReferralLinks,
      settings.gogLanguage,
    );
    if (formattedUrl) {
      return { ...potentialMatch, url: formattedUrl, tier: 'potential' };
    }
  }

  return null;
}

function toExtensionStatus(
  ensured: EnsuredDatabase,
  settings: ExtensionSettings,
): ExtensionStatus {
  return {
    indexedCount: ensured.meta.primaryCount,
    potentialIndexedCount: settings.includePotentialMatches ? ensured.meta.potentialCount : 0,
    includePotentialMatches: settings.includePotentialMatches,
    autoUpdateCatalog: settings.autoUpdateCatalog,
    enableReferralLinks: settings.enableReferralLinks,
    theme: settings.theme,
    gogLanguage: settings.gogLanguage,
    generatedAt: ensured.meta.generatedAt,
    lastSyncAt: ensured.meta.cachedAt,
    source: ensured.source,
    stale: ensured.stale,
  };
}

export async function getStatus(deps: DataStoreDeps = defaultDeps): Promise<ExtensionStatus> {
  let settings = await getSettings(deps);
  if (settings.autoUpdateCatalog && !(await deps.hasRemotePermission())) {
    settings = await setSettings({ autoUpdateCatalog: false }, deps);
  }
  const ensured = await ensureDatabase({ allowAutoRefresh: settings.autoUpdateCatalog }, deps);
  return toExtensionStatus(ensured, settings);
}

export async function refreshDataset(
  deps: DataStoreDeps = defaultDeps,
): Promise<{ status: ExtensionStatus; refreshed: boolean; warning?: string }> {
  let settings = await getSettings(deps);
  if (!(await deps.hasRemotePermission())) {
    if (settings.autoUpdateCatalog) {
      settings = await setSettings({ autoUpdateCatalog: false }, deps);
    }
    const ensured = await ensureDatabase({ allowAutoRefresh: false }, deps);
    return {
      status: toExtensionStatus(ensured, settings),
      refreshed: false,
      warning: t(
        'warningRemotePermissionMissing',
        'Permission for jsDelivr CDN is required to fetch remote catalog updates.',
      ),
    };
  }

  const currentVersion = deps.getExtensionVersion();

  let refreshed = false;
  const meta = await serializeWrite(async () => {
    // Always delete the existing IndexedDB before repopulating.
    await deps.idbStore.deleteDatabase();

    const [remotePrimary, remotePotential] = await Promise.all([
      fetchValidatedDataset(REMOTE_DATA_URL, deps.fetchFn),
      fetchValidatedDataset(REMOTE_POTENTIAL_DATA_URL, deps.fetchFn),
    ]);

    if (remotePrimary) {
      refreshed = true;
      const potential =
        remotePotential ??
        (await fetchValidatedDataset(
          deps.getExtensionUrl(BUNDLED_POTENTIAL_DATA_PATH),
          deps.fetchFn,
        ));
      return deps.idbStore.replaceDatabase(remotePrimary, potential, {
        extensionVersion: currentVersion,
        cachedAt: new Date(deps.now()).toISOString(),
        source: 'remote',
      });
    }

    // Remote failed: repopulate cleanly from bundled local files so IndexedDB never breaks.
    const { primary, potential } = await loadBundledDatasets(deps);
    return deps.idbStore.replaceDatabase(primary, potential, {
      extensionVersion: currentVersion,
      cachedAt: new Date(deps.now()).toISOString(),
      source: 'bundled',
    });
  });

  const ensured: EnsuredDatabase = {
    meta,
    source: refreshed ? 'remote' : 'bundled',
    stale: false,
  };
  const status = toExtensionStatus(ensured, settings);

  if (refreshed) {
    return { status, refreshed: true };
  }
  return {
    status,
    refreshed: false,
    warning: t(
      'warningRemoteRefreshFailed',
      'Remote refresh failed or returned invalid data; reloaded bundled local dataset.',
    ),
  };
}
