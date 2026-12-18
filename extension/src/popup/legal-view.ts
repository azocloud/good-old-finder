import { getExtensionUrl } from '../browser-api.ts';
import { t } from '../i18n.ts';
import type {
  DataLicenseInfo,
  DataSourceLicenseEntry,
  LibraryLicenseEntry,
  LicensesBundle,
  ProjectLicenseInfo,
  ThirdPartyServiceEntry,
} from '../types.ts';

export const BUNDLED_LICENSES_PATH = 'data/licenses.json';

export interface LegalLoaderDeps {
  getExtensionUrl: (path: string) => string;
  fetchFn: typeof fetch;
}

const defaultLegalDeps: LegalLoaderDeps = {
  getExtensionUrl,
  fetchFn: (input, init) => globalThis.fetch(input, init),
};

function isPlainObject(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value);
}

function isStringArray(value: unknown): value is string[] {
  return Array.isArray(value) && value.every((item) => typeof item === 'string');
}

function isProjectLicenseInfo(value: unknown): value is ProjectLicenseInfo {
  if (!isPlainObject(value)) {
    return false;
  }
  return (
    typeof value.name === 'string' &&
    typeof value.license === 'string' &&
    typeof value.repository === 'string' &&
    typeof value.notice === 'string' &&
    typeof value.license_text === 'string'
  );
}

function isDataLicenseInfo(value: unknown): value is DataLicenseInfo {
  if (!isPlainObject(value)) {
    return false;
  }
  return (
    typeof value.name === 'string' &&
    typeof value.scope === 'string' &&
    typeof value.license === 'string' &&
    typeof value.url === 'string' &&
    typeof value.license_url === 'string' &&
    typeof value.attribution === 'string' &&
    typeof value.license_text === 'string'
  );
}

function isDataSourceLicenseEntry(value: unknown): value is DataSourceLicenseEntry {
  if (!isPlainObject(value)) {
    return false;
  }
  return (
    typeof value.name === 'string' &&
    typeof value.role === 'string' &&
    typeof value.license === 'string' &&
    typeof value.url === 'string' &&
    typeof value.license_url === 'string' &&
    typeof value.attribution === 'string' &&
    typeof value.license_text === 'string'
  );
}

function isLibraryLicenseEntry(value: unknown): value is LibraryLicenseEntry {
  if (!isPlainObject(value)) {
    return false;
  }
  return (
    typeof value.name === 'string' &&
    typeof value.version === 'string' &&
    typeof value.scope === 'string' &&
    typeof value.license === 'string' &&
    (value.repository === null || typeof value.repository === 'string') &&
    typeof value.license_text === 'string'
  );
}

function isThirdPartyServiceEntry(value: unknown): value is ThirdPartyServiceEntry {
  if (!isPlainObject(value)) {
    return false;
  }
  return (
    typeof value.name === 'string' &&
    (value.badge === undefined || typeof value.badge === 'string') &&
    typeof value.purpose === 'string' &&
    typeof value.data_protection === 'string' &&
    typeof value.url === 'string' &&
    typeof value.privacy_policy_url === 'string'
  );
}

export function validateLicensesBundle(raw: unknown): LicensesBundle | null {
  if (!isPlainObject(raw)) {
    return null;
  }
  if (typeof raw.version !== 'number' || typeof raw.generated_at !== 'string') {
    return null;
  }
  if (
    !isProjectLicenseInfo(raw.project) ||
    !isDataLicenseInfo(raw.data_license) ||
    !isStringArray(raw.disclaimers)
  ) {
    return null;
  }
  if (
    !Array.isArray(raw.third_party_services) ||
    !raw.third_party_services.every((entry) => isThirdPartyServiceEntry(entry))
  ) {
    return null;
  }
  if (
    !Array.isArray(raw.data_sources) ||
    !raw.data_sources.every((entry) => isDataSourceLicenseEntry(entry))
  ) {
    return null;
  }
  if (
    !Array.isArray(raw.libraries) ||
    !raw.libraries.every((entry) => isLibraryLicenseEntry(entry))
  ) {
    return null;
  }

  return {
    version: raw.version,
    generated_at: raw.generated_at,
    project: raw.project,
    data_license: raw.data_license,
    disclaimers: raw.disclaimers,
    third_party_services: raw.third_party_services,
    data_sources: raw.data_sources,
    libraries: raw.libraries,
  };
}

export function isSafeHttpsUrl(rawUrl: string | null | undefined): rawUrl is string {
  if (!rawUrl || typeof rawUrl !== 'string') {
    return false;
  }
  let parsed: URL;
  try {
    parsed = new URL(rawUrl);
  } catch {
    return false;
  }
  if (parsed.protocol !== 'https:') {
    return false;
  }
  return parsed.username === '' && parsed.password === '';
}

function createSafeLink(
  doc: Document,
  url: string,
  label: string,
  accessibleLabel: string,
): HTMLAnchorElement {
  const link = doc.createElement('a');
  link.className = 'gof-legal-link';
  link.href = url;
  link.target = '_blank';
  link.rel = 'noopener noreferrer';
  link.textContent = label;
  link.setAttribute('aria-label', accessibleLabel);
  return link;
}

function createLicenseDetails(doc: Document, ownerName: string, licenseText: string): HTMLDetailsElement {
  const details = doc.createElement('details');
  details.className = 'gof-license-details';

  const summary = doc.createElement('summary');
  summary.textContent = t('legalViewFullLicense', 'View full license text');
  summary.setAttribute(
    'aria-label',
    t('legalViewFullLicenseAria', 'View full license text for $1', [ownerName]),
  );

  const pre = doc.createElement('pre');
  pre.className = 'gof-license-text';
  pre.textContent =
    licenseText.trim().length > 0
      ? licenseText
      : t('legalLicenseUnavailable', 'License text unavailable.');

  details.append(summary, pre);
  return details;
}

function createSectionHeading(doc: Document, title: string): HTMLHeadingElement {
  const heading = doc.createElement('h2');
  heading.className = 'gof-legal-heading';
  heading.textContent = title;
  return heading;
}

function createBadge(doc: Document, text: string): HTMLSpanElement {
  const badge = doc.createElement('span');
  badge.className = 'gof-license-badge';
  badge.textContent = text;
  return badge;
}

function renderDisclaimersSection(
  doc: Document,
  disclaimers: string[],
  repositoryUrl: string,
): HTMLElement {
  const section = doc.createElement('section');
  section.className = 'gof-legal-section';
  section.appendChild(createSectionHeading(doc, t('legalHeadingDisclaimers', 'Disclaimers')));

  const list = doc.createElement('ul');
  list.className = 'gof-disclaimer-list';
  for (const disclaimer of disclaimers) {
    const item = doc.createElement('li');
    item.textContent = disclaimer;
    list.appendChild(item);
  }
  if (isSafeHttpsUrl(repositoryUrl)) {
    const repoItem = doc.createElement('li');
    const repoLabel = doc.createElement('span');
    repoLabel.textContent = t('legalSourceCodeLabel', 'Source code & issues: ');
    const repoLink = createSafeLink(
      doc,
      repositoryUrl,
      t('legalGithubRepoText', 'GitHub Repository (azocloud/good-old-finder)'),
      t('legalGithubRepoAria', 'Good Old Finder GitHub repository (opens in new tab)'),
    );
    repoItem.append(repoLabel, repoLink);
    list.appendChild(repoItem);
  }
  section.appendChild(list);
  return section;
}

function renderDataSourcesSection(doc: Document, dataSources: DataSourceLicenseEntry[]): HTMLElement {
  const section = doc.createElement('section');
  section.className = 'gof-legal-section';
  section.appendChild(
    createSectionHeading(doc, t('legalHeadingDataSources', 'Data Sources & Attribution')),
  );

  const list = doc.createElement('ul');
  list.className = 'gof-legal-list';

  for (const source of dataSources) {
    const item = doc.createElement('li');
    item.className = 'gof-legal-card';

    const header = doc.createElement('div');
    header.className = 'gof-legal-card-header';
    const name = doc.createElement('strong');
    name.textContent = source.name;
    header.append(name, createBadge(doc, source.license));
    item.appendChild(header);

    const role = doc.createElement('p');
    role.className = 'gof-legal-role';
    role.textContent = source.role;
    item.appendChild(role);

    const attribution = doc.createElement('p');
    attribution.className = 'gof-legal-attribution';
    attribution.textContent = source.attribution;
    item.appendChild(attribution);

    const linksRow = doc.createElement('div');
    linksRow.className = 'gof-legal-links';
    if (isSafeHttpsUrl(source.url)) {
      linksRow.appendChild(
        createSafeLink(
          doc,
          source.url,
          t('legalLinkSource', 'Source'),
          t('legalLinkSourceAria', 'Source for $1 (opens in new tab)', [source.name]),
        ),
      );
    }
    if (isSafeHttpsUrl(source.license_url)) {
      linksRow.appendChild(
        createSafeLink(
          doc,
          source.license_url,
          t('legalLinkOfficialLicense', 'Official $1', [source.license]),
          t('legalLinkOfficialLicenseAria', 'Official $1 license for $2 (opens in new tab)', [
            source.license,
            source.name,
          ]),
        ),
      );
    }
    if (linksRow.childElementCount > 0) {
      item.appendChild(linksRow);
    }

    item.appendChild(createLicenseDetails(doc, source.name, source.license_text));
    list.appendChild(item);
  }

  section.appendChild(list);
  return section;
}

function renderProjectSection(doc: Document, project: ProjectLicenseInfo): HTMLElement {
  const section = doc.createElement('section');
  section.className = 'gof-legal-section';
  section.appendChild(createSectionHeading(doc, t('legalHeadingProjectLicense', 'Project License')));

  const card = doc.createElement('div');
  card.className = 'gof-legal-card';

  const header = doc.createElement('div');
  header.className = 'gof-legal-card-header';
  const name = doc.createElement('strong');
  name.textContent = project.name;
  header.append(name, createBadge(doc, project.license));
  card.appendChild(header);

  const notice = doc.createElement('p');
  notice.className = 'gof-legal-notice';
  notice.textContent = project.notice;
  card.appendChild(notice);

  if (isSafeHttpsUrl(project.repository)) {
    const linksRow = doc.createElement('div');
    linksRow.className = 'gof-legal-links';
    linksRow.appendChild(
      createSafeLink(
        doc,
        project.repository,
        t('legalLinkRepository', 'Repository'),
        t('legalLinkRepositoryAria', 'Repository for $1 (opens in new tab)', [project.name]),
      ),
    );
    card.appendChild(linksRow);
  }

  card.appendChild(createLicenseDetails(doc, project.name, project.license_text));
  section.appendChild(card);
  return section;
}

function renderDataLicenseSection(doc: Document, dataLicense: DataLicenseInfo): HTMLElement {
  const section = doc.createElement('section');
  section.className = 'gof-legal-section';
  section.appendChild(createSectionHeading(doc, t('legalHeadingDataLicense', 'Data License')));

  const card = doc.createElement('div');
  card.className = 'gof-legal-card';

  const header = doc.createElement('div');
  header.className = 'gof-legal-card-header';
  const name = doc.createElement('strong');
  name.textContent = dataLicense.name;
  header.append(name, createBadge(doc, dataLicense.license));
  card.appendChild(header);

  const scope = doc.createElement('p');
  scope.className = 'gof-legal-role';
  scope.textContent = dataLicense.scope;
  card.appendChild(scope);

  const attribution = doc.createElement('p');
  attribution.className = 'gof-legal-attribution';
  attribution.textContent = dataLicense.attribution;
  card.appendChild(attribution);

  const linksRow = doc.createElement('div');
  linksRow.className = 'gof-legal-links';
  if (isSafeHttpsUrl(dataLicense.url)) {
    linksRow.appendChild(
      createSafeLink(
        doc,
        dataLicense.url,
        t('legalLinkSource', 'Source'),
        t('legalLinkSourceAria', 'Source for $1 (opens in new tab)', [dataLicense.name]),
      ),
    );
  }
  if (isSafeHttpsUrl(dataLicense.license_url)) {
    linksRow.appendChild(
      createSafeLink(
        doc,
        dataLicense.license_url,
        t('legalLinkOfficialLicense', 'Official $1', [dataLicense.license]),
        t('legalLinkOfficialLicenseAria', 'Official $1 license for $2 (opens in new tab)', [
          dataLicense.license,
          dataLicense.name,
        ]),
      ),
    );
  }
  if (linksRow.childElementCount > 0) {
    card.appendChild(linksRow);
  }

  card.appendChild(createLicenseDetails(doc, dataLicense.name, dataLicense.license_text));
  section.appendChild(card);
  return section;
}

function renderLibrariesSection(doc: Document, libraries: LibraryLicenseEntry[]): HTMLElement {
  const section = doc.createElement('section');
  section.className = 'gof-legal-section';
  section.appendChild(createSectionHeading(doc, t('legalHeadingUsedLibraries', 'Used Libraries')));

  const details = doc.createElement('details');
  details.className = 'gof-libraries-details';

  const summary = doc.createElement('summary');
  summary.className = 'gof-libraries-summary';
  summary.textContent = t('legalShowUsedLibraries', 'Show used libraries ($1)', [
    String(libraries.length),
  ]);
  details.appendChild(summary);

  const list = doc.createElement('ul');
  list.className = 'gof-legal-list';

  for (const lib of libraries) {
    const item = doc.createElement('li');
    item.className = 'gof-legal-card gof-library-card';

    const header = doc.createElement('div');
    header.className = 'gof-legal-card-header';

    const titleGroup = doc.createElement('span');
    titleGroup.className = 'gof-lib-title';
    const name = doc.createElement('strong');
    name.textContent = lib.name;
    const version = doc.createElement('span');
    version.className = 'gof-lib-version';
    version.textContent = `v${lib.version}`;
    titleGroup.append(name, version);

    header.append(titleGroup, createBadge(doc, lib.license));
    item.appendChild(header);

    const meta = doc.createElement('div');
    meta.className = 'gof-lib-meta';
    const scope = doc.createElement('span');
    scope.className = 'gof-lib-scope';
    scope.textContent = lib.scope;
    meta.appendChild(scope);

    if (isSafeHttpsUrl(lib.repository)) {
      meta.appendChild(
        createSafeLink(
          doc,
          lib.repository,
          t('legalLinkRepository', 'Repository'),
          t('legalLinkRepositoryAria', 'Repository for $1 (opens in new tab)', [lib.name]),
        ),
      );
    }
    item.appendChild(meta);

    item.appendChild(createLicenseDetails(doc, lib.name, lib.license_text));
    list.appendChild(item);
  }

  details.appendChild(list);
  section.appendChild(details);
  return section;
}

function renderThirdPartyServicesSection(
  doc: Document,
  services: ThirdPartyServiceEntry[],
): HTMLElement {
  const section = doc.createElement('section');
  section.className = 'gof-legal-section';
  section.appendChild(
    createSectionHeading(doc, t('legalHeadingThirdParty', 'Third-Party Services & Data Protection')),
  );

  const list = doc.createElement('ul');
  list.className = 'gof-legal-list';

  for (const service of services) {
    const item = doc.createElement('li');
    item.className = 'gof-legal-card';

    const header = doc.createElement('div');
    header.className = 'gof-legal-card-header';
    const name = doc.createElement('strong');
    name.textContent = service.name;
    const badgeLabel = service.badge ?? 'CDN';
    header.append(name, createBadge(doc, badgeLabel));
    item.appendChild(header);

    const purpose = doc.createElement('p');
    purpose.className = 'gof-legal-role';
    purpose.textContent = service.purpose;
    item.appendChild(purpose);

    const dataProtection = doc.createElement('p');
    dataProtection.className = 'gof-legal-attribution';
    dataProtection.textContent = service.data_protection;
    item.appendChild(dataProtection);

    const linksRow = doc.createElement('div');
    linksRow.className = 'gof-legal-links';
    if (isSafeHttpsUrl(service.url)) {
      linksRow.appendChild(
        createSafeLink(
          doc,
          service.url,
          t('legalLinkWebsite', 'Website'),
          t('legalLinkWebsiteAria', 'Website for $1 (opens in new tab)', [service.name]),
        ),
      );
    }
    if (isSafeHttpsUrl(service.privacy_policy_url)) {
      linksRow.appendChild(
        createSafeLink(
          doc,
          service.privacy_policy_url,
          t('legalLinkTermsPrivacy', 'Terms & Privacy Policy'),
          t('legalLinkTermsPrivacyAria', 'Terms and Privacy Policy for $1 (opens in new tab)', [
            service.name,
          ]),
        ),
      );
    }
    if (linksRow.childElementCount > 0) {
      item.appendChild(linksRow);
    }

    list.appendChild(item);
  }

  section.appendChild(list);
  return section;
}

export function renderLicensesBundle(
  container: HTMLElement,
  bundle: LicensesBundle,
  doc: Document = container.ownerDocument,
): void {
  const fragment = doc.createDocumentFragment();
  fragment.appendChild(
    renderDisclaimersSection(doc, bundle.disclaimers, bundle.project.repository),
  );
  fragment.appendChild(renderThirdPartyServicesSection(doc, bundle.third_party_services));
  fragment.appendChild(renderDataSourcesSection(doc, bundle.data_sources));
  fragment.appendChild(renderProjectSection(doc, bundle.project));
  fragment.appendChild(renderDataLicenseSection(doc, bundle.data_license));
  fragment.appendChild(renderLibrariesSection(doc, bundle.libraries));
  container.replaceChildren(fragment);
}

export async function loadLegalNotices(
  container: HTMLElement,
  deps: Partial<LegalLoaderDeps> = {},
): Promise<LicensesBundle | null> {
  const doc = container.ownerDocument;
  const resolvedDeps: LegalLoaderDeps = {
    getExtensionUrl: deps.getExtensionUrl ?? defaultLegalDeps.getExtensionUrl,
    fetchFn: deps.fetchFn ?? defaultLegalDeps.fetchFn,
  };

  const loading = doc.createElement('p');
  loading.className = 'gof-legal-loading';
  loading.textContent = t('legalLoading', 'Loading license information…');
  container.replaceChildren(loading);

  try {
    const url = resolvedDeps.getExtensionUrl(BUNDLED_LICENSES_PATH);
    const response = await resolvedDeps.fetchFn(url);
    if (!response.ok) {
      throw new Error(`HTTP ${response.status}`);
    }
    const raw: unknown = await response.json();
    const bundle = validateLicensesBundle(raw);
    if (!bundle) {
      throw new Error(t('legalErrorInvalidFormat', 'Invalid license bundle format.'));
    }
    renderLicensesBundle(container, bundle, doc);
    return bundle;
  } catch (error) {
    const alertBox = doc.createElement('div');
    alertBox.className = 'gof-legal-error';
    alertBox.setAttribute('role', 'alert');

    const title = doc.createElement('p');
    title.className = 'gof-legal-error-title';
    title.textContent = t('legalErrorTitle', 'Unable to load bundled license information.');

    const detail = doc.createElement('p');
    detail.className = 'gof-legal-error-detail';
    const reason =
      error instanceof Error && error.message
        ? error.message
        : t('legalErrorUnknown', 'Unknown error.');
    detail.textContent = t(
      'legalErrorDetail',
      'Please inspect LICENSE and NOTICE in the extension package ($1).',
      [reason],
    );

    alertBox.append(title, detail);
    container.replaceChildren(alertBox);
    return null;
  }
}
