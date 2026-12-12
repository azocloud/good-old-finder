import { describe, expect, it } from 'vitest';
import {
  DEFAULT_SETTINGS,
  DEFAULT_TTL_MS,
  REMOTE_DATA_URL,
  REMOTE_POTENTIAL_DATA_URL,
  SETTINGS_STORAGE_KEY,
  STORAGE_KEY,
  getSettings,
  getStatus,
  loadDataset,
  lookupApp,
  refreshDataset,
  setSettings,
  validateSteamToGogData,
  type DataStoreDeps,
} from '../src/data-store.ts';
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
  nowMs?: number;
  remoteResponse?: () => Promise<Response>;
  bundledResponse?: () => Promise<Response>;
  potentialRemoteResponse?: () => Promise<Response>;
  potentialBundledResponse?: () => Promise<Response>;
} = {}): { deps: DataStoreDeps; store: Record<string, unknown> } {
  const store: Record<string, unknown> = { ...(options.initialStorage ?? {}) };
  const nowMs = options.nowMs ?? Date.parse('2026-12-11T13:00:00Z');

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
  };

  return { deps, store };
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

describe('data-store', () => {
  it('falls back to bundled JSON on empty storage and caches it', async () => {
    const { deps, store } = createTestDeps();
    const loaded = await loadDataset({}, deps);

    expect(loaded.source).toBe('bundled');
    expect(loaded.data).toEqual(BUNDLED_FIXTURE);
    expect(store[STORAGE_KEY]).toBeDefined();

    const match = await lookupApp('292030', deps);
    expect(match).toEqual({ ...BUNDLED_FIXTURE.matches['292030'], tier: 'primary' });
  });

  it('ignores potential matches by default and resolves them when opted in', async () => {
    const { deps, store } = createTestDeps({
      potentialBundledResponse: async () =>
        new Response(JSON.stringify(POTENTIAL_FIXTURE), { status: 200 }),
    });

    expect(await lookupApp('555555', deps)).toBeNull();
    const statusOff = await getStatus(deps);
    expect(statusOff.includePotentialMatches).toBe(false);
    expect(statusOff.autoUpdateCatalog).toBe(false);
    expect(statusOff.enableReferralLinks).toBe(false);
    expect(statusOff.theme).toBe('system');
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
    const { deps } = createTestDeps({
      potentialBundledResponse: async () =>
        new Response(JSON.stringify(POTENTIAL_FIXTURE), { status: 200 }),
    });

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

  it('merges partial settings patches without clobbering other preferences', async () => {
    const { deps } = createTestDeps();
    await setSettings({ autoUpdateCatalog: true, enableReferralLinks: true }, deps);
    await setSettings({ theme: 'dark' }, deps);

    expect(await getSettings(deps)).toEqual({
      includePotentialMatches: false,
      autoUpdateCatalog: true,
      enableReferralLinks: true,
      theme: 'dark',
    });
  });

  it('keeps expired local cache offline by default when autoUpdateCatalog is disabled', async () => {
    const nowMs = Date.parse('2026-12-13T12:00:00Z');
    const expiredCachedAt = new Date(nowMs - DEFAULT_TTL_MS - 60_000).toISOString();
    const { deps } = createTestDeps({
      nowMs,
      initialStorage: {
        [STORAGE_KEY]: {
          data: BUNDLED_FIXTURE,
          cachedAt: expiredCachedAt,
          source: 'bundled',
        },
      },
      remoteResponse: async () => {
        throw new Error('Should not hit network when autoUpdateCatalog is off');
      },
    });

    const status = await getStatus(deps);
    expect(status.source).toBe('cache');
    expect(status.autoUpdateCatalog).toBe(false);
    expect(status.indexedCount).toBe(1);

    const match = await lookupApp('292030', deps);
    expect(match?.gog_id).toBe('1207664643');
  });

  it('refreshes from remote when autoUpdateCatalog is opted in and TTL expires, and falls back on errors', async () => {
    const nowMs = Date.parse('2026-12-13T12:00:00Z');
    const expiredCachedAt = new Date(nowMs - DEFAULT_TTL_MS - 60_000).toISOString();

    const { deps: okDeps } = createTestDeps({
      nowMs,
      initialStorage: {
        [STORAGE_KEY]: {
          data: BUNDLED_FIXTURE,
          cachedAt: expiredCachedAt,
          source: 'bundled',
        },
        [SETTINGS_STORAGE_KEY]: {
          ...DEFAULT_SETTINGS,
          autoUpdateCatalog: true,
        },
      },
    });
    const refreshedStatus = await getStatus(okDeps);
    expect(refreshedStatus.source).toBe('remote');
    expect(refreshedStatus.indexedCount).toBe(2);

    const { deps: manualDeps } = createTestDeps({
      nowMs,
      initialStorage: {
        [STORAGE_KEY]: {
          data: BUNDLED_FIXTURE,
          cachedAt: expiredCachedAt,
          source: 'bundled',
        },
      },
    });
    const manualRefresh = await refreshDataset(manualDeps);
    expect(manualRefresh.refreshed).toBe(true);
    expect(manualRefresh.status.indexedCount).toBe(2);

    const { deps: failingDeps } = createTestDeps({
      nowMs,
      initialStorage: {
        [STORAGE_KEY]: {
          data: BUNDLED_FIXTURE,
          cachedAt: expiredCachedAt,
          source: 'bundled',
        },
      },
      remoteResponse: async () => new Response('Server error', { status: 500 }),
    });
    const result = await refreshDataset(failingDeps);
    expect(result.refreshed).toBe(false);
    expect(result.status.indexedCount).toBe(1);
    expect(result.warning).toBeDefined();
  });

  it('points remote catalog URLs to jsDelivr @main CDN endpoints', () => {
    expect(REMOTE_DATA_URL).toBe(
      'https://cdn.jsdelivr.net/gh/azocloud/good-old-finder@main/data/steam_to_gog.json',
    );
    expect(REMOTE_POTENTIAL_DATA_URL).toBe(
      'https://cdn.jsdelivr.net/gh/azocloud/good-old-finder@main/data/steam_to_gog_potential.json',
    );
  });
});
