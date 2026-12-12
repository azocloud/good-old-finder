import { sendRuntimeMessage } from '../browser-api.ts';
import type {
  ExtensionSettings,
  ExtensionStatus,
  StatusResponse,
  ThemePreference,
} from '../types.ts';
import { loadLegalNotices, renderLicensesBundle } from './legal-view.ts';

export { loadLegalNotices, renderLicensesBundle };

const THEME_CACHE_KEY = 'gof_theme_preference';

function isThemePreference(value: unknown): value is ThemePreference {
  return value === 'system' || value === 'light' || value === 'dark';
}

function readCachedTheme(): ThemePreference {
  try {
    const cached = globalThis.localStorage?.getItem(THEME_CACHE_KEY);
    return isThemePreference(cached) ? cached : 'system';
  } catch {
    return 'system';
  }
}

function writeCachedTheme(theme: ThemePreference): void {
  try {
    if (theme === 'system') {
      globalThis.localStorage?.removeItem(THEME_CACHE_KEY);
    } else {
      globalThis.localStorage?.setItem(THEME_CACHE_KEY, theme);
    }
  } catch {
    // Ignore storage errors in restricted contexts.
  }
}

function getSystemSchemeLabel(doc: Document): 'Dark' | 'Light' {
  const win = doc.defaultView;
  if (win && typeof win.matchMedia === 'function') {
    return win.matchMedia('(prefers-color-scheme: dark)').matches ? 'Dark' : 'Light';
  }
  return 'Light';
}

export function applyThemePreference(theme: ThemePreference, doc: Document = document): void {
  const metaContent = theme === 'system' ? 'light dark' : theme;
  let meta = doc.querySelector<HTMLMetaElement>('meta[name="color-scheme"]');
  if (!meta && doc.head) {
    meta = doc.createElement('meta');
    meta.name = 'color-scheme';
    doc.head.appendChild(meta);
  }
  if (meta) {
    meta.content = metaContent;
  }

  if (theme === 'system') {
    delete doc.documentElement.dataset.theme;
  } else {
    doc.documentElement.dataset.theme = theme;
  }

  const radios = doc.querySelectorAll<HTMLInputElement>('input[name="gof-theme"]');
  for (const radio of radios) {
    radio.checked = radio.value === theme;
  }

  const hintEl = doc.getElementById('theme-system-hint');
  if (hintEl) {
    if (theme === 'system') {
      hintEl.textContent = `Follows OS preference (currently ${getSystemSchemeLabel(doc)}).`;
    } else if (theme === 'dark') {
      hintEl.textContent = 'Pinned to Dark theme regardless of OS setting.';
    } else {
      hintEl.textContent = 'Pinned to Light theme regardless of OS setting.';
    }
  }
}

export function initPopupTabs(
  doc: Document = document,
  onTabActivate?: (tabId: string) => void,
): { activateTab: (tabId: string, focus?: boolean) => void } {
  const tablist = doc.querySelector<HTMLElement>('[role="tablist"]');
  if (!tablist) {
    return {
      activateTab: () => {},
    };
  }

  const tabs = Array.from(tablist.querySelectorAll<HTMLButtonElement>('[role="tab"]'));
  if (tabs.length === 0) {
    return {
      activateTab: () => {},
    };
  }

  const activate = (targetTab: HTMLButtonElement, moveFocus: boolean): void => {
    for (const tab of tabs) {
      const selected = tab === targetTab;
      tab.setAttribute('aria-selected', selected ? 'true' : 'false');
      tab.setAttribute('tabindex', selected ? '0' : '-1');

      const panelId = tab.getAttribute('aria-controls');
      if (panelId) {
        const panel = doc.getElementById(panelId);
        if (panel) {
          panel.hidden = !selected;
        }
      }
    }

    if (moveFocus) {
      targetTab.focus();
    }
    onTabActivate?.(targetTab.id);
  };

  for (const tab of tabs) {
    tab.addEventListener('click', () => {
      activate(tab, false);
    });

    tab.addEventListener('keydown', (event: KeyboardEvent) => {
      const currentIndex = tabs.indexOf(tab);
      if (currentIndex === -1) {
        return;
      }

      let nextIndex: number | null = null;
      switch (event.key) {
        case 'ArrowRight':
          nextIndex = (currentIndex + 1) % tabs.length;
          break;
        case 'ArrowLeft':
          nextIndex = (currentIndex - 1 + tabs.length) % tabs.length;
          break;
        case 'Home':
          nextIndex = 0;
          break;
        case 'End':
          nextIndex = tabs.length - 1;
          break;
        default:
          return;
      }

      event.preventDefault();
      const nextTab = tabs[nextIndex];
      if (nextTab) {
        activate(nextTab, true);
      }
    });
  }

  return {
    activateTab: (tabId: string, focus = false) => {
      const target = tabs.find((tab) => tab.id === tabId);
      if (target) {
        activate(target, focus);
      }
    },
  };
}

function formatTimestamp(iso: string | null): string {
  if (!iso) {
    return 'Never';
  }
  const parsed = Date.parse(iso);
  if (Number.isNaN(parsed)) {
    return iso;
  }
  return new Date(parsed).toLocaleString(undefined, {
    dateStyle: 'medium',
    timeStyle: 'short',
  });
}

function formatSource(status: ExtensionStatus): string {
  switch (status.source) {
    case 'remote':
      return 'Remote (jsDelivr)';
    case 'cache':
      return status.stale ? 'Local cache (stale)' : 'Local cache';
    case 'bundled':
      return 'Bundled snapshot';
    case 'uninitialized':
      return 'Not loaded';
  }
}

function renderStatus(status: ExtensionStatus): void {
  const countEl = document.getElementById('indexed-count');
  const potentialRow = document.getElementById('potential-count-row');
  const potentialCountEl = document.getElementById('potential-count');
  const syncEl = document.getElementById('last-sync');
  const sourceEl = document.getElementById('data-source');
  const potentialToggle = document.getElementById('include-potential-toggle');
  const autoUpdateToggle = document.getElementById('auto-update-toggle');
  const referralToggle = document.getElementById('referral-links-toggle');

  if (countEl) {
    countEl.textContent = status.indexedCount.toLocaleString();
  }
  if (potentialRow && potentialCountEl) {
    potentialRow.hidden = !status.includePotentialMatches;
    potentialCountEl.textContent = status.potentialIndexedCount.toLocaleString();
  }
  if (potentialToggle instanceof HTMLInputElement) {
    potentialToggle.checked = status.includePotentialMatches;
  }
  if (autoUpdateToggle instanceof HTMLInputElement) {
    autoUpdateToggle.checked = status.autoUpdateCatalog;
  }
  if (referralToggle instanceof HTMLInputElement) {
    referralToggle.checked = status.enableReferralLinks;
  }
  if (syncEl) {
    syncEl.textContent = formatTimestamp(status.lastSyncAt ?? status.generatedAt);
  }
  if (sourceEl) {
    sourceEl.textContent = formatSource(status);
  }

  currentTheme = status.theme;
  writeCachedTheme(status.theme);
  applyThemePreference(status.theme);
}

function setMessage(elementId: string, text: string, isError = false): void {
  const msgEl = document.getElementById(elementId);
  if (!msgEl) {
    return;
  }
  msgEl.textContent = text;
  msgEl.classList.toggle('is-error', isError);
}

async function loadInitialStatus(): Promise<void> {
  try {
    const response = await sendRuntimeMessage<StatusResponse>({ type: 'GET_STATUS' });
    if (response.ok) {
      renderStatus(response.status);
      setMessage('status-message', '');
    } else {
      setMessage('status-message', response.error, true);
    }
  } catch (error) {
    const text = error instanceof Error ? error.message : 'Unable to read extension status.';
    setMessage('status-message', text, true);
  }
}

async function handleRefresh(button: HTMLButtonElement): Promise<void> {
  button.disabled = true;
  button.textContent = 'Refreshing...';
  setMessage('status-message', 'Checking for updated GOG matches...');

  try {
    const response = await sendRuntimeMessage<StatusResponse>({ type: 'REFRESH_DATA' });
    if (response.ok) {
      renderStatus(response.status);
      if (response.refreshed) {
        setMessage('status-message', 'Index updated from remote dataset.');
      } else {
        setMessage('status-message', response.warning ?? 'Using fallback dataset.', true);
      }
    } else {
      setMessage('status-message', response.error, true);
    }
  } catch (error) {
    const text = error instanceof Error ? error.message : 'Refresh failed.';
    setMessage('status-message', text, true);
  } finally {
    button.disabled = false;
    button.textContent = 'Refresh Data';
  }
}

async function updatePreference(
  patch: Partial<ExtensionSettings>,
  successText: string,
  control?: HTMLInputElement,
  revert?: () => void,
): Promise<void> {
  if (control) {
    control.disabled = true;
  }
  try {
    const response = await sendRuntimeMessage<StatusResponse>({
      type: 'SET_PREFERENCES',
      ...patch,
    });
    if (response.ok) {
      renderStatus(response.status);
      setMessage('settings-message', successText);
    } else {
      revert?.();
      setMessage('settings-message', response.error, true);
    }
  } catch (error) {
    revert?.();
    const text = error instanceof Error ? error.message : 'Unable to update preference.';
    setMessage('settings-message', text, true);
  } finally {
    if (control) {
      control.disabled = false;
    }
  }
}

let currentTheme: ThemePreference = readCachedTheme();
if (typeof document !== 'undefined') {
  applyThemePreference(currentTheme);
}

document.addEventListener('DOMContentLoaded', () => {
  applyThemePreference(currentTheme);

  const darkMedia =
    typeof window.matchMedia === 'function'
      ? window.matchMedia('(prefers-color-scheme: dark)')
      : null;
  darkMedia?.addEventListener('change', () => {
    if (currentTheme === 'system') {
      applyThemePreference('system');
    }
  });

  let legalLoaded = false;
  let legalLoading = false;

  async function ensureLegalLoaded(): Promise<void> {
    if (legalLoaded || legalLoading) {
      return;
    }
    const legalContainer = document.getElementById('legal-content');
    if (!legalContainer) {
      return;
    }
    legalLoading = true;
    try {
      const bundle = await loadLegalNotices(legalContainer);
      if (bundle !== null) {
        legalLoaded = true;
      }
    } finally {
      legalLoading = false;
    }
  }

  initPopupTabs(document, (tabId) => {
    if (tabId === 'tab-legal') {
      void ensureLegalLoaded();
    }
  });

  const refreshBtn = document.getElementById('refresh-btn');
  if (refreshBtn instanceof HTMLButtonElement) {
    refreshBtn.addEventListener('click', () => {
      void handleRefresh(refreshBtn);
    });
  }

  const autoUpdateToggle = document.getElementById('auto-update-toggle');
  if (autoUpdateToggle instanceof HTMLInputElement) {
    autoUpdateToggle.addEventListener('change', () => {
      const enabled = autoUpdateToggle.checked;
      void updatePreference(
        { autoUpdateCatalog: enabled },
        enabled ? 'Automatic catalog updates enabled.' : 'Automatic catalog updates disabled.',
        autoUpdateToggle,
        () => {
          autoUpdateToggle.checked = !enabled;
        },
      );
    });
  }

  const potentialToggle = document.getElementById('include-potential-toggle');
  if (potentialToggle instanceof HTMLInputElement) {
    potentialToggle.addEventListener('change', () => {
      const enabled = potentialToggle.checked;
      void updatePreference(
        { includePotentialMatches: enabled },
        enabled ? 'Potential matches enabled.' : 'Potential matches disabled.',
        potentialToggle,
        () => {
          potentialToggle.checked = !enabled;
        },
      );
    });
  }

  const referralToggle = document.getElementById('referral-links-toggle');
  if (referralToggle instanceof HTMLInputElement) {
    referralToggle.addEventListener('change', () => {
      const enabled = referralToggle.checked;
      void updatePreference(
        { enableReferralLinks: enabled },
        enabled ? 'Referral link tags enabled.' : 'Referral link tags disabled.',
        referralToggle,
        () => {
          referralToggle.checked = !enabled;
        },
      );
    });
  }

  const themeRadios = document.querySelectorAll<HTMLInputElement>('input[name="gof-theme"]');
  for (const radio of themeRadios) {
    radio.addEventListener('change', () => {
      if (!radio.checked || !isThemePreference(radio.value)) {
        return;
      }
      const prevTheme = currentTheme;
      const nextTheme = radio.value;
      currentTheme = nextTheme;
      writeCachedTheme(nextTheme);
      applyThemePreference(nextTheme);
      void updatePreference(
        { theme: nextTheme },
        `Theme set to ${nextTheme}.`,
        radio,
        () => {
          currentTheme = prevTheme;
          writeCachedTheme(prevTheme);
          applyThemePreference(prevTheme);
        },
      );
    });
  }

  void loadInitialStatus();
});
