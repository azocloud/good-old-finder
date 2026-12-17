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

const { setSettingsMock, getStatusMock } = vi.hoisted(() => ({
  setSettingsMock: vi.fn(),
  getStatusMock: vi.fn(),
}));

vi.mock('../src/data-store.ts', () => ({
  getStatus: getStatusMock,
  lookupApp: vi.fn(),
  refreshDataset: vi.fn(),
  reseedFromBundle: vi.fn(),
  setSettings: setSettingsMock,
}));

import { handleRuntimeMessage } from '../src/background.ts';

describe('handleRuntimeMessage (SET_PREFERENCES gogLanguage)', () => {
  beforeEach(() => {
    setSettingsMock.mockReset();
    getStatusMock.mockReset();
    getStatusMock.mockResolvedValue(mockStatus);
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
});
