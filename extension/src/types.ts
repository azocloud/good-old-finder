export type MatchTier = 'primary' | 'potential';

export interface GogMatch {
  gog_id: string;
  url: string;
  tier?: MatchTier;
}

export interface SteamToGogData {
  version: number;
  generated_at: string;
  matches: Record<string, GogMatch>;
}

export interface ExtensionSettings {
  includePotentialMatches: boolean;
}

export type DataSource = 'cache' | 'bundled' | 'remote';

export interface ExtensionStatus {
  indexedCount: number;
  potentialIndexedCount: number;
  includePotentialMatches: boolean;
  generatedAt: string | null;
  lastSyncAt: string | null;
  source: DataSource | 'uninitialized';
  stale: boolean;
}

export type RuntimeRequest =
  | { type: 'LOOKUP_APP'; appId: string }
  | { type: 'GET_STATUS' }
  | { type: 'REFRESH_DATA' }
  | { type: 'SET_PREFERENCES'; includePotentialMatches: boolean };

export type LookupAppResponse =
  | { ok: true; match: GogMatch | null }
  | { ok: false; error: string };

export type StatusResponse =
  | { ok: true; status: ExtensionStatus; refreshed?: boolean; warning?: string }
  | { ok: false; error: string };

export type RuntimeResponse = LookupAppResponse | StatusResponse;
