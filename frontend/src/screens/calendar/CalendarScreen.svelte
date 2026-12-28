<script lang="ts">
  import type { ScreenProps } from '..';
  import { clock, display, formatTime } from '../../lib/clock.svelte';
  import { isoDate } from '../prayer/schedule';

  interface CalEvent {
    title: string;
    location: string | null;
    start: string; // all-day: YYYY-MM-DD; timed: ISO with offset
    end: string; // all-day end is exclusive
    all_day: boolean;
    calendar: string;
  }
  interface CalendarData {
    days: number;
    calendars: { name: string; color: string | null }[];
    failed: string[];
    events: CalEvent[];
  }

  let { data, options }: ScreenProps<CalendarData> = $props();
  const d = $derived(data!);
  const perDay: number = $derived(options.max_per_day ?? 6);

  const colors = $derived(Object.fromEntries(d.calendars.map((c) => [c.name, c.color ?? 'var(--accent)'])));

  /** Local midnight, n days after `base`'s date. */
  function addDays(base: Date, n: number) {
    return new Date(base.getFullYear(), base.getMonth(), base.getDate() + n);
  }

  const days = $derived.by(() => {
    const today = addDays(clock.now, 0);
    return Array.from({ length: d.days }, (_, i) => {
      const date = addDays(today, i);
      const next = addDays(today, i + 1);
      const key = isoDate(date);
      const events = d.events.filter((e) =>
        e.all_day
          ? e.start <= key && key < e.end
          : new Date(e.start) < next && (new Date(e.end) > date || (e.start === e.end && new Date(e.start) >= date)),
      );
      const label =
        i === 0
          ? 'Today'
          : i === 1
            ? 'Tomorrow'
            : new Intl.DateTimeFormat(display.locale, { weekday: 'long' }).format(date);
      const sub = new Intl.DateTimeFormat(display.locale, { weekday: 'short', day: 'numeric', month: 'short' }).format(date);
      return { key, date, label, sub, allDay: events.filter((e) => e.all_day), timed: events.filter((e) => !e.all_day) };
    });
  });

  function timeLabel(e: CalEvent, day: Date) {
    const s = new Date(e.start);
    if (s < day) return 'Continues';
    return formatTime(s);
  }

  function status(e: CalEvent) {
    if (e.all_day) return '';
    const now = clock.now;
    if (new Date(e.end) <= now && e.end !== e.start) return 'past';
    if (new Date(e.start) <= now && now < new Date(e.end)) return 'now';
    return '';
  }
</script>

<div class="cal">
  <header>
    <div class="label">Coming up</div>
    <ul class="legend">
      {#each d.calendars as c}
        <li><span class="dot" style:background={colors[c.name]}></span>{c.name}</li>
      {/each}
    </ul>
  </header>

  <div class="days" style:--n={d.days}>
    {#each days as day, i (day.key)}
      {@const shown = day.timed.slice(0, perDay - day.allDay.length)}
      {@const hidden = day.timed.length - shown.length}
      <section class="day panel" class:today={i === 0}>
        <div class="head">
          <div class="dl">{day.label}</div>
          <div class="ds">{day.sub}</div>
        </div>

        {#each day.allDay as e}
          <div class="allday" style:--c={colors[e.calendar]}>
            <span class="t">{e.title}</span>
          </div>
        {/each}

        <ol>
          {#each shown as e}
            <li class={status(e)} style:--c={colors[e.calendar]}>
              <div class="time">
                {timeLabel(e, day.date)}
                {#if status(e) === 'now'}<span class="now">Now</span>{/if}
              </div>
              <div class="title">{e.title}</div>
              <div class="meta">
                <span class="dot" style:background={colors[e.calendar]}></span>{e.calendar}{#if e.location}{` · ${e.location}`}{/if}
              </div>
            </li>
          {/each}
        </ol>

        {#if hidden > 0}<div class="more">+{hidden} more</div>{/if}
        {#if !day.allDay.length && !day.timed.length}<div class="empty">Nothing planned</div>{/if}
      </section>
    {/each}
  </div>

  {#if d.failed.length}
    <div class="failed">Couldn't refresh: {d.failed.join(', ')}</div>
  {/if}
</div>

<style>
  .cal {
    height: 100%;
    display: grid;
    grid-template-rows: auto 1fr auto;
    gap: 1rem;
  }
  header {
    display: flex;
    justify-content: space-between;
    align-items: center;
  }
  .legend {
    list-style: none;
    margin: 0;
    padding: 0;
    display: flex;
    gap: 1.6rem;
    font-size: 1.3rem;
    color: var(--ink-2);
  }
  .legend li {
    display: flex;
    align-items: center;
    gap: 0.5rem;
  }
  .dot {
    width: 0.8rem;
    height: 0.8rem;
    border-radius: 50%;
    flex: none;
  }

  .days {
    display: grid;
    grid-template-columns: 1.5fr repeat(calc(var(--n) - 1), 1fr);
    gap: 1.2rem;
    min-height: 0;
  }
  .day {
    display: flex;
    flex-direction: column;
    gap: 0.8rem;
    padding: 1.4rem;
    min-height: 0;
    overflow: hidden;
  }
  .day.today {
    background: var(--bg-raised);
  }
  .head {
    margin-bottom: 0.4rem;
  }
  .dl {
    font-size: 2.2rem;
    font-weight: 700;
    line-height: 1.1;
  }
  .today .dl {
    color: var(--accent);
    font-size: 2.8rem;
  }
  .ds {
    font-size: 1.3rem;
    color: var(--ink-3);
  }

  .allday {
    font-size: 1.4rem;
    font-weight: 600;
    padding: 0.5rem 0.9rem;
    border-radius: 0.6rem;
    background: color-mix(in srgb, var(--c) 22%, transparent);
    border-left: 4px solid var(--c);
  }
  .allday .t {
    display: -webkit-box;
    -webkit-line-clamp: 2;
    line-clamp: 2;
    -webkit-box-orient: vertical;
    overflow: hidden;
  }

  ol {
    list-style: none;
    margin: 0;
    padding: 0;
    display: flex;
    flex-direction: column;
    gap: 1rem;
  }
  li {
    border-left: 4px solid var(--c);
    padding: 0.1rem 0 0.1rem 1rem;
    transition: opacity 0.6s;
  }
  li.past {
    opacity: 0.35;
  }
  .time {
    display: flex;
    align-items: center;
    gap: 0.6rem;
    font-size: 1.4rem;
    font-weight: 600;
    color: var(--ink-2);
  }
  .today .time {
    font-size: 1.6rem;
  }
  .now {
    font-size: 0.95rem;
    letter-spacing: 0.08em;
    text-transform: uppercase;
    color: var(--bg);
    background: var(--good);
    border-radius: 99rem;
    padding: 0.1rem 0.6rem;
  }
  .title {
    font-size: 1.6rem;
    font-weight: 500;
    line-height: 1.25;
    display: -webkit-box;
    -webkit-line-clamp: 2;
    line-clamp: 2;
    -webkit-box-orient: vertical;
    overflow: hidden;
  }
  .today .title {
    font-size: 2rem;
  }
  .meta .dot {
    display: inline-block;
    margin-right: 0.5rem;
  }
  .meta {
    font-size: 1.15rem;
    color: var(--ink-3);
    white-space: nowrap;
    overflow: hidden;
    text-overflow: ellipsis;
    margin-top: 0.2rem;
  }
  .more,
  .empty {
    font-size: 1.3rem;
    color: var(--ink-3);
  }
  .more {
    margin-top: auto;
  }
  .failed {
    font-size: 1.2rem;
    color: var(--warm);
  }
</style>
