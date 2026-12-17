import { describe, expect, it } from 'vitest';
import {
  GOG_LANGUAGES,
  extractSteamAppId,
  formatGogButtonUrl,
  isGogLanguage,
  isSafeGogUrl,
} from '../src/steam-parser.ts';
import type { GogLanguage } from '../src/types.ts';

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

describe('isGogLanguage', () => {
  it('accepts all supported GOG language codes and rejects unsupported values', () => {
    expect(GOG_LANGUAGES).toEqual(['en', 'de', 'pl', 'fr', 'ru', 'zh', 'es']);
    for (const lang of GOG_LANGUAGES) {
      expect(isGogLanguage(lang)).toBe(true);
    }
    expect(isGogLanguage('DE')).toBe(false);
    expect(isGogLanguage('en-US')).toBe(false);
    expect(isGogLanguage('ja')).toBe(false);
    expect(isGogLanguage('')).toBe(false);
    expect(isGogLanguage(null)).toBe(false);
    expect(isGogLanguage(123)).toBe(false);
  });
});

describe('formatGogButtonUrl', () => {
  it('returns plain GOG URL unchanged when referral links are disabled and language is en', () => {
    const url = 'https://www.gog.com/en/game/the_witcher_3_wild_hunt';
    expect(formatGogButtonUrl(url, false)).toBe(url);
    expect(formatGogButtonUrl(url, false, 'en')).toBe(url);
  });

  it('rewrites the leading /en/ path segment to the selected GOG language', () => {
    const base = 'https://www.gog.com/en/game/dustborn';
    for (const lang of ['de', 'pl', 'fr', 'ru', 'zh', 'es'] as const) {
      expect(formatGogButtonUrl(base, false, lang)).toBe(`https://www.gog.com/${lang}/game/dustborn`);
    }

    // Only replaces the leading locale segment, preserving slug, query, and hash.
    expect(formatGogButtonUrl('https://www.gog.com/en/game/en_broken_en?foo=1#details', false, 'de')).toBe(
      'https://www.gog.com/de/game/en_broken_en?foo=1#details',
    );
    expect(formatGogButtonUrl('https://www.gog.com/EN/game/dustborn', false, 'fr')).toBe(
      'https://www.gog.com/fr/game/dustborn',
    );
    // Leaves non-/en/ GOG URLs untouched.
    expect(formatGogButtonUrl('https://www.gog.com/game/cyberpunk_2077', false, 'de')).toBe(
      'https://www.gog.com/game/cyberpunk_2077',
    );
    // Falls back safely to en if an unsupported language value is passed.
    expect(formatGogButtonUrl(base, false, 'invalid' as GogLanguage)).toBe(base);
  });

  it('appends opt-in UTM referral parameters and preserves selected GOG language', () => {
    expect(formatGogButtonUrl('https://www.gog.com/en/game/the_witcher_3_wild_hunt', true)).toBe(
      'https://www.gog.com/en/game/the_witcher_3_wild_hunt?utm_source=gof-good-old-finder-extension&utm_medium=referral',
    );
    expect(formatGogButtonUrl('https://www.gog.com/en/game/dustborn', true, 'de')).toBe(
      'https://www.gog.com/de/game/dustborn?utm_source=gof-good-old-finder-extension&utm_medium=referral',
    );
    expect(formatGogButtonUrl('https://www.gog.com/en/game/cyberpunk_2077?lang=en', true, 'pl')).toBe(
      'https://www.gog.com/pl/game/cyberpunk_2077?lang=en&utm_source=gof-good-old-finder-extension&utm_medium=referral',
    );
  });

  it('returns null for unsafe URLs regardless of referral toggle or language', () => {
    expect(formatGogButtonUrl('javascript:alert(1)', false)).toBeNull();
    expect(formatGogButtonUrl('javascript:alert(1)', false, 'de')).toBeNull();
    expect(formatGogButtonUrl('https://evil.gog.com/game/test', true, 'fr')).toBeNull();
  });
});
