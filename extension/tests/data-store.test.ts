import { describe, expect, it } from 'vitest';
import {
  DEFAULT_SETTINGS,
  DEFAULT_TTL_MS,
  REMOTE_DATA_URL,
  REMOTE_POTENTIAL_DATA_URL,
  SETTINGS_STORAGE_KEY,
  ensureDatabase,
  getSettings,
  getStatus,
  lookupApp,
  refreshDataset,
  reseedFromBundle,
  setSettings,
  validateSteamToGogData,
  type DataStoreDeps,
} from '../src/data-store.ts';
import { createInMemoryIdbStore, type InMemoryIdbStore } from '../src/idb-store.ts';
import type { SteamToGogData } from '../src/types.ts';

const BUNDLED_FIXTURE: SteamToGogData = {
  version: 1,
  generated_at: '2026-12-11T12:00:00Z',
  matches: {
    '292030': {
      gog_id: '1207664643',
      url: 'https://www.gog.com/en/game/the_witcher_3_wild_hunt',
    },
  },
};

const UPDATED_BUNDLED_FIXTURE: SteamToGogData = {
  version: 1,
  generated_at: '2026-12-15T12:00:00Z',
  matches: {
    '1091500': {
      gog_id: '1423049311',
      url: 'https://www.gog.com/en/game/cyberpunk_2077',
    },
  },
};

const REMOTE_FIXTURE: SteamToGogData = {
  version: 1,
  generated_at: '2026-12-12T00:00:00Z',
  matches: {
    '292030': {
      gog_id: '1207664643',
      url: 'https://www.gog.com/en/game/the_witcher_3_wild_hunt',
    },
    '1091500': {
      gog_id: '1423049311',
      url: 'https://www.gog.com/en/game/cyberpunk_2077',
    },
  },
};

const POTENTIAL_FIXTURE: SteamToGogData = {
  version: 1,
  generated_at: '2026-12-11T12:00:00Z',
  matches: {
    '555555': {
      gog_id: '999000',
      url: 'https://www.gog.com/en/game/potential_match_game',
    },
  },
};

function createTestDeps(options: {
  initialStorage?: Record<string, unknown>;
  idbStore?: InMemoryIdbStore;
  extensionVersion?: string;
  nowMs?: number;
  hasRemotePermission?: boolean;
  remoteResponse?: () => Promise<Response>;
  bundledResponse?: () => Promise<Response>;
  potentialRemoteResponse?: () => Promise<Response>;
  potentialBundledResponse?: () => Promise<Response>;
} = {}): {
  deps: DataStoreDeps;
  store: Record<string, unknown>;
  idbStore: InMemoryIdbStore;
} {
  const store: Record<string, unknown> = { ...(options.initialStorage ?? {}) };
  const idbStore = options.idbStore ?? createInMemoryIdbStore();
  const nowMs = options.nowMs ?? Date.parse('2026-12-11T13:00:00Z');
  const extensionVersion = options.extensionVersion ?? '0.1.0';
  const hasRemotePermission = options.hasRemotePermission ?? true;

  const deps: DataStoreDeps = {
    async storageGet(keys) {
      const result: Record<string, unknown> = {};
      for (const key of keys) {
        if (key in store) {
          result[key] = store[key];
        }
      }
      return result;
    },
    async storageSet(items) {
      Object.assign(store, items);
    },
    getExtensionUrl(path) {
      return `chrome-extension://test-id/${path}`;
    },
    getExtensionVersion() {
      return extensionVersion;
    },
    async hasRemotePermission() {
      return hasRemotePermission;
    },
    async fetchFn(input) {
      const url = typeof input === 'string' ? input : input.toString();
      if (url === REMOTE_DATA_URL) {
        if (options.remoteResponse) {
          return options.remoteResponse();
        }
        return new Response(JSON.stringify(REMOTE_FIXTURE), { status: 200 });
      }
      if (url === REMOTE_POTENTIAL_DATA_URL) {
        if (options.potentialRemoteResponse) {
          return options.potentialRemoteResponse();
        }
        return new Response(JSON.stringify(POTENTIAL_FIXTURE), { status: 200 });
      }
      if (url.endsWith('data/steam_to_gog.json')) {
        if (options.bundledResponse) {
          return options.bundledResponse();
        }
        return new Response(JSON.stringify(BUNDLED_FIXTURE), { status: 200 });
      }
      if (url.endsWith('data/steam_to_gog_potential.json')) {
        if (options.potentialBundledResponse) {
          return options.potentialBundledResponse();
        }
        return new Response(JSON.stringify(POTENTIAL_FIXTURE), { status: 200 });
      }
      return new Response('Not found', { status: 404 });
    },
    now: () => nowMs,
    idbStore,
  };

  return { deps, store, idbStore };
}

describe('validateSteamToGogData', () => {
  it('accepts valid contract data and rejects malformed or unsafe entries', () => {
    expect(validateSteamToGogData(BUNDLED_FIXTURE)).toEqual(BUNDLED_FIXTURE);
    expect(validateSteamToGogData(null)).toBeNull();
    expect(validateSteamToGogData({ ...BUNDLED_FIXTURE, version: 2 })).toBeNull();
    expect(
      validateSteamToGogData({
        ...BUNDLED_FIXTURE,
        matches: {
          '292030': { gog_id: '123', url: 'http://www.gog.com/game/bad' },
        },
      }),
    ).toBeNull();
    expect(
      validateSteamToGogData({
        ...BUNDLED_FIXTURE,
        matches: {
          not_an_id: { gog_id: '123', url: 'https://www.gog.com/game/bad' },
        },
      }),
    ).toBeNull();
  });
});

describe('data-store (IndexedDB)', () => {
  it('populates IndexedDB from bundled files on initial load and serves O(1) lookups', async () => {
    const { deps, idbStore } = createTestDeps();
    const ensured = await ensureDatabase({}, deps);

    expect(ensured.source).toBe('bundled');
    expect(ensured.meta.primaryCount).toBe(1);
    expect(ensured.meta.potentialCount).toBe(1);
    expect(idbStore.getReplaceCount()).toBe(1);

    const match = await lookupApp('292030', deps);
    expect(match).toEqual({ ...BUNDLED_FIXTURE.matches['292030'], tier: 'primary' });
  });

  it('replaces the entire IndexedDB when extension version changes (new local files)', async () => {
    const sharedIdb = createInMemoryIdbStore();
    const { deps: v1Deps } = createTestDeps({ idbStore: sharedIdb, extensionVersion: '0.1.0' });

    expect((await lookupApp('292030', v1Deps))?.gog_id).toBe('1207664643');
    expect(await lookupApp('1091500', v1Deps)).toBeNull();

    const { deps: v2Deps } = createTestDeps({
      idbStore: sharedIdb,
      extensionVersion: '0.2.0',
      bundledResponse: async () => new Response(JSON.stringify(UPDATED_BUNDLED_FIXTURE), { status: 200 }),
    });

    // Old entry from 0.1.0 is completely gone; new entry from 0.2.0 is active.
    expect(await lookupApp('292030', v2Deps)).toBeNull();
    expect((await lookupApp('1091500', v2Deps))?.gog_id).toBe('1423049311');
    expect((await sharedIdb.getMeta())?.extensionVersion).toBe('0.2.0');
  });

  it('ignores potential matches by default and resolves them when opted in', async () => {
    const { deps, store } = createTestDeps();

    expect(await lookupApp('555555', deps)).toBeNull();
    const statusOff = await getStatus(deps);
    expect(statusOff.includePotentialMatches).toBe(false);
    expect(statusOff.autoUpdateCatalog).toBe(false);
    expect(statusOff.enableReferralLinks).toBe(false);
    expect(statusOff.theme).toBe('system');
    expect(statusOff.gogLanguage).toBe('en');
    expect(statusOff.potentialIndexedCount).toBe(0);

    await setSettings({ includePotentialMatches: true }, deps);
    expect(store[SETTINGS_STORAGE_KEY]).toEqual({
      ...DEFAULT_SETTINGS,
      includePotentialMatches: true,
    });

    const potentialMatch = await lookupApp('555555', deps);
    expect(potentialMatch).toEqual({ ...POTENTIAL_FIXTURE.matches['555555'], tier: 'potential' });

    const statusOn = await getStatus(deps);
    expect(statusOn.includePotentialMatches).toBe(true);
    expect(statusOn.potentialIndexedCount).toBe(1);
  });

  it('appends referral parameters to lookupApp URLs only when enableReferralLinks is enabled', async () => {
    const { deps } = createTestDeps();

    const plainPrimary = await lookupApp('292030', deps);
    expect(plainPrimary?.url).toBe('https://www.gog.com/en/game/the_witcher_3_wild_hunt');

    await setSettings({ enableReferralLinks: true, includePotentialMatches: true }, deps);

    const taggedPrimary = await lookupApp('292030', deps);
    expect(taggedPrimary?.url).toBe(
      'https://www.gog.com/en/game/the_witcher_3_wild_hunt?utm_source=gof-good-old-finder-extension&utm_medium=referral',
    );

    const taggedPotential = await lookupApp('555555', deps);
    expect(taggedPotential?.url).toBe(
      'https://www.gog.com/en/game/potential_match_game?utm_source=gof-good-old-finder-extension&utm_medium=referral',
    );
  });

  it('rewrites lookupApp GOG URLs using the configured gogLanguage for primary and potential matches', async () => {
    const { deps } = createTestDeps();

    await setSettings({ gogLanguage: 'de', includePotentialMatches: true }, deps);

    const germanPrimary = await lookupApp('292030', deps);
    expect(germanPrimary?.url).toBe('https://www.gog.com/de/game/the_witcher_3_wild_hunt');

    const germanPotential = await lookupApp('555555', deps);
    expect(germanPotential?.url).toBe('https://www.gog.com/de/game/potential_match_game');

    await setSettings({ gogLanguage: 'fr', enableReferralLinks: true }, deps);

    const frenchTagged = await lookupApp('292030', deps);
    expect(frenchTagged?.url).toBe(
      'https://www.gog.com/fr/game/the_witcher_3_wild_hunt?utm_source=gof-good-old-finder-extension&utm_medium=referral',
    );

    const status = await getStatus(deps);
    expect(status.gogLanguage).toBe('fr');
  });

  it('falls back to en when stored settings omit or contain an invalid gogLanguage', async () => {
    const { deps } = createTestDeps({
      initialStorage: {
        [SETTINGS_STORAGE_KEY]: {
          includePotentialMatches: false,
          autoUpdateCatalog: false,
          enableReferralLinks: false,
          theme: 'dark',
          gogLanguage: 'unsupported',
        },
      },
    });

    const settings = await getSettings(deps);
    expect(settings.gogLanguage).toBe('en');
    expect(settings.theme).toBe('dark');
  });

  it('merges partial settings patches without clobbering other preferences', async () => {
    const { deps } = createTestDeps();
    await setSettings({ autoUpdateCatalog: true, enableReferralLinks: true }, deps);
    await setSettings({ theme: 'high-contrast', gogLanguage: 'es' }, deps);

    expect(await getSettings(deps)).toEqual({
      includePotentialMatches: false,
      autoUpdateCatalog: true,
      enableReferralLinks: true,
      theme: 'high-contrast',
      gogLanguage: 'es',
    });
  });

  it('keeps expired IndexedDB offline by default when autoUpdateCatalog is disabled', async () => {
    const sharedIdb = createInMemoryIdbStore();
    const seedTime = Date.parse('2026-12-11T12:00:00Z');
    const { deps: seedDeps } = createTestDeps({ idbStore: sharedIdb, nowMs: seedTime });
    await reseedFromBundle(seedDeps);

    const expiredNow = seedTime + DEFAULT_TTL_MS + 60_000;
    const { deps } = createTestDeps({
      idbStore: sharedIdb,
      nowMs: expiredNow,
      remoteResponse: async () => {
        throw new Error('Should not hit network when autoUpdateCatalog is off');
      },
    });

    const status = await getStatus(deps);
    expect(status.source).toBe('bundled');
    expect(status.autoUpdateCatalog).toBe(false);
    expect(status.indexedCount).toBe(1);
    expect((await lookupApp('292030', deps))?.gog_id).toBe('1207664643');
  });

  it('replaces IndexedDB from remote when autoUpdateCatalog is opted in and TTL expires', async () => {
    const sharedIdb = createInMemoryIdbStore();
    const seedTime = Date.parse('2026-12-11T12:00:00Z');
    const { deps: seedDeps } = createTestDeps({ idbStore: sharedIdb, nowMs: seedTime });
    await reseedFromBundle(seedDeps);

    const expiredNow = seedTime + DEFAULT_TTL_MS + 60_000;
    const { deps } = createTestDeps({
      idbStore: sharedIdb,
      nowMs: expiredNow,
      initialStorage: {
        [SETTINGS_STORAGE_KEY]: {
          ...DEFAULT_SETTINGS,
          autoUpdateCatalog: true,
        },
      },
    });

    const status = await getStatus(deps);
    expect(status.source).toBe('remote');
    expect(status.indexedCount).toBe(2);
    expect((await lookupApp('1091500', deps))?.gog_id).toBe('1423049311');
  });

  it('always deletes IndexedDB on refreshDataset and restores bundled local files if remote fails', async () => {
    const sharedIdb = createInMemoryIdbStore();
    const { deps: okDeps } = createTestDeps({ idbStore: sharedIdb });

    // 1. Successful remote refresh deletes old DB and populates remote entries.
    const okResult = await refreshDataset(okDeps);
    expect(okResult.refreshed).toBe(true);
    expect(okResult.status.source).toBe('remote');
    expect(okResult.status.indexedCount).toBe(2);
    expect((await lookupApp('1091500', okDeps))?.gog_id).toBe('1423049311');
    const deletesBeforeFail = sharedIdb.getDeleteCount();

    // 2. Failing remote refresh deletes remote DB and cleanly repopulates from bundled local files.
    const { deps: failingDeps } = createTestDeps({
      idbStore: sharedIdb,
      remoteResponse: async () => new Response('Server error', { status: 500 }),
    });
    const failResult = await refreshDataset(failingDeps);
    expect(failResult.refreshed).toBe(false);
    expect(failResult.warning).toBeDefined();
    expect(failResult.status.source).toBe('bundled');
    expect(failResult.status.indexedCount).toBe(1);
    expect(sharedIdb.getDeleteCount()).toBeGreaterThan(deletesBeforeFail);

    // Remote-only entry is gone, bundled entry works cleanly (database is intact, not broken).
    expect(await lookupApp('1091500', failingDeps)).toBeNull();
    expect((await lookupApp('292030', failingDeps))?.gog_id).toBe('1207664643');
  });

  it('points remote catalog URLs to jsDelivr @main CDN endpoints', () => {
    expect(REMOTE_DATA_URL).toBe(
      'https://cdn.jsdelivr.net/gh/azocloud/good-old-finder@main/data/steam_to_gog.json',
    );
    expect(REMOTE_POTENTIAL_DATA_URL).toBe(
      'https://cdn.jsdelivr.net/gh/azocloud/good-old-finder@main/data/steam_to_gog_potential.json',
    );
  });

  it('skips remote auto-refresh, disables stale autoUpdateCatalog, and preserves IndexedDB when jsDelivr permission is missing', async () => {
    const sharedIdb = createInMemoryIdbStore();
    const seedTime = Date.parse('2026-12-11T12:00:00Z');
    const { deps: seedDeps } = createTestDeps({ idbStore: sharedIdb, nowMs: seedTime });
    await reseedFromBundle(seedDeps);

    const expiredNow = seedTime + DEFAULT_TTL_MS + 60_000;
    const { deps, store } = createTestDeps({
      idbStore: sharedIdb,
      nowMs: expiredNow,
      hasRemotePermission: false,
      initialStorage: {
        [SETTINGS_STORAGE_KEY]: {
          ...DEFAULT_SETTINGS,
          autoUpdateCatalog: true,
        },
      },
      remoteResponse: async () => {
        throw new Error('Should not hit network when jsDelivr optional permission is not granted');
      },
    });

    // ensureDatabase never hits remote without permission even when allowAutoRefresh is true.
    const ensured = await ensureDatabase({ allowAutoRefresh: true }, deps);
    expect(ensured.source).toBe('bundled');

    // getStatus reconciles autoUpdateCatalog back to false when permission was revoked.
    const status = await getStatus(deps);
    expect(status.autoUpdateCatalog).toBe(false);
    expect((store[SETTINGS_STORAGE_KEY] as { autoUpdateCatalog: boolean }).autoUpdateCatalog).toBe(
      false,
    );

    // refreshDataset preserves existing IndexedDB and returns a permission warning.
    const deletesBefore = sharedIdb.getDeleteCount();
    const refreshResult = await refreshDataset(deps);
    expect(refreshResult.refreshed).toBe(false);
    expect(refreshResult.warning).toContain('jsDelivr CDN');
    expect(sharedIdb.getDeleteCount()).toBe(deletesBefore);
  });
});
