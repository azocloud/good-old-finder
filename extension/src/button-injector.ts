import { t } from './i18n.ts';
import { isSafeGogUrl } from './steam-parser.ts';
import type { GogMatch } from './types.ts';

const PURCHASE_SELECTORS = [
  '.game_area_purchase_game:not(.demo_above_purchase) .game_purchase_action',
  '.game_purchase_action',
  '.game_area_purchase_game',
] as const;

const BUTTON_MARKER_ATTR = 'data-gof-gog-button';
const WRAPPER_MARKER_ATTR = 'data-gof-gog-wrapper';

export function findPurchaseContainer(doc: Document): Element | null {
  for (const selector of PURCHASE_SELECTORS) {
    const el = doc.querySelector(selector);
    if (el) {
      return el;
    }
  }
  return null;
}

function createExternalIconSvg(doc: Document): SVGSVGElement {
  const svgNs = 'http://www.w3.org/2000/svg';
  const svg = doc.createElementNS(svgNs, 'svg');
  svg.setAttribute('class', 'gof-gog-icon');
  svg.setAttribute('viewBox', '0 0 16 16');
  svg.setAttribute('width', '14');
  svg.setAttribute('height', '14');
  svg.setAttribute('aria-hidden', 'true');
  svg.setAttribute('focusable', 'false');

  const path = doc.createElementNS(svgNs, 'path');
  path.setAttribute('fill', 'currentColor');
  path.setAttribute(
    'd',
    'M9.5 2a.75.75 0 0 0 0 1.5h2.19L6.97 8.22a.75.75 0 1 0 1.06 1.06l4.72-4.72V6.75a.75.75 0 0 0 1.5 0V2.75A.75.75 0 0 0 13.5 2h-4ZM3.75 4A1.75 1.75 0 0 0 2 5.75v6.5C2 13.216 2.784 14 3.75 14h6.5A1.75 1.75 0 0 0 12 12.25V9.5a.75.75 0 0 0-1.5 0v2.75a.25.25 0 0 1-.25.25h-6.5a.25.25 0 0 1-.25-.25v-6.5a.25.25 0 0 1 .25-.25H6.5a.75.75 0 0 0 0-1.5H3.75Z',
  );
  svg.appendChild(path);
  return svg;
}

export function injectGogButton(doc: Document, match: GogMatch | null | undefined): boolean {
  if (!match || !isSafeGogUrl(match.url)) {
    return false;
  }

  if (doc.querySelector(`[${BUTTON_MARKER_ATTR}]`)) {
    return false;
  }

  const container = findPurchaseContainer(doc);
  if (!container) {
    return false;
  }

  const isPotential = match.tier === 'potential';
  const link = doc.createElement('a');
  link.className = isPotential ? 'gof-gog-btn gof-gog-btn--potential' : 'gof-gog-btn';
  link.href = match.url;
  link.target = '_blank';
  link.rel = 'noopener noreferrer';
  link.setAttribute(BUTTON_MARKER_ATTR, 'true');
  link.setAttribute('data-gof-match-tier', isPotential ? 'potential' : 'primary');
  if (isPotential) {
    const cautionNote = t(
      'btnPotentialCaution',
      'Lower-confidence AI-verified GOG match — verify edition on GOG',
    );
    link.title = cautionNote;
    link.setAttribute(
      'aria-label',
      t('btnPotentialAriaLabel', 'Possibly on GOG (potential match, opens in a new tab)'),
    );
    link.setAttribute('aria-description', cautionNote);
  }

  const label = doc.createElement('span');
  label.className = 'gof-gog-label';
  label.textContent = isPotential
    ? t('btnPossiblyOnGog', 'Possibly on GOG')
    : t('btnAvailableOnGog', 'Available on GOG');

  const srNote = doc.createElement('span');
  srNote.className = 'gof-sr-only';
  srNote.textContent = t('btnOpensInNewTabSr', ' (opens in a new tab)');

  link.appendChild(label);
  link.appendChild(createExternalIconSvg(doc));
  link.appendChild(srNote);

  const wrapper = doc.createElement('div');
  wrapper.className = 'gof-gog-action-bg';
  wrapper.setAttribute(WRAPPER_MARKER_ATTR, 'true');
  wrapper.appendChild(link);

  const existingActionBg = container.querySelector(':scope > .game_purchase_action_bg');
  if (existingActionBg) {
    container.insertBefore(wrapper, existingActionBg);
  } else {
    container.appendChild(wrapper);
  }
  return true;
}
