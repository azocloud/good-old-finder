import { sendRuntimeMessage } from './browser-api.ts';
import { injectGogButton } from './button-injector.ts';
import { extractSteamAppId } from './steam-parser.ts';
import type { LookupAppResponse } from './types.ts';

async function initContentScript(): Promise<void> {
  const appId = extractSteamAppId(window.location.href);
  if (!appId) {
    return;
  }

  try {
    const response = await sendRuntimeMessage<LookupAppResponse>({
      type: 'LOOKUP_APP',
      appId,
    });
    if (!response?.ok || !response.match) {
      return;
    }

    const matchedGame = response.match;
    requestAnimationFrame(() => {
      injectGogButton(document, matchedGame);
    });
  } catch {
    // Keep Steam page untouched if the background worker is unavailable.
  }
}

void initContentScript();
