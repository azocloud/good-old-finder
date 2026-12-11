import { sendRuntimeMessage } from '../browser-api.ts';
import type { ExtensionStatus, StatusResponse } from '../types.ts';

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
      return 'Remote (GitHub)';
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
  const toggleEl = document.getElementById('include-potential-toggle');

  if (countEl) {
    countEl.textContent = status.indexedCount.toLocaleString();
  }
  if (potentialRow && potentialCountEl) {
    potentialRow.hidden = !status.includePotentialMatches;
    potentialCountEl.textContent = status.potentialIndexedCount.toLocaleString();
  }
  if (toggleEl instanceof HTMLInputElement) {
    toggleEl.checked = status.includePotentialMatches;
  }
  if (syncEl) {
    syncEl.textContent = formatTimestamp(status.lastSyncAt ?? status.generatedAt);
  }
  if (sourceEl) {
    sourceEl.textContent = formatSource(status);
  }
}

function setStatusMessage(text: string, isError = false): void {
  const msgEl = document.getElementById('status-message');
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
      setStatusMessage('');
    } else {
      setStatusMessage(response.error, true);
    }
  } catch (error) {
    const text = error instanceof Error ? error.message : 'Unable to read extension status.';
    setStatusMessage(text, true);
  }
}

async function handleRefresh(button: HTMLButtonElement): Promise<void> {
  button.disabled = true;
  button.textContent = 'Refreshing...';
  setStatusMessage('Checking for updated GOG matches...');

  try {
    const response = await sendRuntimeMessage<StatusResponse>({ type: 'REFRESH_DATA' });
    if (response.ok) {
      renderStatus(response.status);
      if (response.refreshed) {
        setStatusMessage('Index updated from remote dataset.');
      } else {
        setStatusMessage(response.warning ?? 'Using fallback dataset.', true);
      }
    } else {
      setStatusMessage(response.error, true);
    }
  } catch (error) {
    const text = error instanceof Error ? error.message : 'Refresh failed.';
    setStatusMessage(text, true);
  } finally {
    button.disabled = false;
    button.textContent = 'Refresh Data';
  }
}

async function handleTogglePotential(checkbox: HTMLInputElement): Promise<void> {
  checkbox.disabled = true;
  try {
    const response = await sendRuntimeMessage<StatusResponse>({
      type: 'SET_PREFERENCES',
      includePotentialMatches: checkbox.checked,
    });
    if (response.ok) {
      renderStatus(response.status);
      setStatusMessage(
        response.status.includePotentialMatches
          ? 'Potential matches enabled.'
          : 'Potential matches disabled.',
      );
    } else {
      checkbox.checked = !checkbox.checked;
      setStatusMessage(response.error, true);
    }
  } catch (error) {
    checkbox.checked = !checkbox.checked;
    const text = error instanceof Error ? error.message : 'Unable to update preference.';
    setStatusMessage(text, true);
  } finally {
    checkbox.disabled = false;
  }
}

document.addEventListener('DOMContentLoaded', () => {
  const refreshBtn = document.getElementById('refresh-btn');
  if (refreshBtn instanceof HTMLButtonElement) {
    refreshBtn.addEventListener('click', () => {
      void handleRefresh(refreshBtn);
    });
  }
  const toggleEl = document.getElementById('include-potential-toggle');
  if (toggleEl instanceof HTMLInputElement) {
    toggleEl.addEventListener('change', () => {
      void handleTogglePotential(toggleEl);
    });
  }
  void loadInitialStatus();
});
