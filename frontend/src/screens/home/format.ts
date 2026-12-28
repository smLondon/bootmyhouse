import { display, formatTime } from '../../lib/clock.svelte';
import type { HeatingZone } from './types';

/** "14:32", "Yesterday 09:10" or "Tue 18:05". */
export function when(unixSeconds: number, now: Date) {
  const d = new Date(unixSeconds * 1000);
  const days = Math.round(
    (new Date(now.getFullYear(), now.getMonth(), now.getDate()).getTime() -
      new Date(d.getFullYear(), d.getMonth(), d.getDate()).getTime()) /
      86_400_000,
  );
  if (days === 0) return formatTime(d);
  if (days === 1) return `Yesterday ${formatTime(d)}`;
  return `${new Intl.DateTimeFormat(display.locale, { weekday: 'short' }).format(d)} ${formatTime(d)}`;
}

/** "1h 40m", "35 min". */
export function duration(minutes: number) {
  const h = Math.floor(minutes / 60);
  return h ? `${h}h${minutes % 60 ? ` ${minutes % 60}m` : ''}` : `${minutes} min`;
}

/** One line describing what the heating is doing. */
export function zoneStatus(z: HeatingZone): { text: string; tone: 'hot' | 'idle' | 'off' } {
  if (!z.online) return { text: 'Offline', tone: 'off' };
  if (z.mode === 'OFF') return { text: 'Heating off', tone: 'off' };
  if (z.mode === 'BOOST') return { text: `Boost to ${z.target}° · ${z.boost_minutes} min left`, tone: 'hot' };
  if (z.heating) return { text: `Heating to ${z.target}°`, tone: 'hot' };
  return { text: `Set to ${z.target}°${z.mode === 'MANUAL' ? ' · manual' : ''}`, tone: 'idle' };
}
