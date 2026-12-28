<script lang="ts">
  import { Moon, Sun } from '@lucide/svelte';
  import type { ScreenProps } from '..';
  import { clock, formatTime } from '../../lib/clock.svelte';
  import AnalogClock from './AnalogClock.svelte';

  interface City {
    name: string;
    tz: string;
  }

  let { options }: ScreenProps = $props();
  const cities: City[] = $derived(options.cities ?? []);
  // Offsets and "Tomorrow/Yesterday" are relative to this time zone.
  const home: string = $derived(options.home ?? Intl.DateTimeFormat().resolvedOptions().timeZone);

  type Part = 'year' | 'month' | 'day' | 'hour' | 'minute' | 'second';

  function wallClock(tz: string, d: Date) {
    const fmt = new Intl.DateTimeFormat('en-US', {
      timeZone: tz,
      hour12: false, // not hourCycle, which older TV browsers ignore
      year: 'numeric',
      month: 'numeric',
      day: 'numeric',
      hour: 'numeric',
      minute: 'numeric',
      second: 'numeric',
    });
    let parts: Record<Part, number>;
    if (typeof fmt.formatToParts === 'function') {
      parts = Object.fromEntries(fmt.formatToParts(d).map((p) => [p.type, Number(p.value)])) as Record<Part, number>;
    } else {
      // Safari 10 (iOS 10) has no formatToParts: en-US always reads "12/13/2026, 20:37:01".
      const [month, day, year, hour, minute, second] = (fmt.format(d).match(/\d+/g) ?? []).map(Number);
      parts = { year, month, day, hour, minute, second };
    }
    parts.hour %= 24; // some older browsers write midnight as 24
    // Treat the wall-clock reading as if it were UTC to get comparable numbers.
    const asUtc = Date.UTC(parts.year, parts.month - 1, parts.day, parts.hour, parts.minute, parts.second);
    return { ...parts, asUtc, dayNumber: Math.floor(asUtc / 86_400_000) };
  }

  function describeOffset(mins: number) {
    if (mins === 0) return 'Same time';
    const sign = mins > 0 ? '+' : '−';
    const a = Math.abs(mins);
    return `${sign}${Math.floor(a / 60)}${a % 60 ? `:${String(a % 60).padStart(2, '0')}` : ''}h`;
  }

  const rows = $derived.by(() => {
    const now = clock.now;
    const here = wallClock(home, now);
    return cities.map((c) => {
      const w = wallClock(c.tz, now);
      const dayDiff = w.dayNumber - here.dayNumber;
      return {
        ...c,
        w,
        time: formatTime(now, { tz: c.tz }),
        offset: describeOffset(Math.round((w.asUtc - here.asUtc) / 60_000)),
        day: dayDiff === 0 ? 'Today' : dayDiff > 0 ? 'Tomorrow' : 'Yesterday',
        night: w.hour < 6 || w.hour >= 19,
        isHome: c.tz === home,
      };
    });
  });
</script>

<div class="grid" style:--cols={rows.length > 4 ? 3 : 2}>
  {#each rows as r (r.name)}
    <article class="panel" class:night={r.night} class:home={r.isHome}>
      <div class="dial">
        <AnalogClock h={r.w.hour} m={r.w.minute} s={r.w.second} night={r.night} />
      </div>
      <div class="info">
        <div class="city">
          {r.name}
          <span class="dn" class:moon={r.night}>
            {#if r.night}<Moon size="1.6rem" />{:else}<Sun size="1.6rem" />{/if}
          </span>
        </div>
        <div class="time">{r.time}</div>
        <div class="meta">
          <span class:shift={r.day !== 'Today'}>{r.day}</span> · {r.isHome ? 'Home' : r.offset}
        </div>
      </div>
    </article>
  {/each}
</div>

<style>
  .grid {
    height: 100%;
    display: grid;
    grid-template-columns: repeat(var(--cols), minmax(0, 1fr));
    grid-auto-rows: 1fr;
    gap: 1.6rem;
  }
  article {
    display: flex;
    align-items: center;
    gap: 2rem;
    padding: 2rem;
    min-width: 0;
    transition: background 1s;
  }
  article.night {
    background: #0e121b;
  }
  article.home {
    border-color: color-mix(in srgb, var(--accent) 60%, transparent);
  }
  .dial {
    width: 9.5rem;
    height: 9.5rem;
    flex: none;
  }
  .city {
    display: flex;
    align-items: center;
    gap: 0.8rem;
    font-size: 2.2rem;
    font-weight: 600;
  }
  .dn {
    display: inline-flex;
    color: var(--warm);
  }
  .dn.moon {
    color: #d6dcff;
  }
  .time {
    font-size: 5rem;
    font-weight: 300;
    letter-spacing: -0.02em;
    line-height: 1.1;
  }
  .night .time {
    color: var(--ink-2);
  }
  .meta {
    font-size: 1.4rem;
    color: var(--ink-3);
  }
  .shift {
    color: var(--warm);
  }
</style>
