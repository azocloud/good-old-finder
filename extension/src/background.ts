import { registerMessageListener } from './browser-api.ts';
import { getStatus, lookupApp, refreshDataset, setSettings } from './data-store.ts';
import type { RuntimeRequest, RuntimeResponse } from './types.ts';

function isRuntimeRequest(value: unknown): value is RuntimeRequest {
  if (typeof value !== 'object' || value === null || !('type' in value)) {
    return false;
  }
  const msg = value as {
    type: unknown;
    appId?: unknown;
    includePotentialMatches?: unknown;
  };
  if (msg.type === 'GET_STATUS' || msg.type === 'REFRESH_DATA') {
    return true;
  }
  if (msg.type === 'LOOKUP_APP') {
    return typeof msg.appId === 'string';
  }
  if (msg.type === 'SET_PREFERENCES') {
    return typeof msg.includePotentialMatches === 'boolean';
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
      await setSettings({ includePotentialMatches: message.includePotentialMatches });
      const status = await getStatus();
      return { ok: true, status };
    }
  }
}

if (globalThis.browser?.runtime || globalThis.chrome?.runtime) {
  registerMessageListener((message) => handleRuntimeMessage(message));
}
