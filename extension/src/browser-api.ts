import { t } from './i18n.ts';
import type { RuntimeRequest, RuntimeResponse } from './types.ts';

export interface MessageSender {
  id?: string;
  url?: string;
  tab?: { id?: number; url?: string };
}

export interface StorageLocalArea {
  get(keys: string | string[] | null): Promise<Record<string, unknown>>;
  set(items: Record<string, unknown>): Promise<void>;
}

export interface RuntimeMessageEvent {
  addListener(
    callback: (
      message: unknown,
      sender: MessageSender,
      sendResponse: (response?: unknown) => void,
    ) => boolean | Promise<unknown> | void,
  ): void;
}

export interface RuntimeInstalledDetails {
  reason: string;
  previousVersion?: string;
}

export interface RuntimeInstalledEvent {
  addListener(callback: (details: RuntimeInstalledDetails) => void): void;
}

export interface BrowserRuntime {
  getURL(path: string): string;
  getManifest?(): { version?: string };
  sendMessage(message: unknown): Promise<unknown>;
  onMessage: RuntimeMessageEvent;
  onInstalled?: RuntimeInstalledEvent;
  lastError?: { message?: string };
}

export interface BrowserTabs {
  create(createProperties: { url: string }): Promise<unknown> | void;
}

export const REMOTE_CATALOG_ORIGINS = ['https://cdn.jsdelivr.net/*'] as const;

export interface PermissionsQuery {
  permissions?: string[];
  origins?: string[];
}

export interface PermissionsEvent {
  addListener(callback: (permissions: PermissionsQuery) => void): void;
}

export interface BrowserPermissions {
  contains(permissions: PermissionsQuery): Promise<boolean> | boolean;
  request(permissions: PermissionsQuery): Promise<boolean> | boolean;
  remove?(permissions: PermissionsQuery): Promise<boolean> | boolean;
  onAdded?: PermissionsEvent;
  onRemoved?: PermissionsEvent;
}

export interface BrowserI18n {
  getMessage(messageName: string, substitutions?: string | string[]): string;
  getUILanguage?(): string;
}

export interface BrowserApi {
  runtime: BrowserRuntime;
  storage: {
    local: StorageLocalArea;
  };
  tabs?: BrowserTabs;
  permissions?: BrowserPermissions;
  i18n?: BrowserI18n;
}

declare global {
  var browser: BrowserApi | undefined;
  var chrome: BrowserApi | undefined;
}

export function getBrowserApi(): BrowserApi {
  const api = globalThis.browser ?? globalThis.chrome;
  if (!api?.runtime || !api?.storage?.local) {
    throw new Error('WebExtension runtime/storage API is unavailable in this context.');
  }
  return api;
}

export async function storageGet(keys: string[]): Promise<Record<string, unknown>> {
  const api = getBrowserApi();
  return api.storage.local.get(keys);
}

export async function storageSet(items: Record<string, unknown>): Promise<void> {
  const api = getBrowserApi();
  await api.storage.local.set(items);
}

export function getExtensionUrl(path: string): string {
  const api = getBrowserApi();
  return api.runtime.getURL(path);
}

export async function openExtensionTab(path: string): Promise<boolean> {
  try {
    const api = getBrowserApi();
    const url = api.runtime.getURL(path);
    if (api.tabs && typeof api.tabs.create === 'function') {
      await api.tabs.create({ url });
      return true;
    }
    if (typeof globalThis.open === 'function') {
      globalThis.open(url, '_blank', 'noopener,noreferrer');
      return true;
    }
    return false;
  } catch {
    return false;
  }
}

export function getExtensionVersion(): string {
  try {
    const api = getBrowserApi();
    const version = api.runtime.getManifest?.().version;
    return typeof version === 'string' && version.trim().length > 0 ? version.trim() : '0.0.0';
  } catch {
    return '0.0.0';
  }
}

export function includesRemoteCatalogOrigin(origins?: readonly string[]): boolean {
  if (!Array.isArray(origins)) {
    return false;
  }
  return origins.some(
    (origin) =>
      origin === '<all_urls>' ||
      origin === 'https://*/*' ||
      origin === '*://*/*' ||
      origin === 'https://cdn.jsdelivr.net/*' ||
      origin.startsWith('https://cdn.jsdelivr.net/'),
  );
}

export async function hasRemoteCatalogPermission(): Promise<boolean> {
  try {
    const api = getBrowserApi();
    if (!api.permissions || typeof api.permissions.contains !== 'function') {
      return false;
    }
    return Boolean(
      await api.permissions.contains({ origins: [...REMOTE_CATALOG_ORIGINS] }),
    );
  } catch {
    return false;
  }
}

export async function requestRemoteCatalogPermission(): Promise<boolean> {
  try {
    const api = getBrowserApi();
    if (!api.permissions || typeof api.permissions.request !== 'function') {
      return false;
    }
    // Must invoke permissions.request synchronously on the first turn to preserve the user gesture.
    return Boolean(
      await api.permissions.request({ origins: [...REMOTE_CATALOG_ORIGINS] }),
    );
  } catch {
    return false;
  }
}

export function registerPermissionsListeners(handlers: {
  onAdded?: (permissions: PermissionsQuery) => Promise<void> | void;
  onRemoved?: (permissions: PermissionsQuery) => Promise<void> | void;
}): void {
  const api = getBrowserApi();
  if (handlers.onAdded && api.permissions?.onAdded) {
    api.permissions.onAdded.addListener((permissions) => {
      void (async () => {
        try {
          await handlers.onAdded?.(permissions);
        } catch {
          // Ignore unexpected errors while handling permission grant events.
        }
      })();
    });
  }
  if (handlers.onRemoved && api.permissions?.onRemoved) {
    api.permissions.onRemoved.addListener((permissions) => {
      void (async () => {
        try {
          await handlers.onRemoved?.(permissions);
        } catch {
          // Ignore unexpected errors while handling permission revocation events.
        }
      })();
    });
  }
}

export function registerInstalledListener(
  handler: (details: RuntimeInstalledDetails) => Promise<void> | void,
): void {
  const api = getBrowserApi();
  api.runtime.onInstalled?.addListener((details) => {
    void (async () => {
      try {
        await handler(details);
      } catch {
        // Errors during background reseed are retried lazily on next lookup or status check.
      }
    })();
  });
}

export async function sendRuntimeMessage<TResponse = RuntimeResponse>(
  message: RuntimeRequest,
): Promise<TResponse> {
  const api = getBrowserApi();
  const response = await api.runtime.sendMessage(message);
  return response as TResponse;
}

export function registerMessageListener(
  handler: (message: unknown, sender: MessageSender) => Promise<RuntimeResponse | undefined>,
): void {
  const api = getBrowserApi();
  api.runtime.onMessage.addListener((message, sender, sendResponse) => {
    void (async () => {
      try {
        const response = await handler(message, sender);
        if (response !== undefined) {
          sendResponse(response);
        } else {
          sendResponse({
            ok: false,
            error: t('errorUnsupportedRequest', 'Unsupported extension request.'),
          } satisfies RuntimeResponse);
        }
      } catch (error) {
        const messageText =
          error instanceof Error
            ? error.message
            : t('errorUnexpected', 'Unexpected extension error');
        sendResponse({ ok: false, error: messageText } satisfies RuntimeResponse);
      }
    })();
    return true;
  });
}
