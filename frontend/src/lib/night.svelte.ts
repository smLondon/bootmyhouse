/**
 * Night mode: dim in the evening and go dark overnight, on a schedule from
 * config.yaml (`night:`). The screen wakes for a doorbell alert, before Fajr
 * (optional), after a tap or key press, or when told to from /admin.
 */
import { inWindow } from './clock.svelte';
import { interrupts, providers } from './store.svelte';
import { at, today, type PrayerData } from '../screens/prayer/schedule';
import type { NightConfig } from './types';

export type Mode = 'day' | 'dim' | 'off';

export const night = $state<{ config: NightConfig | null; override: { mode: Mode; until: number } | null }>({
  config: null,
  override: null,
});

/** From `wake_before_fajr` minutes before Fajr until 30 minutes after its jamaat. */
function fajrWindow(now: Date, minutesBefore: number) {
  const data = providers.prayer?.data as PrayerData | null | undefined;
  const day = data ? today(data, now) : undefined;
  const fajr = day?.prayers.find((p) => p.id === 'fajr');
  if (!day || !fajr) return false;
  const start = at(day.date, fajr.start).getTime();
  const end = at(day.date, fajr.jamaat ?? fajr.start).getTime() + 30 * 60_000;
  return now.getTime() >= start - minutesBefore * 60_000 && now.getTime() < end;
}

export function modeAt(now: Date): Mode {
  const o = night.override;
  if (o && now.getTime() < o.until) return o.mode;
  const cfg = night.config;
  if (!cfg) return 'day';
  if (interrupts.current) return 'day'; // e.g. someone at the door
  if (cfg.dark && inWindow(now, cfg.dark)) {
    const wake = cfg.wake_before_fajr ?? 0;
    if (!(wake > 0 && fajrWindow(now, wake))) return 'off';
  }
  if (cfg.dim && inWindow(now, cfg.dim)) return 'dim';
  return 'day';
}

/** Force a mode for a while (tap to wake, or a command from /admin); null returns to the schedule. */
export function override(mode: Mode | null, seconds = 0) {
  night.override = mode ? { mode, until: Date.now() + seconds * 1000 } : null;
}
