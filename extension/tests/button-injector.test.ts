// @vitest-environment jsdom
import { beforeEach, describe, expect, it } from 'vitest';
import { injectGogButton } from '../src/button-injector.ts';

const STEAM_PAGE_FIXTURE = `
  <div id="game_area_purchase">
    <div class="game_area_purchase_game demo_above_purchase">
      <h1>Download Demo</h1>
      <div class="game_purchase_action">
        <div class="game_purchase_action_bg">
          <div class="btn_addtocart"><a class="btn_green_steamui"><span>Download</span></a></div>
        </div>
      </div>
    </div>
    <div class="game_area_purchase_game">
      <div class="game_area_purchase_platform">
        <span class="platform_img win"></span>
        <span class="platform_img mac"></span>
        <span class="platform_img linux"></span>
      </div>
      <h1>Buy The Witcher 3: Wild Hunt</h1>
      <div class="game_purchase_action">
        <div class="game_purchase_action_bg">
          <div class="game_purchase_price price">$39.99</div>
          <div class="btn_addtocart">
            <a class="btn_green_steamui btn_medium" href="#"><span>Add to Cart</span></a>
          </div>
        </div>
      </div>
    </div>
  </div>
`;

describe('injectGogButton', () => {
  beforeEach(() => {
    document.body.innerHTML = STEAM_PAGE_FIXTURE;
  });

  it('injects an accessible, safe GOG link in the primary purchase block (skipping demo)', () => {
    const match = {
      gog_id: '1207664643',
      url: 'https://www.gog.com/en/game/the_witcher_3_wild_hunt',
    };

    const injected = injectGogButton(document, match);
    expect(injected).toBe(true);

    const buttons = document.querySelectorAll<HTMLAnchorElement>('[data-gof-gog-button]');
    expect(buttons).toHaveLength(1);

    const btn = buttons[0];
    expect(btn).toBeDefined();
    expect(btn?.tagName).toBe('A');
    expect(btn?.classList.contains('gof-gog-btn')).toBe(true);
    expect(btn?.classList.contains('gof-gog-btn--potential')).toBe(false);
    expect(btn?.getAttribute('data-gof-match-tier')).toBe('primary');
    expect(btn?.href).toBe(match.url);
    expect(btn?.target).toBe('_blank');
    expect(btn?.rel).toBe('noopener noreferrer');
    expect(btn?.textContent).toContain('Available on GOG');

    const wrappers = document.querySelectorAll<HTMLDivElement>('.gof-gog-action-bg[data-gof-gog-wrapper="true"]');
    expect(wrappers).toHaveLength(1);
    const wrapper = wrappers[0];
    expect(wrapper).toBeDefined();
    expect(btn?.parentElement).toBe(wrapper);
    expect(wrapper?.nextElementSibling?.classList.contains('game_purchase_action_bg')).toBe(true);

    const demoBlock = document.querySelector('.demo_above_purchase');
    expect(demoBlock?.querySelector('[data-gof-gog-button]')).toBeNull();
    expect(demoBlock?.querySelector('[data-gof-gog-wrapper]')).toBeNull();

    const primaryBlock = document.querySelector('.game_area_purchase_game:not(.demo_above_purchase)');
    expect(primaryBlock?.querySelector('.game_purchase_action > .gof-gog-action-bg')).toBe(wrapper);
    expect(primaryBlock?.querySelector('[data-gof-gog-button]')).toBe(btn);
  });

  it('is idempotent when called multiple times', () => {
    const match = {
      gog_id: '1207664643',
      url: 'https://www.gog.com/en/game/the_witcher_3_wild_hunt',
    };

    expect(injectGogButton(document, match)).toBe(true);
    expect(injectGogButton(document, match)).toBe(false);
    expect(document.querySelectorAll('[data-gof-gog-button]')).toHaveLength(1);
    expect(document.querySelectorAll('[data-gof-gog-wrapper]')).toHaveLength(1);
  });

  it('makes zero DOM changes when unmatched or given an unsafe URL', () => {
    const initialHtml = document.body.innerHTML;

    expect(injectGogButton(document, null)).toBe(false);
    expect(document.body.innerHTML).toBe(initialHtml);

    expect(
      injectGogButton(document, {
        gog_id: '999',
        url: 'javascript:alert(1)',
      }),
    ).toBe(false);
    expect(document.body.innerHTML).toBe(initialHtml);

    expect(
      injectGogButton(document, {
        gog_id: '999',
        url: 'https://evil-gog.com/game/test',
      }),
    ).toBe(false);
    expect(document.body.innerHTML).toBe(initialHtml);
  });

  it('supports fallback purchase selectors when primary container differs', () => {
    document.body.innerHTML = `<div class="game_area_purchase_game"><span>Buy Now</span></div>`;
    const match = {
      gog_id: '1423049311',
      url: 'https://www.gog.com/en/game/cyberpunk_2077',
    };

    expect(injectGogButton(document, match)).toBe(true);
    expect(document.querySelectorAll('[data-gof-gog-button]')).toHaveLength(1);
    const wrapper = document.querySelector<HTMLDivElement>('.gof-gog-action-bg[data-gof-gog-wrapper="true"]');
    expect(wrapper?.parentElement?.classList.contains('game_area_purchase_game')).toBe(true);
    expect(wrapper?.nextElementSibling).toBeNull();
  });

  it('renders distinct label and styling for potential matches inside the Steam-aligned wrapper', () => {
    const match = {
      gog_id: '999000',
      url: 'https://www.gog.com/en/game/potential_match_game',
      tier: 'potential' as const,
    };

    expect(injectGogButton(document, match)).toBe(true);
    const wrapper = document.querySelector<HTMLDivElement>('.gof-gog-action-bg[data-gof-gog-wrapper="true"]');
    const btn = document.querySelector<HTMLAnchorElement>('[data-gof-gog-button]');
    expect(wrapper).toBeDefined();
    expect(btn?.parentElement).toBe(wrapper);
    expect(wrapper?.nextElementSibling?.classList.contains('game_purchase_action_bg')).toBe(true);
    expect(btn?.classList.contains('gof-gog-btn--potential')).toBe(true);
    expect(btn?.getAttribute('data-gof-match-tier')).toBe('potential');
    expect(btn?.getAttribute('aria-description')).toContain('Lower-confidence');
    expect(btn?.textContent).toContain('Possibly on GOG');
    expect(btn?.rel).toBe('noopener noreferrer');
  });
});
