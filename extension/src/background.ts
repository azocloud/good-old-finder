import {
  includesRemoteCatalogOrigin,
  registerInstalledListener,
  registerMessageListener,
  registerPermissionsListeners,
  type PermissionsQuery,
} from './browser-api.ts';
import {
  clearPendingPermissionAction,
  consumePendingPermissionAction,
  getStatus,
  lookupApp,
  refreshDataset,
  reseedFromBundle,
  setSettings,
} from './data-store.ts';
import { isGogLanguage } from './steam-parser.ts';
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
    gogLanguage?: unknown;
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
    const hasGogLanguage = msg.gogLanguage !== undefined;
    if (!hasPotential && !hasAutoUpdate && !hasReferral && !hasTheme && !hasGogLanguage) {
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
    if (hasGogLanguage && !isGogLanguage(msg.gogLanguage)) {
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
      await clearPendingPermissionAction();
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
        await clearPendingPermissionAction();
      }
      if (message.enableReferralLinks !== undefined) {
        patch.enableReferralLinks = message.enableReferralLinks;
      }
      if (message.theme !== undefined) {
        patch.theme = message.theme;
      }
      if (message.gogLanguage !== undefined) {
        patch.gogLanguage = message.gogLanguage;
      }
      await setSettings(patch);
      const status = await getStatus();
      return { ok: true, status };
    }
  }
}

export async function handlePermissionsRemoved(permissions: PermissionsQuery): Promise<void> {
  if (includesRemoteCatalogOrigin(permissions.origins)) {
    await setSettings({ autoUpdateCatalog: false });
  }
}

export async function handlePermissionsAdded(
  permissions: PermissionsQuery,
  settleDelayMs = 250,
): Promise<void> {
  if (!includesRemoteCatalogOrigin(permissions.origins)) {
    return;
  }
  if (settleDelayMs > 0) {
    await new Promise<void>((resolve) => {
      setTimeout(resolve, settleDelayMs);
    });
  }
  const pending = await consumePendingPermissionAction();
  if (pending === 'enable_auto_update') {
    await setSettings({ autoUpdateCatalog: true });
  } else if (pending === 'refresh') {
    await refreshDataset();
  }
}

if (globalThis.browser?.runtime || globalThis.chrome?.runtime) {
  registerMessageListener((message) => handleRuntimeMessage(message));
  registerInstalledListener(async (details) => {
    if (details.reason === 'install' || details.reason === 'update') {
      await reseedFromBundle();
    }
  });
  registerPermissionsListeners({
    onAdded: (permissions) => handlePermissionsAdded(permissions),
    onRemoved: (permissions) => handlePermissionsRemoved(permissions),
  });
}
