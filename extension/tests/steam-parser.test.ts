import { describe, expect, it } from 'vitest';
import { extractSteamAppId, isSafeGogUrl } from '../src/steam-parser.ts';

describe('extractSteamAppId', () => {
  it('extracts app ID from canonical Steam app URLs', () => {
    expect(extractSteamAppId('https://store.steampowered.com/app/292030')).toBe('292030');
    expect(extractSteamAppId('https://store.steampowered.com/app/292030/')).toBe('292030');
    expect(
      extractSteamAppId('https://store.steampowered.com/app/1091500/Cyberpunk_2077/?snr=1_5_9__205'),
    ).toBe('1091500');
  });

  it('rejects non-https, non-store hosts, and non-app paths', () => {
    expect(extractSteamAppId('http://store.steampowered.com/app/292030')).toBeNull();
    expect(extractSteamAppId('https://steamcommunity.com/app/292030')).toBeNull();
    expect(extractSteamAppId('https://evil-store.steampowered.com/app/292030')).toBeNull();
    expect(extractSteamAppId('https://store.steampowered.com/bundle/292030')).toBeNull();
    expect(extractSteamAppId('https://store.steampowered.com/app/0')).toBeNull();
    expect(extractSteamAppId('https://store.steampowered.com/app/not-a-number')).toBeNull();
    expect(extractSteamAppId('not a url')).toBeNull();
    expect(extractSteamAppId('')).toBeNull();
  });
});

describe('isSafeGogUrl', () => {
  it('accepts https URLs on gog.com and www.gog.com', () => {
    expect(isSafeGogUrl('https://www.gog.com/en/game/the_witcher_3_wild_hunt')).toBe(true);
    expect(isSafeGogUrl('https://gog.com/game/cyberpunk_2077')).toBe(true);
    expect(isSafeGogUrl('https://WWW.GOG.COM/en/game/hollow_knight')).toBe(true);
  });

  it('rejects insecure schemes, credentials, and lookalike domains', () => {
    expect(isSafeGogUrl('http://www.gog.com/en/game/the_witcher_3_wild_hunt')).toBe(false);
    expect(isSafeGogUrl('javascript:alert(1)')).toBe(false);
    expect(isSafeGogUrl('data:text/html,<script>alert(1)</script>')).toBe(false);
    expect(isSafeGogUrl('https://evil.gog.com/game/witcher')).toBe(false);
    expect(isSafeGogUrl('https://gog.com.evil.com/game/witcher')).toBe(false);
    expect(isSafeGogUrl('https://user:pass@www.gog.com/game/witcher')).toBe(false);
    expect(isSafeGogUrl('not-a-url')).toBe(false);
    expect(isSafeGogUrl('')).toBe(false);
  });
});
