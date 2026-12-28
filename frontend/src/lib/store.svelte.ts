import type { DashboardConfig, Interrupt, ProviderEntry } from './types';

/** Latest data from every backend provider, kept live over SSE. */
export const providers: Record<string, ProviderEntry> = $state({});

/** Set when the backend asks a screen to take over (e.g. doorbell ring). */
export const interrupts = $state<{ current: Interrupt | null }>({ current: null });

/** Handlers for remote-control commands sent from /admin (see backend/core/admin.py). */
export const controls: Record<string, (cmd: { action: string; screen?: number; minutes?: number }) => void> = {};

/** What the screen is doing, reported to the backend so /admin can show it. */
export const screenState = $state({ screen: null as string | null, paused: false, mode: 'day' });

let reportTimer: ReturnType<typeof setTimeout> | undefined;
export function reportState() {
  clearTimeout(reportTimer);
  reportTimer = setTimeout(() => {
    fetch('/api/dashboard/state', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(screenState),
    }).catch(() => {});
  }, 500);
}
// And every 2 minutes even when nothing changes (a screen switched off at night doesn't), so the
// admin page keeps listing this display.
setInterval(reportState, 2 * 60 * 1000);

/** True once the first full data load has arrived, so a missing provider means "not enabled". */
export const loaded = $state({ providers: false });

// Optimistic until the event stream actually fails, to avoid a flash of "offline" at startup.
export const connection = $state({ online: true });

export async function loadConfig(): Promise<DashboardConfig> {
  const r = await fetch('/api/config');
  if (!r.ok) throw new Error(`config: HTTP ${r.status}`);
  return r.json();
}

async function loadAll() {
  const r = await fetch('/api/data');
  if (!r.ok) return;
  Object.assign(providers, await r.json());
  loaded.providers = true;
}

const RECOVER_AFTER = 2 * 60_000; // offline this long, and the dashboard answers again: reload

export function connect() {
  loadAll();
  let offlineSince = 0;
  const open = () => {
    const es = new EventSource('/api/events');
    es.onopen = () => {
      connection.online = true;
      offlineSince = 0;
      // Resync in case we missed updates while disconnected.
      loadAll();
      reportState();
    };
    es.onerror = () => {
      connection.online = false;
      offlineSince ||= Date.now();
      // Usually EventSource reconnects by itself, but after some failures it gives up for good.
      if (es.readyState === EventSource.CLOSED) setTimeout(open, 10_000);
    };
    es.addEventListener('data', (e) => {
      const entry: ProviderEntry = JSON.parse((e as MessageEvent).data);
      providers[entry.id] = entry;
    });
    es.addEventListener('interrupt', (e) => {
      const it: Interrupt = JSON.parse((e as MessageEvent).data);
      // A goal or the athaan doesn't push the doorbell off the screen; nothing pushes the alarm off.
      if ((it.screen === 'goal' || it.screen === 'athaan') && interrupts.current?.screen === 'doorbell') return;
      if (interrupts.current?.screen === 'alarm' && it.screen !== 'alarm') return;
      interrupts.current = it;
    });
    // The alarm disarmed (or its 10 minutes up): its warning off the screen (backend/providers/security.py).
    es.addEventListener('interrupt_end', (e) => {
      const it = JSON.parse((e as MessageEvent).data);
      if (interrupts.current?.screen === it.screen) interrupts.current = null;
    });
    es.addEventListener('control', (e) => {
      const cmd = JSON.parse((e as MessageEvent).data);
      controls[cmd.action]?.(cmd);
    });
  };
  open();
  // A page cut off for a while (e.g. the dashboard machine dropped off the Wi-Fi) can stay stuck
  // even once it's back, so start afresh: only when the dashboard answers, never onto an error page.
  setInterval(async () => {
    if (connection.online || !offlineSince || Date.now() - offlineSince < RECOVER_AFTER) return;
    try {
      if ((await fetch('/api/config', { cache: 'no-store' })).ok) location.reload();
    } catch {
      // still unreachable; try again next time
    }
  }, 30_000);

  // A new version put on the Pi (frontend/dist): reload, so the page knows its new screens (on
  // 21 Dec 2026 the TVs still had the old page and showed "Unknown screen" for the first goal).
  // Its scripts' names change with each build. Never while something has taken over the screen.
  const built = (html: string) => (html.match(/assets\/index[-\w]*\.js/g) ?? []).sort().join(' ');
  const mine = built(document.documentElement.outerHTML);
  let newSince = 0;
  setInterval(async () => {
    if (!mine || !connection.online) return;
    try {
      // A new address each time: the Fire tablet's browser asks "changed?" even with no-store, and
      // a 304 has no page to compare.
      const r = await fetch(`/index.html?v=${Date.now()}`, { cache: 'no-store' });
      const now = r.ok ? built(await r.text()) : '';
      if (!now || now === mine) return (newSince = 0);
      newSince ||= Date.now();
      // A minute after first seeing it (the copy may still be going on), and not mid-doorbell or goal.
      if (Date.now() - newSince >= 60_000 && !interrupts.current) location.reload();
    } catch {
      // not answering: the offline check above deals with that
    }
  }, 30_000);
}
