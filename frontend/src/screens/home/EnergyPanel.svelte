<script lang="ts">
  import { Flame, Zap } from '@lucide/svelte';
  import { clock, display } from '../../lib/clock.svelte';
  import type { EnergyDay, OctopusData } from './types';

  let { data }: { data: OctopusData } = $props();

  const COLORS = { electricity: '#3987e5', gas: '#d95926' };
  const NAMES = { electricity: 'Electricity', gas: 'Gas' };

  const iso = (d: Date) =>
    `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`;
  const parse = (s: string) => new Date(`${s}T12:00`);

  const byDate = $derived(
    data.fuels.map((f) => new Map<string, EnergyDay>(f.days.filter((d) => d.complete).map((d) => [d.date, d]))),
  );
  /** The newest day with every fuel's readings in (readings arrive a day or so late). */
  const latest = $derived.by(() => {
    const dates = [...byDate[0].keys()].filter((d) => byDate.every((m) => m.has(d))).sort();
    return dates[dates.length - 1] ?? null;
  });
  const priced = $derived(data.fuels.every((f) => f.days.every((d) => d.cost !== null)));

  const yesterday = $derived(iso(new Date(clock.now.getFullYear(), clock.now.getMonth(), clock.now.getDate() - 1)));
  const dayLabel = $derived(
    latest === yesterday
      ? 'Yesterday'
      : latest
        ? new Intl.DateTimeFormat(display.locale, { weekday: 'long', day: 'numeric', month: 'short' }).format(parse(latest))
        : '',
  );

  const pounds = (pence: number) => `£${(pence / 100).toFixed(2)}`;
  const kwh = (n: number) => `${n < 10 ? n.toFixed(1) : Math.round(n)} kWh`;

  /** This month's complete days, all fuels. */
  const month = $derived.by(() => {
    const prefix = iso(clock.now).slice(0, 8);
    let cost = 0;
    let days = 0;
    for (const m of byDate) for (const [d, v] of m) if (d.startsWith(prefix)) cost += v.cost ?? 0;
    for (const d of byDate[0].keys()) if (d.startsWith(prefix) && byDate.every((m) => m.has(d))) days++;
    return { cost, days, name: new Intl.DateTimeFormat(display.locale, { month: 'long' }).format(clock.now) };
  });

  /** The last 7 days up to `latest`: cost (or kWh) per fuel, stacked. */
  const week = $derived.by(() => {
    if (!latest) return [];
    const end = parse(latest);
    return Array.from({ length: 7 }, (_, i) => {
      const date = iso(new Date(end.getFullYear(), end.getMonth(), end.getDate() - 6 + i));
      const parts = byDate.map((m, j) => {
        const v = m.get(date);
        return { fuel: data.fuels[j].fuel, value: v ? (priced ? v.cost! : v.kwh) : 0 };
      });
      return {
        date,
        letter: new Intl.DateTimeFormat(display.locale, { weekday: 'narrow' }).format(parse(date)),
        parts,
        total: parts.reduce((a, p) => a + p.value, 0),
      };
    });
  });
  const max = $derived(Math.max(1, ...week.map((d) => d.total)));
</script>

<section class="energy">
  <div class="label">
    <span>{dayLabel ? `Energy · ${dayLabel}` : 'Energy'}</span>
    {#if priced && month.days > 0}
      <span class="month">{month.name} so far <strong>{pounds(month.cost)}</strong></span>
    {/if}
  </div>
  <div class="panel body">
    {#if latest}
      {#each data.fuels as f, i (f.fuel)}
        {@const day = byDate[i].get(latest)!}
        <div class="fuel" style:--c={COLORS[f.fuel]}>
          <div class="name">
            {#if f.fuel === 'gas'}<Flame size="1.6rem" />{:else}<Zap size="1.6rem" />{/if}
            {NAMES[f.fuel]}
          </div>
          <div class="big">{day.cost !== null ? pounds(day.cost) : kwh(day.kwh)}</div>
          <div class="sub">{day.cost !== null ? kwh(day.kwh) : f.tariff}</div>
        </div>
      {/each}
      <div class="chart" aria-label="Last 7 days, {priced ? 'cost' : 'kWh'} per day">
        {#each week as d (d.date)}
          <div class="col" title="{d.date}: {priced ? pounds(d.total) : kwh(d.total)}">
            <div class="bar">
              <div class="stack" style:height="{(d.total / max) * 100}%">
                {#each [...d.parts].reverse() as p}
                  {#if p.value > 0}<div class="seg" style:flex-grow={p.value} style:background={COLORS[p.fuel]}></div>{/if}
                {/each}
              </div>
            </div>
            <div class="day" class:latest={d.date === latest}>{d.letter}</div>
          </div>
        {/each}
      </div>
    {:else}
      <div class="waiting">Waiting for the first full day of meter readings</div>
    {/if}
  </div>
</section>

<style>
  .energy {
    display: flex;
    flex-direction: column;
    gap: 1rem;
  }
  .label {
    display: flex;
    justify-content: space-between;
    align-items: baseline;
  }
  .month {
    text-transform: none;
    letter-spacing: 0;
    font-size: 1.5rem;
    color: var(--ink-2);
  }
  .month strong {
    color: var(--ink);
    font-weight: 600;
  }
  .body {
    display: flex;
    align-items: stretch;
    gap: 2.4rem;
    padding: 1rem 2.4rem;
  }
  .fuel {
    flex: none;
    display: flex;
    flex-direction: column;
    justify-content: center;
  }
  .name {
    display: flex;
    align-items: center;
    gap: 0.5rem;
    font-size: 1.5rem;
    font-weight: 500;
    color: var(--ink-2);
  }
  .name :global(svg) {
    color: var(--c);
  }
  .big {
    font-size: 3.6rem;
    font-weight: 600;
    line-height: 1.15;
    letter-spacing: -0.02em;
  }
  .sub {
    font-size: 1.4rem;
    color: var(--ink-3);
    white-space: nowrap;
  }
  .chart {
    flex: 1;
    min-width: 0;
    display: flex;
    align-items: stretch;
    gap: 0.6rem;
    height: 7.6rem;
    align-self: center;
  }
  .col {
    flex: 1;
    min-width: 0;
    display: flex;
    flex-direction: column;
    justify-content: flex-end;
    align-items: center;
    gap: 0.4rem;
  }
  .bar {
    flex: 1;
    width: 100%;
    display: flex;
    justify-content: center;
    align-items: flex-end;
  }
  .stack {
    width: 100%;
    max-width: 2.4rem;
    min-height: 2px;
    display: flex;
    flex-direction: column;
    gap: 2px;
    border-radius: 4px 4px 0 0;
    overflow: hidden;
  }
  .seg {
    flex-basis: 0;
    min-height: 1px;
  }
  .day {
    font-size: 1.2rem;
    color: var(--ink-3);
    line-height: 1;
  }
  .day.latest {
    color: var(--ink);
    font-weight: 600;
  }
  .waiting {
    font-size: 1.5rem;
    color: var(--ink-3);
  }
</style>
