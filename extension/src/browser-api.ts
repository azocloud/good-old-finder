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

export interface BrowserRuntime {
  getURL(path: string): string;
  sendMessage(message: unknown): Promise<unknown>;
  onMessage: RuntimeMessageEvent;
  lastError?: { message?: string };
}

export interface BrowserApi {
  runtime: BrowserRuntime;
  storage: {
    local: StorageLocalArea;
  };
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
        }
      } catch (error) {
        const messageText = error instanceof Error ? error.message : 'Unexpected extension error';
        sendResponse({ ok: false, error: messageText } satisfies RuntimeResponse);
      }
    })();
    return true;
  });
}
