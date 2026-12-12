import { registerInstalledListener, registerMessageListener } from './browser-api.ts';
import { getStatus, lookupApp, refreshDataset, reseedFromBundle, setSettings } from './data-store.ts';
import type { ExtensionSettings, RuntimeRequest, RuntimeResponse, ThemePreference } from './types.ts';

function isThemePreference(value: unknown): value is ThemePreference {
  return value === 'system' || value === 'light' || value === 'dark' || value === 'high-contrast';
}

function isRuntimeRequest(value: unknown): value is RuntimeRequest {
  if (typeof value !== 'object' || value === null || !('type' in value)) {
    return false;
  }
  const msg = value as {
    type: unknown;
    appId?: unknown;
    includePotentialMatches?: unknown;
    autoUpdateCatalog?: unknown;
    enableReferralLinks?: unknown;
    theme?: unknown;
  };
  if (msg.type === 'GET_STATUS' || msg.type === 'REFRESH_DATA') {
    return true;
  }
  if (msg.type === 'LOOKUP_APP') {
    return typeof msg.appId === 'string';
  }
  if (msg.type === 'SET_PREFERENCES') {
    const hasPotential = msg.includePotentialMatches !== undefined;
    const hasAutoUpdate = msg.autoUpdateCatalog !== undefined;
    const hasReferral = msg.enableReferralLinks !== undefined;
    const hasTheme = msg.theme !== undefined;
    if (!hasPotential && !hasAutoUpdate && !hasReferral && !hasTheme) {
      return false;
    }
    if (hasPotential && typeof msg.includePotentialMatches !== 'boolean') {
      return false;
    }
    if (hasAutoUpdate && typeof msg.autoUpdateCatalog !== 'boolean') {
      return false;
    }
    if (hasReferral && typeof msg.enableReferralLinks !== 'boolean') {
      return false;
    }
    if (hasTheme && !isThemePreference(msg.theme)) {
      return false;
    }
    return true;
  }
  return false;
}

export async function handleRuntimeMessage(
  message: unknown,
): Promise<RuntimeResponse | undefined> {
  if (!isRuntimeRequest(message)) {
    return undefined;
  }

  switch (message.type) {
    case 'LOOKUP_APP': {
      const match = await lookupApp(message.appId);
      return { ok: true, match };
    }
    case 'GET_STATUS': {
      const status = await getStatus();
      return { ok: true, status };
    }
    case 'REFRESH_DATA': {
      const result = await refreshDataset();
      return {
        ok: true,
        status: result.status,
        refreshed: result.refreshed,
        ...(result.warning !== undefined ? { warning: result.warning } : {}),
      };
    }
    case 'SET_PREFERENCES': {
      const patch: Partial<ExtensionSettings> = {};
      if (message.includePotentialMatches !== undefined) {
        patch.includePotentialMatches = message.includePotentialMatches;
      }
      if (message.autoUpdateCatalog !== undefined) {
        patch.autoUpdateCatalog = message.autoUpdateCatalog;
      }
      if (message.enableReferralLinks !== undefined) {
        patch.enableReferralLinks = message.enableReferralLinks;
      }
      if (message.theme !== undefined) {
        patch.theme = message.theme;
      }
      await setSettings(patch);
      const status = await getStatus();
      return { ok: true, status };
    }
  }
}

if (globalThis.browser?.runtime || globalThis.chrome?.runtime) {
  registerMessageListener((message) => handleRuntimeMessage(message));
  registerInstalledListener(async (details) => {
    if (details.reason === 'install' || details.reason === 'update') {
      await reseedFromBundle();
    }
  });
}
