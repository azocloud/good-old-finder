import type { GogMatch, SteamToGogData } from './types.ts';

export const IDB_NAME = 'gof_steam_to_gog_db';
export const IDB_VERSION = 1;

const PRIMARY_STORE = 'primary_matches';
const POTENTIAL_STORE = 'potential_matches';
const META_STORE = 'meta';
const META_KEY = 'dataset_meta';

export type MatchStoreKind = 'primary' | 'potential';

export interface DatasetMeta {
  key: 'dataset_meta';
  extensionVersion: string;
  primaryCount: number;
  potentialCount: number;
  generatedAt: string;
  cachedAt: string;
  source: 'bundled' | 'remote';
}

export interface ReplaceMetaInput {
  extensionVersion: string;
  cachedAt: string;
  source: 'bundled' | 'remote';
}

export interface IdbDatasetStore {
  getMeta(): Promise<DatasetMeta | null>;
  getMatch(kind: MatchStoreKind, appId: string): Promise<GogMatch | null>;
  deleteDatabase(): Promise<void>;
  replaceDatabase(
    primary: SteamToGogData,
    potential: SteamToGogData | null,
    metaInput: ReplaceMetaInput,
  ): Promise<DatasetMeta>;
}

interface StoredMatchRecord {
  app_id: string;
  gog_id: string;
  url: string;
}

function isPlainObject(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value);
}

function parseDatasetMeta(raw: unknown): DatasetMeta | null {
  if (!isPlainObject(raw)) {
    return null;
  }
  if (
    raw.key !== META_KEY ||
    typeof raw.extensionVersion !== 'string' ||
    typeof raw.primaryCount !== 'number' ||
    typeof raw.potentialCount !== 'number' ||
    typeof raw.generatedAt !== 'string' ||
    typeof raw.cachedAt !== 'string' ||
    (raw.source !== 'bundled' && raw.source !== 'remote')
  ) {
    return null;
  }
  return {
    key: META_KEY,
    extensionVersion: raw.extensionVersion,
    primaryCount: raw.primaryCount,
    potentialCount: raw.potentialCount,
    generatedAt: raw.generatedAt,
    cachedAt: raw.cachedAt,
    source: raw.source,
  };
}

function parseMatchRecord(raw: unknown): GogMatch | null {
  if (!isPlainObject(raw)) {
    return null;
  }
  if (typeof raw.gog_id !== 'string' || typeof raw.url !== 'string') {
    return null;
  }
  return {
    gog_id: raw.gog_id,
    url: raw.url,
  };
}

function storeNameFor(kind: MatchStoreKind): string {
  return kind === 'potential' ? POTENTIAL_STORE : PRIMARY_STORE;
}

function buildDatasetMeta(
  primary: SteamToGogData,
  potential: SteamToGogData | null,
  metaInput: ReplaceMetaInput,
): DatasetMeta {
  return {
    key: META_KEY,
    extensionVersion: metaInput.extensionVersion,
    primaryCount: Object.keys(primary.matches).length,
    potentialCount: potential ? Object.keys(potential.matches).length : 0,
    generatedAt: primary.generated_at,
    cachedAt: metaInput.cachedAt,
    source: metaInput.source,
  };
}

export function createIndexedDbStore(
  factory?: IDBFactory,
  dbName: string = IDB_NAME,
): IdbDatasetStore {
  let openDb: IDBDatabase | null = null;

  function resolveFactory(): IDBFactory {
    const idb = factory ?? globalThis.indexedDB;
    if (!idb) {
      throw new Error('IndexedDB is unavailable in this browser context.');
    }
    return idb;
  }

  function closeOpenDb(): void {
    if (openDb) {
      openDb.close();
      openDb = null;
    }
  }

  async function openDatabase(): Promise<IDBDatabase> {
    if (openDb) {
      return openDb;
    }
    const idb = resolveFactory();
    const db = await new Promise<IDBDatabase>((resolvePromise, rejectPromise) => {
      const request = idb.open(dbName, IDB_VERSION);
      request.onupgradeneeded = () => {
        const upgradeDb = request.result;
        if (!upgradeDb.objectStoreNames.contains(PRIMARY_STORE)) {
          upgradeDb.createObjectStore(PRIMARY_STORE, { keyPath: 'app_id' });
        }
        if (!upgradeDb.objectStoreNames.contains(POTENTIAL_STORE)) {
          upgradeDb.createObjectStore(POTENTIAL_STORE, { keyPath: 'app_id' });
        }
        if (!upgradeDb.objectStoreNames.contains(META_STORE)) {
          upgradeDb.createObjectStore(META_STORE, { keyPath: 'key' });
        }
      };
      request.onsuccess = () => {
        resolvePromise(request.result);
      };
      request.onerror = () => {
        rejectPromise(request.error ?? new Error(`Failed to open IndexedDB "${dbName}".`));
      };
    });

    db.onversionchange = () => {
      db.close();
      if (openDb === db) {
        openDb = null;
      }
    };
    db.onclose = () => {
      if (openDb === db) {
        openDb = null;
      }
    };
    openDb = db;
    return db;
  }

  async function deleteDatabase(): Promise<void> {
    closeOpenDb();
    const idb = resolveFactory();
    await new Promise<void>((resolvePromise, rejectPromise) => {
      const request = idb.deleteDatabase(dbName);
      request.onsuccess = () => {
        resolvePromise();
      };
      request.onerror = () => {
        rejectPromise(request.error ?? new Error(`Failed to delete IndexedDB "${dbName}".`));
      };
      request.onblocked = () => {
        closeOpenDb();
      };
    });
  }

  async function getMeta(): Promise<DatasetMeta | null> {
    try {
      const db = await openDatabase();
      if (!db.objectStoreNames.contains(META_STORE)) {
        return null;
      }
      const raw = await new Promise<unknown>((resolvePromise, rejectPromise) => {
        const tx = db.transaction(META_STORE, 'readonly');
        const req = tx.objectStore(META_STORE).get(META_KEY);
        req.onsuccess = () => resolvePromise(req.result);
        req.onerror = () => rejectPromise(req.error ?? new Error('Failed to read dataset metadata.'));
      });
      return parseDatasetMeta(raw);
    } catch {
      return null;
    }
  }

  async function getMatch(kind: MatchStoreKind, appId: string): Promise<GogMatch | null> {
    const storeName = storeNameFor(kind);
    const db = await openDatabase();
    if (!db.objectStoreNames.contains(storeName)) {
      return null;
    }
    const raw = await new Promise<unknown>((resolvePromise, rejectPromise) => {
      const tx = db.transaction(storeName, 'readonly');
      const req = tx.objectStore(storeName).get(appId);
      req.onsuccess = () => resolvePromise(req.result);
      req.onerror = () => rejectPromise(req.error ?? new Error(`Failed to query ${storeName}.`));
    });
    return parseMatchRecord(raw);
  }

  async function replaceDatabase(
    primary: SteamToGogData,
    potential: SteamToGogData | null,
    metaInput: ReplaceMetaInput,
  ): Promise<DatasetMeta> {
    await deleteDatabase();
    const db = await openDatabase();
    const meta = buildDatasetMeta(primary, potential, metaInput);

    await new Promise<void>((resolvePromise, rejectPromise) => {
      const tx = db.transaction([PRIMARY_STORE, POTENTIAL_STORE, META_STORE], 'readwrite');
      const primaryStore = tx.objectStore(PRIMARY_STORE);
      const potentialStore = tx.objectStore(POTENTIAL_STORE);
      const metaStore = tx.objectStore(META_STORE);

      for (const [appId, match] of Object.entries(primary.matches)) {
        const record: StoredMatchRecord = {
          app_id: appId,
          gog_id: match.gog_id,
          url: match.url,
        };
        primaryStore.put(record);
      }

      if (potential) {
        for (const [appId, match] of Object.entries(potential.matches)) {
          const record: StoredMatchRecord = {
            app_id: appId,
            gog_id: match.gog_id,
            url: match.url,
          };
          potentialStore.put(record);
        }
      }

      metaStore.put(meta);

      tx.oncomplete = () => resolvePromise();
      tx.onerror = () =>
        rejectPromise(tx.error ?? new Error('IndexedDB transaction failed during dataset replace.'));
      tx.onabort = () =>
        rejectPromise(tx.error ?? new Error('IndexedDB transaction aborted during dataset replace.'));
    });

    return meta;
  }

  return {
    getMeta,
    getMatch,
    deleteDatabase,
    replaceDatabase,
  };
}

export interface InMemoryIdbStore extends IdbDatasetStore {
  getDeleteCount(): number;
  getReplaceCount(): number;
}

export function createInMemoryIdbStore(): InMemoryIdbStore {
  let primaryMap = new Map<string, GogMatch>();
  let potentialMap = new Map<string, GogMatch>();
  let currentMeta: DatasetMeta | null = null;
  let deleteCount = 0;
  let replaceCount = 0;

  return {
    async getMeta(): Promise<DatasetMeta | null> {
      return currentMeta ? { ...currentMeta } : null;
    },

    async getMatch(kind: MatchStoreKind, appId: string): Promise<GogMatch | null> {
      const map = kind === 'potential' ? potentialMap : primaryMap;
      const found = map.get(appId);
      return found ? { ...found } : null;
    },

    async deleteDatabase(): Promise<void> {
      deleteCount += 1;
      primaryMap = new Map();
      potentialMap = new Map();
      currentMeta = null;
    },

    async replaceDatabase(
      primary: SteamToGogData,
      potential: SteamToGogData | null,
      metaInput: ReplaceMetaInput,
    ): Promise<DatasetMeta> {
      deleteCount += 1;
      replaceCount += 1;
      primaryMap = new Map(
        Object.entries(primary.matches).map(([appId, match]) => [appId, { ...match }]),
      );
      potentialMap = new Map(
        Object.entries(potential?.matches ?? {}).map(([appId, match]) => [appId, { ...match }]),
      );
      currentMeta = buildDatasetMeta(primary, potential, metaInput);
      return { ...currentMeta };
    },

    getDeleteCount(): number {
      return deleteCount;
    },

    getReplaceCount(): number {
      return replaceCount;
    },
  };
}
