import {
  openExtensionTab,
  requestRemoteCatalogPermission,
  sendRuntimeMessage,
} from '../browser-api.ts';
import {
  clearPendingPermissionAction,
  setPendingPermissionAction,
  type PendingPermissionAction,
} from '../data-store.ts';
import { applyI18nToDocument, t } from '../i18n.ts';
import { isGogLanguage } from '../steam-parser.ts';
import type {
  ExtensionSettings,
  ExtensionStatus,
  GogLanguage,
  StatusResponse,
  ThemePreference,
} from '../types.ts';
import { loadLegalNotices, renderLicensesBundle } from './legal-view.ts';

export { applyI18nToDocument, loadLegalNotices, renderLicensesBundle };

const THEME_CACHE_KEY = 'gof_theme_preference';
const FULL_TAB_PATH = 'popup/popup.html?view=tab';

function getTabTitle(tabId: string): string | undefined {
  switch (tabId) {
    case 'tab-status':
      return t('pageTitleStatus', 'Status | Good Old Finder');
    case 'tab-settings':
      return t('pageTitleSettings', 'Settings | Good Old Finder');
    case 'tab-legal':
      return t('pageTitleLegal', 'Legal & Licenses | Good Old Finder');
    default:
      return undefined;
  }
}

function getThemeLabel(theme: ThemePreference): string {
  switch (theme) {
    case 'system':
      return t('themeSystem', 'System');
    case 'light':
      return t('themeLight', 'Light');
    case 'dark':
      return t('themeDark', 'Dark');
    case 'high-contrast':
      return t('themeHighContrast', 'High Contrast');
  }
}

function getGogLanguageLabel(language: GogLanguage): string {
  switch (language) {
    case 'en':
      return t('gogLangEn', 'English (en)');
    case 'de':
      return t('gogLangDe', 'German (de)');
    case 'pl':
      return t('gogLangPl', 'Polish (pl)');
    case 'fr':
      return t('gogLangFr', 'French (fr)');
    case 'ru':
      return t('gogLangRu', 'Russian (ru)');
    case 'zh':
      return t('gogLangZh', 'Chinese (zh)');
    case 'es':
      return t('gogLangEs', 'Spanish (es)');
  }
}

function isThemePreference(value: unknown): value is ThemePreference {
  return value === 'system' || value === 'light' || value === 'dark' || value === 'high-contrast';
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

function getSystemSchemeLabel(doc: Document): string {
  const win = doc.defaultView;
  if (win && typeof win.matchMedia === 'function') {
    return win.matchMedia('(prefers-color-scheme: dark)').matches
      ? t('schemeDark', 'Dark')
      : t('schemeLight', 'Light');
  }
  return t('schemeLight', 'Light');
}

export function initViewMode(doc: Document = document): boolean {
  const search = doc.defaultView?.location?.search ?? '';
  const isFullTab = new URLSearchParams(search).get('view') === 'tab';
  const openTabBtn = doc.getElementById('open-tab-btn');

  if (isFullTab) {
    doc.documentElement.dataset.view = 'tab';
    if (openTabBtn) {
      openTabBtn.hidden = true;
    }
  } else {
    delete doc.documentElement.dataset.view;
    if (openTabBtn) {
      openTabBtn.hidden = false;
    }
  }
  return isFullTab;
}

export function applyThemePreference(theme: ThemePreference, doc: Document = document): void {
  const safeTheme: ThemePreference = isThemePreference(theme) ? theme : 'system';
  const metaContent =
    safeTheme === 'system' ? 'light dark' : safeTheme === 'high-contrast' ? 'dark' : safeTheme;
  let meta = doc.querySelector<HTMLMetaElement>('meta[name="color-scheme"]');
  if (!meta && doc.head) {
    meta = doc.createElement('meta');
    meta.name = 'color-scheme';
    doc.head.appendChild(meta);
  }
  if (meta) {
    meta.content = metaContent;
  }

  if (safeTheme === 'system') {
    delete doc.documentElement.dataset.theme;
  } else {
    doc.documentElement.dataset.theme = safeTheme;
  }

  const selectEl = doc.getElementById('theme-select');
  if (selectEl instanceof HTMLSelectElement) {
    selectEl.value = safeTheme;
  }

  const hintEl = doc.getElementById('theme-system-hint');
  if (hintEl) {
    if (safeTheme === 'system') {
      hintEl.textContent = t(
        'themeHintSystemActive',
        'Follows OS preference (currently $1).',
        [getSystemSchemeLabel(doc)],
      );
    } else if (safeTheme === 'high-contrast') {
      hintEl.textContent = t(
        'themeHintHighContrast',
        'Pinned to High Contrast theme (WCAG AAA contrast).',
      );
    } else if (safeTheme === 'dark') {
      hintEl.textContent = t(
        'themeHintDark',
        'Pinned to Dark theme regardless of OS setting.',
      );
    } else {
      hintEl.textContent = t(
        'themeHintLight',
        'Pinned to Light theme regardless of OS setting.',
      );
    }
  }
}

export function applyGogLanguagePreference(
  language: GogLanguage,
  doc: Document = document,
): void {
  const safeLanguage: GogLanguage = isGogLanguage(language) ? language : 'en';
  const selectEl = doc.getElementById('gog-language-select');
  if (selectEl instanceof HTMLSelectElement) {
    selectEl.value = safeLanguage;
  }

  const hintEl = doc.getElementById('gog-language-hint');
  if (hintEl) {
    hintEl.textContent = t(
      'gogLanguageHint',
      'Changes only GOG store links on Steam pages (gog.com/$1/game/...). Does not change extension UI language.',
      [safeLanguage],
    );
  }
}

export function initTooltips(doc: Document = document): void {
  const wraps = Array.from(doc.querySelectorAll<HTMLElement>('.gof-hint-wrap'));
  if (wraps.length === 0) {
    return;
  }

  const setExpanded = (wrap: HTMLElement, expanded: boolean): void => {
    const trigger = wrap.querySelector<HTMLButtonElement>('.gof-hint-trigger');
    if (trigger) {
      trigger.setAttribute('aria-expanded', expanded ? 'true' : 'false');
    }
  };

  for (const wrap of wraps) {
    const trigger = wrap.querySelector<HTMLButtonElement>('.gof-hint-trigger');
    if (trigger) {
      trigger.addEventListener('click', () => {
        wrap.classList.remove('is-dismissed');
        const nextOpen = !wrap.classList.contains('is-open');
        for (const other of wraps) {
          other.classList.remove('is-open');
          setExpanded(other, false);
        }
        wrap.classList.toggle('is-open', nextOpen);
        setExpanded(wrap, nextOpen);
      });
    }

    wrap.addEventListener('mouseleave', () => {
      wrap.classList.remove('is-dismissed');
    });

    wrap.addEventListener('focusout', (event: FocusEvent) => {
      const nextTarget = event.relatedTarget as Node | null;
      if (!nextTarget || !wrap.contains(nextTarget)) {
        wrap.classList.remove('is-dismissed', 'is-open');
        setExpanded(wrap, false);
      }
    });
  }

  doc.addEventListener('keydown', (event: KeyboardEvent) => {
    if (event.key !== 'Escape') {
      return;
    }
    for (const wrap of wraps) {
      wrap.classList.remove('is-open');
      setExpanded(wrap, false);
      if (wrap.matches(':hover') || wrap.contains(doc.activeElement)) {
        wrap.classList.add('is-dismissed');
      }
    }
  });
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

    const nextTitle = getTabTitle(targetTab.id);
    if (nextTitle) {
      doc.title = nextTitle;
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
    return t('statNever', 'Never');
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
      return t('sourceRemote', 'Remote (jsDelivr)');
    case 'cache':
      return status.stale
        ? t('sourceCacheStale', 'IndexedDB (stale)')
        : t('sourceCache', 'IndexedDB cache');
    case 'bundled':
      return t('sourceBundled', 'bundled');
    case 'uninitialized':
      return t('sourceUninitialized', 'Not loaded');
  }
}

export function renderStatus(status: ExtensionStatus, doc: Document = document): void {
  const countEl = doc.getElementById('indexed-count');
  const autoUpdateWarning = doc.getElementById('auto-update-warning');
  const potentialCountEl = doc.getElementById('potential-count');
  const potentialDisabledInfo = doc.getElementById('potential-disabled-info');
  const generatedEl = doc.getElementById('data-generated');
  const syncEl = doc.getElementById('last-sync');
  const sourceEl = doc.getElementById('data-source');
  const potentialToggle = doc.getElementById('include-potential-toggle');
  const autoUpdateToggle = doc.getElementById('auto-update-toggle');
  const referralToggle = doc.getElementById('referral-links-toggle');

  if (countEl) {
    countEl.textContent = status.indexedCount.toLocaleString();
  }
  if (autoUpdateWarning) {
    autoUpdateWarning.hidden = status.autoUpdateCatalog;
  }
  if (potentialCountEl) {
    if (status.includePotentialMatches) {
      potentialCountEl.textContent = status.potentialIndexedCount.toLocaleString();
      potentialCountEl.classList.remove('gof-stat-muted');
    } else {
      potentialCountEl.textContent = t('statDisabled', 'Disabled');
      potentialCountEl.classList.add('gof-stat-muted');
    }
  }
  if (potentialDisabledInfo) {
    potentialDisabledInfo.hidden = status.includePotentialMatches;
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
  if (generatedEl) {
    generatedEl.textContent = formatTimestamp(status.generatedAt);
  }
  if (syncEl) {
    syncEl.textContent = formatTimestamp(status.lastSyncAt);
  }
  if (sourceEl) {
    sourceEl.textContent = formatSource(status);
  }

  const safeTheme: ThemePreference = isThemePreference(status.theme) ? status.theme : 'system';
  currentTheme = safeTheme;
  writeCachedTheme(safeTheme);
  applyThemePreference(safeTheme, doc);

  const safeGogLanguage: GogLanguage = isGogLanguage(status.gogLanguage)
    ? status.gogLanguage
    : 'en';
  currentGogLanguage = safeGogLanguage;
  applyGogLanguagePreference(safeGogLanguage, doc);
}

function setMessage(elementId: string, text: string, isError = false): void {
  const msgEl = document.getElementById(elementId);
  if (!msgEl) {
    return;
  }
  msgEl.textContent = text;
  msgEl.classList.toggle('is-error', isError);
}

const PREFERENCE_TIMEOUT_MS = 5_000;

async function sendPreferenceRequest(
  patch: Partial<ExtensionSettings>,
): Promise<StatusResponse | undefined> {
  let timeoutId: ReturnType<typeof setTimeout> | undefined;
  try {
    return await Promise.race([
      sendRuntimeMessage<StatusResponse | undefined>({
        type: 'SET_PREFERENCES',
        ...patch,
      }),
      new Promise<never>((_, reject) => {
        timeoutId = setTimeout(() => {
          reject(
            new Error(
              t(
                'msgBackgroundTimeout',
                'Background worker did not respond. Please reload the extension.',
              ),
            ),
          );
        }, PREFERENCE_TIMEOUT_MS);
      }),
    ]);
  } finally {
    if (timeoutId !== undefined) {
      clearTimeout(timeoutId);
    }
  }
}

async function loadInitialStatus(): Promise<void> {
  try {
    const response = await sendRuntimeMessage<StatusResponse | undefined>({ type: 'GET_STATUS' });
    if (response?.ok) {
      renderStatus(response.status);
      setMessage('status-message', '');
    } else {
      setMessage(
        'status-message',
        response?.error ??
          t(
            'msgUnableToReadStatusReload',
            'Unable to read extension status. Try reloading the extension.',
          ),
        true,
      );
    }
  } catch (error) {
    const text =
      error instanceof Error
        ? error.message
        : t('msgUnableToReadStatus', 'Unable to read extension status.');
    setMessage('status-message', text, true);
  }
}

async function safeSetPendingAction(
  action: PendingPermissionAction,
  setter: (action: PendingPermissionAction) => Promise<void> = setPendingPermissionAction,
): Promise<void> {
  try {
    await setter(action);
  } catch {
    // Ignore storage errors outside extension runtime.
  }
}

async function safeClearPendingAction(
  clearer: () => Promise<void> = clearPendingPermissionAction,
): Promise<void> {
  try {
    await clearer();
  } catch {
    // Ignore storage errors outside extension runtime.
  }
}

export async function handleRefresh(
  button: HTMLButtonElement,
  deps: {
    requestPermission?: () => Promise<boolean>;
    setPendingAction?: (action: PendingPermissionAction) => Promise<void>;
    clearPendingAction?: () => Promise<void>;
    sendMessage?: typeof sendRuntimeMessage;
  } = {},
): Promise<void> {
  const requestPermission = deps.requestPermission ?? requestRemoteCatalogPermission;
  const sendMsg = deps.sendMessage ?? sendRuntimeMessage;

  // Must invoke permissions.request synchronously first to preserve user gesture in Chrome & Firefox.
  const permissionPromise = requestPermission();
  void safeSetPendingAction('refresh', deps.setPendingAction);

  button.disabled = true;
  button.setAttribute('aria-busy', 'true');

  let granted = false;
  try {
    granted = await permissionPromise;
  } finally {
    void safeClearPendingAction(deps.clearPendingAction);
  }

  if (!granted) {
    button.disabled = false;
    button.setAttribute('aria-busy', 'false');
    setMessage(
      'status-message',
      t(
        'msgPermissionDeniedRefresh',
        'Access to jsDelivr CDN was not granted. Data refresh cancelled.',
      ),
      true,
    );
    return;
  }

  button.textContent = t('btnRefreshing', 'Refreshing...');
  setMessage(
    'status-message',
    t('msgRebuildingIndex', 'Rebuilding local index from remote dataset...'),
  );

  try {
    const response = await sendMsg<StatusResponse | undefined>({ type: 'REFRESH_DATA' });
    if (response?.ok) {
      renderStatus(response.status);
      if (response.refreshed) {
        setMessage(
          'status-message',
          t('msgIndexUpdatedRemote', 'Index updated from remote dataset.'),
        );
      } else {
        setMessage(
          'status-message',
          response.warning ?? t('msgReloadedBundled', 'Reloaded bundled local dataset.'),
          true,
        );
      }
    } else {
      setMessage('status-message', response?.error ?? t('msgRefreshFailed', 'Refresh failed.'), true);
    }
  } catch (error) {
    const text = error instanceof Error ? error.message : t('msgRefreshFailed', 'Refresh failed.');
    setMessage('status-message', text, true);
  } finally {
    button.disabled = false;
    button.setAttribute('aria-busy', 'false');
    button.textContent = t('btnRefreshData', 'Refresh Data');
  }
}

export async function handleAutoUpdateChange(
  autoUpdateToggle: HTMLInputElement,
  deps: {
    requestPermission?: () => Promise<boolean>;
    setPendingAction?: (action: PendingPermissionAction) => Promise<void>;
    clearPendingAction?: () => Promise<void>;
    updatePref?: typeof updatePreference;
  } = {},
): Promise<void> {
  const enabled = autoUpdateToggle.checked;
  const updatePref = deps.updatePref ?? updatePreference;

  if (enabled) {
    const requestPermission = deps.requestPermission ?? requestRemoteCatalogPermission;
    // Must invoke permissions.request synchronously first to preserve user gesture in Chrome & Firefox.
    const permissionPromise = requestPermission();
    void safeSetPendingAction('enable_auto_update', deps.setPendingAction);
    autoUpdateToggle.disabled = true;

    let granted = false;
    try {
      granted = await permissionPromise;
    } finally {
      void safeClearPendingAction(deps.clearPendingAction);
    }

    if (!granted) {
      autoUpdateToggle.checked = false;
      autoUpdateToggle.disabled = false;
      setMessage(
        'settings-message',
        t(
          'msgPermissionDeniedAutoUpdate',
          'Access to jsDelivr CDN was not granted. Automatic catalog updates remain disabled.',
        ),
        true,
      );
      return;
    }
  }

  await updatePref(
    { autoUpdateCatalog: enabled },
    enabled
      ? t('msgAutoUpdateEnabled', 'Automatic catalog updates enabled.')
      : t('msgAutoUpdateDisabled', 'Automatic catalog updates disabled.'),
    autoUpdateToggle,
    () => {
      autoUpdateToggle.checked = !enabled;
    },
  );
}

async function updatePreference(
  patch: Partial<ExtensionSettings>,
  successText: string,
  control?: HTMLInputElement | HTMLSelectElement,
  revert?: () => void,
): Promise<void> {
  if (control) {
    control.disabled = true;
  }
  try {
    const response = await sendPreferenceRequest(patch);
    if (response?.ok) {
      renderStatus(response.status);
      setMessage('settings-message', successText);
    } else {
      revert?.();
      setMessage(
        'settings-message',
        response?.error ??
          t(
            'msgUnableToUpdatePrefReload',
            'Unable to update preference. Try reloading the extension.',
          ),
        true,
      );
    }
  } catch (error) {
    revert?.();
    const text =
      error instanceof Error
        ? error.message
        : t('msgUnableToUpdatePref', 'Unable to update preference.');
    setMessage('settings-message', text, true);
  } finally {
    if (control) {
      control.disabled = false;
    }
  }
}

let currentTheme: ThemePreference = readCachedTheme();
let currentGogLanguage: GogLanguage = 'en';
if (typeof document !== 'undefined') {
  applyThemePreference(currentTheme);
}

document.addEventListener('DOMContentLoaded', () => {
  applyI18nToDocument(document);
  initViewMode(document);
  applyThemePreference(currentTheme);
  applyGogLanguagePreference(currentGogLanguage);
  initTooltips(document);

  const openTabBtn = document.getElementById('open-tab-btn');
  if (openTabBtn instanceof HTMLButtonElement) {
    openTabBtn.addEventListener('click', () => {
      void (async () => {
        const opened = await openExtensionTab(FULL_TAB_PATH);
        if (opened) {
          window.close();
        }
      })();
    });
  }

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

  const themeSelect = document.getElementById('theme-select');
  if (themeSelect instanceof HTMLSelectElement) {
    themeSelect.addEventListener('change', () => {
      if (!isThemePreference(themeSelect.value)) {
        return;
      }
      const prevTheme = currentTheme;
      const nextTheme = themeSelect.value;
      const label = getThemeLabel(nextTheme);
      currentTheme = nextTheme;
      writeCachedTheme(nextTheme);
      applyThemePreference(nextTheme);
      void updatePreference(
        { theme: nextTheme },
        t('msgThemeUpdated', 'Theme set to $1.', [label]),
        themeSelect,
        () => {
          currentTheme = prevTheme;
          writeCachedTheme(prevTheme);
          applyThemePreference(prevTheme);
        },
      );
    });
  }

  const gogLanguageSelect = document.getElementById('gog-language-select');
  if (gogLanguageSelect instanceof HTMLSelectElement) {
    gogLanguageSelect.addEventListener('change', () => {
      if (!isGogLanguage(gogLanguageSelect.value)) {
        return;
      }
      const prevLanguage = currentGogLanguage;
      const nextLanguage = gogLanguageSelect.value;
      currentGogLanguage = nextLanguage;
      applyGogLanguagePreference(nextLanguage);
      void updatePreference(
        { gogLanguage: nextLanguage },
        t('msgGogLanguageUpdated', 'GOG link language set to $1.', [
          getGogLanguageLabel(nextLanguage),
        ]),
        gogLanguageSelect,
        () => {
          currentGogLanguage = prevLanguage;
          applyGogLanguagePreference(prevLanguage);
        },
      );
    });
  }

  const autoUpdateToggle = document.getElementById('auto-update-toggle');
  if (autoUpdateToggle instanceof HTMLInputElement) {
    autoUpdateToggle.addEventListener('change', () => {
      void handleAutoUpdateChange(autoUpdateToggle);
    });
  }

  const potentialToggle = document.getElementById('include-potential-toggle');
  if (potentialToggle instanceof HTMLInputElement) {
    potentialToggle.addEventListener('change', () => {
      const enabled = potentialToggle.checked;
      void updatePreference(
        { includePotentialMatches: enabled },
        enabled
          ? t('msgPotentialEnabled', 'Potential matches enabled.')
          : t('msgPotentialDisabled', 'Potential matches disabled.'),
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
        enabled
          ? t('msgReferralEnabled', 'Referral link tags enabled.')
          : t('msgReferralDisabled', 'Referral link tags disabled.'),
        referralToggle,
        () => {
          referralToggle.checked = !enabled;
        },
      );
    });
  }

  void loadInitialStatus();
});
