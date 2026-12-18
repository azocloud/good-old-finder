import { beforeEach, describe, expect, it, vi } from 'vitest';
import type { ExtensionStatus } from '../src/types.ts';

const mockStatus: ExtensionStatus = {
  indexedCount: 100,
  potentialIndexedCount: 0,
  includePotentialMatches: false,
  autoUpdateCatalog: false,
  enableReferralLinks: false,
  theme: 'system',
  gogLanguage: 'de',
  generatedAt: '2026-12-17T14:33:10Z',
  lastSyncAt: '2026-12-17T14:33:10Z',
  source: 'bundled',
  stale: false,
};

const {
  setSettingsMock,
  getStatusMock,
  refreshDatasetMock,
  clearPendingPermissionActionMock,
  consumePendingPermissionActionMock,
} = vi.hoisted(() => ({
  setSettingsMock: vi.fn(),
  getStatusMock: vi.fn(),
  refreshDatasetMock: vi.fn(),
  clearPendingPermissionActionMock: vi.fn(),
  consumePendingPermissionActionMock: vi.fn(),
}));

vi.mock('../src/data-store.ts', () => ({
  clearPendingPermissionAction: clearPendingPermissionActionMock,
  consumePendingPermissionAction: consumePendingPermissionActionMock,
  getStatus: getStatusMock,
  lookupApp: vi.fn(),
  refreshDataset: refreshDatasetMock,
  reseedFromBundle: vi.fn(),
  setSettings: setSettingsMock,
}));

import {
  handlePermissionsAdded,
  handlePermissionsRemoved,
  handleRuntimeMessage,
} from '../src/background.ts';
import { registerMessageListener } from '../src/browser-api.ts';

describe('handleRuntimeMessage (SET_PREFERENCES gogLanguage)', () => {
  beforeEach(() => {
    setSettingsMock.mockReset();
    getStatusMock.mockReset();
    refreshDatasetMock.mockReset();
    clearPendingPermissionActionMock.mockReset();
    consumePendingPermissionActionMock.mockReset();
    getStatusMock.mockResolvedValue(mockStatus);
    consumePendingPermissionActionMock.mockResolvedValue(null);
  });

  it('persists valid gogLanguage preference updates and returns updated status', async () => {
    const response = await handleRuntimeMessage({
      type: 'SET_PREFERENCES',
      gogLanguage: 'de',
    });

    expect(setSettingsMock).toHaveBeenCalledWith({ gogLanguage: 'de' });
    expect(response).toEqual({ ok: true, status: mockStatus });
  });

  it('rejects unsupported gogLanguage values and empty SET_PREFERENCES payloads', async () => {
    expect(
      await handleRuntimeMessage({
        type: 'SET_PREFERENCES',
        gogLanguage: 'jp',
      }),
    ).toBeUndefined();

    expect(
      await handleRuntimeMessage({
        type: 'SET_PREFERENCES',
        gogLanguage: 42,
      }),
    ).toBeUndefined();

    expect(await handleRuntimeMessage({ type: 'SET_PREFERENCES' })).toBeUndefined();
    expect(setSettingsMock).not.toHaveBeenCalled();
  });

  it('always responds via sendResponse when registerMessageListener handler returns undefined', async () => {
    let listener:
      | ((
          message: unknown,
          sender: Record<string, unknown>,
          sendResponse: (response?: unknown) => void,
        ) => boolean | Promise<unknown> | void)
      | undefined;

    const prevBrowser = globalThis.browser;
    globalThis.browser = {
      runtime: {
        getURL: (p: string) => p,
        sendMessage: vi.fn(),
        onMessage: {
          addListener: (cb) => {
            listener = cb;
          },
        },
      },
      storage: {
        local: {
          get: vi.fn(),
          set: vi.fn(),
        },
      },
    };

    try {
      registerMessageListener(async () => undefined);
      expect(listener).toBeDefined();

      const response = await new Promise<unknown>((resolve) => {
        const keepAlive = listener?.({ type: 'UNKNOWN' }, {}, (res) => resolve(res));
        expect(keepAlive).toBe(true);
      });

      expect(response).toEqual({ ok: false, error: 'Unsupported extension request.' });
    } finally {
      globalThis.browser = prevBrowser;
    }
  });

  it('disables autoUpdateCatalog when jsDelivr optional host permission is removed', async () => {
    await handlePermissionsRemoved({ origins: ['https://example.com/*'] });
    expect(setSettingsMock).not.toHaveBeenCalled();

    await handlePermissionsRemoved({ origins: ['https://cdn.jsdelivr.net/*'] });
    expect(setSettingsMock).toHaveBeenCalledWith({ autoUpdateCatalog: false });
  });

  it('completes pending refresh or auto-update action when jsDelivr permission is granted after popup closes', async () => {
    consumePendingPermissionActionMock.mockResolvedValueOnce('enable_auto_update');
    await handlePermissionsAdded({ origins: ['https://cdn.jsdelivr.net/*'] }, 0);
    expect(setSettingsMock).toHaveBeenCalledWith({ autoUpdateCatalog: true });

    consumePendingPermissionActionMock.mockResolvedValueOnce('refresh');
    await handlePermissionsAdded({ origins: ['https://cdn.jsdelivr.net/*'] }, 0);
    expect(refreshDatasetMock).toHaveBeenCalledTimes(1);

    // Unrelated origin does not consume pending actions.
    consumePendingPermissionActionMock.mockResolvedValueOnce('refresh');
    await handlePermissionsAdded({ origins: ['https://other.example/*'] }, 0);
    expect(refreshDatasetMock).toHaveBeenCalledTimes(1);
  });
});
