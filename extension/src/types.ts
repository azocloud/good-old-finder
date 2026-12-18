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

export type ThemePreference = 'system' | 'light' | 'dark' | 'high-contrast';

export type GogLanguage = 'en' | 'de' | 'pl' | 'fr' | 'ru' | 'zh' | 'es';

export interface ExtensionSettings {
  includePotentialMatches: boolean;
  autoUpdateCatalog: boolean;
  enableReferralLinks: boolean;
  theme: ThemePreference;
  gogLanguage: GogLanguage;
}

export type DataSource = 'cache' | 'bundled' | 'remote';

export interface ExtensionStatus {
  indexedCount: number;
  potentialIndexedCount: number;
  includePotentialMatches: boolean;
  autoUpdateCatalog: boolean;
  enableReferralLinks: boolean;
  theme: ThemePreference;
  gogLanguage: GogLanguage;
  generatedAt: string | null;
  lastSyncAt: string | null;
  source: DataSource | 'uninitialized';
  stale: boolean;
}

export type RuntimeRequest =
  | { type: 'LOOKUP_APP'; appId: string }
  | { type: 'GET_STATUS' }
  | { type: 'REFRESH_DATA' }
  | {
      type: 'SET_PREFERENCES';
      includePotentialMatches?: boolean;
      autoUpdateCatalog?: boolean;
      enableReferralLinks?: boolean;
      theme?: ThemePreference;
      gogLanguage?: GogLanguage;
    };

export type LookupAppResponse =
  | { ok: true; match: GogMatch | null }
  | { ok: false; error: string };

export type StatusResponse =
  | { ok: true; status: ExtensionStatus; refreshed?: boolean; warning?: string }
  | { ok: false; error: string };

export type RuntimeResponse = LookupAppResponse | StatusResponse;

export interface ProjectLicenseInfo {
  name: string;
  license: string;
  repository: string;
  notice: string;
  license_text: string;
}

export interface DataLicenseInfo {
  name: string;
  scope: string;
  license: string;
  url: string;
  license_url: string;
  attribution: string;
  license_text: string;
}

export interface DataSourceLicenseEntry {
  name: string;
  role: string;
  license: string;
  url: string;
  license_url: string;
  attribution: string;
  license_text: string;
}

export interface LibraryLicenseEntry {
  name: string;
  version: string;
  scope: string;
  license: string;
  repository: string | null;
  license_text: string;
}

export interface ThirdPartyServiceEntry {
  name: string;
  badge?: string;
  purpose: string;
  data_protection: string;
  url: string;
  privacy_policy_url: string;
}

export interface LicensesBundle {
  version: number;
  generated_at: string;
  project: ProjectLicenseInfo;
  data_license: DataLicenseInfo;
  disclaimers: string[];
  third_party_services: ThirdPartyServiceEntry[];
  data_sources: DataSourceLicenseEntry[];
  libraries: LibraryLicenseEntry[];
}
