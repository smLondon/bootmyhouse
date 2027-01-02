<script lang="ts">
  // The car's trips, from the OBD adapter through the car display (backend/providers/trips.py):
  // the car now when it's being driven, else the last trip with its speed through the trip; the
  // week, month and year; and the miles each day for the last 30 days. A fault code shows on top.
  import { Car, Gauge, TriangleAlert } from '@lucide/svelte';
  import type { ScreenProps } from '..';
  import { clock } from '../../lib/clock.svelte';

  interface Totals {
    trips: number;
    miles: number;
    hours: number;
    litres: number | null;
    mpg: number | null;
    idle_pct: number | null;
    cost?: number | null;
  }
  interface Trip {
    id: string;
    cost?: number | null;
    cost_rough?: boolean;
    car: string;
    start: number;
    end: number;
    rough_time: boolean;
    mins: number;
    miles: number;
    mpg: number | null;
    max_mph: number | null;
    avg_mph: number | null;
    idle_pct: number;
    brakes: number;
    accel: number;
    coolant_max: number | null;
    every: number;
    mph: (number | null)[];
  }
  interface Live {
    name: string;
    engine: boolean;
    sim: boolean;
    kmh: number | null;
    rpm: number | null;
    coolant: number | null;
    fuel_pct: number | null;
    volts: number | null;
    mil: boolean;
    codes: string[];
    trip: { secs: number | null; km: number | null; fuel_l: number | null } | null;
  }
  interface TripsData {
    cars: { id: string; name: string }[];
    live: Live | null;
    seen: number | null;
    last_seen: { fuel_pct: number | null; volts: number | null; coolant: number | null; mil: boolean } | null;
    codes: string[];
    week: Totals;
    month: Totals;
    year: Totals;
    all: Totals;
    days: { day: string; miles: number }[];
    recent: Trip[];
  }

  let { data }: ScreenProps<TripsData> = $props();
  const d = $derived(data!);
  const last = $derived(d.recent[0] ?? null);
  const name = $derived(d.live?.name ?? last?.car ?? d.cars[0]?.name ?? 'The car');
  const mph = (kmh: number | null | undefined) => (kmh == null ? null : Math.round(kmh / 1.609344));

  function when(t: number, rough: boolean) {
    const at = new Date(t * 1000);
    const today = clock.now;
    const days = Math.round((new Date(today.toDateString()).getTime() - new Date(at.toDateString()).getTime()) / 86400000);
    const hm = at.toLocaleTimeString('en-GB', { hour: '2-digit', minute: '2-digit' });
    const day = days === 0 ? 'Today' : days === 1 ? 'Yesterday' : at.toLocaleDateString('en-GB', { weekday: 'long' });
    return `${day} ${rough ? 'about ' : ''}${hm}`;
  }
  const dur = (mins: number) => (mins < 60 ? `${mins} min` : `${Math.floor(mins / 60)} h ${String(mins % 60).padStart(2, '0')}`);

  // The speed through the last trip: a line, the time along the bottom.
  const W = 600,
    H = 120;
  const speedPath = $derived.by(() => {
    const s = (last?.mph ?? []).map((v) => v ?? 0);
    if (s.length < 2) return '';
    const top = Math.max(30, ...s);
    return s.map((v, i) => `${i ? 'L' : 'M'}${((i / (s.length - 1)) * W).toFixed(1)},${(H - (v / top) * (H - 6)).toFixed(1)}`).join(' ');
  });
  const speedTop = $derived(Math.max(30, ...(last?.mph ?? []).map((v) => v ?? 0)));

  // Miles a day: bars, the most ever in the 30 days at the top.
  const most = $derived(Math.max(1, ...d.days.map((x) => x.miles)));
  const weekday = (iso: string) => new Date(iso + 'T12:00:00').toLocaleDateString('en-GB', { weekday: 'narrow' });

  const periods = $derived([
    ['This week', d.week],
    ['This month', d.month],
    ['This year', d.year],
  ] as [string, Totals][]);

  const codes = $derived(d.live?.codes?.length ? d.live.codes : d.codes);
  const engineLight = $derived(d.live?.mil ?? d.last_seen?.mil ?? false);
</script>

<div class="car">
  <header>
    <h2><Car size="2.6rem" /> {name}</h2>
    {#if codes.length || engineLight}
      <div class="fault"><TriangleAlert size="1.8rem" /> {engineLight ? 'Engine light on' : 'Fault code'}{codes.length ? `: ${codes.join(', ')}` : ''}</div>
    {/if}
    {#if d.live}
      <span class="chip live">{d.live.sim ? 'Practice drive' : d.live.engine ? 'Driving now' : 'Stopped'}</span>
    {:else if d.last_seen?.fuel_pct != null}
      <span class="chip">Fuel {Math.round(d.last_seen.fuel_pct)}%{#if d.last_seen.volts}&ensp;·&ensp;battery {d.last_seen.volts.toFixed(1)} V{/if}</span>
    {/if}
  </header>

  <div class="grid">
    <section class="panel main">
      {#if d.live}
        <div class="label"><Gauge size="1.1rem" /> Now</div>
        <div class="big">{mph(d.live.kmh) ?? '–'}<small> mph</small></div>
        <div class="facts">
          {#if d.live.trip?.km != null}<span>{(d.live.trip.km / 1.609344).toFixed(1)} miles so far</span>{/if}
          {#if d.live.trip?.secs != null}<span>{dur(Math.round(d.live.trip.secs / 60))}</span>{/if}
          {#if d.live.rpm != null}<span>{Math.round(d.live.rpm)} rpm</span>{/if}
          {#if d.live.coolant != null}<span>{Math.round(d.live.coolant)}°C</span>{/if}
          {#if d.live.fuel_pct != null}<span>fuel {Math.round(d.live.fuel_pct)}%</span>{/if}
        </div>
      {:else if last}
        <div class="label">Last trip · {when(last.start, last.rough_time)}</div>
        <div class="big">{last.miles.toFixed(1)}<small> miles</small></div>
        <div class="facts">
          <span>{dur(last.mins)}</span>
          {#if last.mpg}<span>{Math.round(last.mpg)} mpg</span>{/if}
          {#if last.cost != null}<span>{last.cost_rough ? 'about ' : ''}£{last.cost.toFixed(2)} of fuel</span>{/if}
          {#if last.avg_mph}<span>{last.avg_mph} mph average</span>{/if}
          {#if last.max_mph}<span>top {last.max_mph} mph</span>{/if}
          {#if last.idle_pct >= 5}<span>idling {last.idle_pct}%</span>{/if}
        </div>
        {#if speedPath}
          <svg class="speed" viewBox="0 0 {W} {H}" preserveAspectRatio="none" aria-label="Speed through the trip">
            <line x1="0" x2={W} y1={H - 0.5} y2={H - 0.5} class="axis" />
            <path d={speedPath} vector-effect="non-scaling-stroke" />
          </svg>
          <div class="axisnote"><span>Speed, up to {speedTop} mph</span><span>{dur(last.mins)}</span></div>
        {/if}
      {:else}
        <div class="label">No trips yet</div>
        <div class="muted">They appear here once the car display's been out with the OBD adapter.</div>
      {/if}
    </section>

    <section class="panel totals">
      {#each periods as [label, t] (label)}
        <div class="period">
          <div class="label">{label}</div>
          <div class="num">{t.miles.toFixed(t.miles < 100 ? 1 : 0)}<small> mi</small></div>
          <div class="muted">
            {t.trips} trip{t.trips === 1 ? '' : 's'} · {t.hours} h{#if t.mpg}&ensp;·&ensp;{Math.round(t.mpg)} mpg{/if}{#if t.cost != null}&ensp;·&ensp;£{t.cost.toFixed(t.cost < 100 ? 2 : 0)}{/if}
          </div>
        </div>
      {/each}
    </section>
  </div>

  <section class="panel days">
    <div class="label">Miles a day · the last 30 days</div>
    <div class="bars">
      {#each d.days as day (day.day)}
        <div class="day" title="{day.day}: {day.miles} miles">
          <div class="bar" style="height: {(day.miles / most) * 100}%" class:none={!day.miles}></div>
          <span>{weekday(day.day)}</span>
        </div>
      {/each}
    </div>
  </section>
</div>

<style>
  .car {
    height: 100%;
    display: flex;
    flex-direction: column;
    gap: 1.2rem;
    min-height: 0;
  }
  header {
    display: flex;
    align-items: center;
    gap: 1.6rem;
    justify-content: space-between;
    min-height: 3.6rem;
  }
  h2 {
    display: flex;
    align-items: center;
    gap: 0.8rem;
    margin: 0;
    font-size: 2.4rem;
    font-weight: 600;
  }
  .chip {
    padding: 0.5rem 1.2rem;
    border-radius: 99rem;
    background: var(--bg-raised);
    color: var(--ink-2);
    font-size: 1.5rem;
  }
  .chip.live {
    background: var(--good);
    color: #06140c;
    font-weight: 600;
  }
  .fault {
    flex: 1;
    min-width: 0;
    display: flex;
    align-items: center;
    gap: 0.8rem;
    padding: 0.6rem 1.4rem;
    border-radius: 99rem;
    background: rgba(255, 181, 71, 0.14);
    color: var(--warm);
    font-size: 1.7rem;
    font-weight: 600;
  }
  .grid {
    flex: 1;
    min-height: 0;
    display: grid;
    grid-template-columns: minmax(0, 1.5fr) minmax(0, 1fr);
    gap: 1.2rem;
  }
  .panel {
    padding: 1.6rem 1.8rem;
    min-height: 0;
    overflow: hidden;
  }
  .label {
    display: flex;
    align-items: center;
    gap: 0.5rem;
  }
  .main {
    display: flex;
    flex-direction: column;
    gap: 0.6rem;
  }
  .big {
    font-size: 5.2rem;
    font-weight: 700;
    line-height: 1;
    font-variant-numeric: tabular-nums;
  }
  .big small,
  .num small {
    margin-left: 0.2em;
    font-size: 0.4em;
    font-weight: 500;
    color: var(--ink-3);
  }
  .facts {
    display: flex;
    flex-wrap: wrap;
    gap: 0.4rem 1.6rem;
    color: var(--ink-2);
    font-size: 1.6rem;
  }
  .speed {
    flex: 1;
    min-height: 4rem;
    width: 100%;
    margin-top: 0.8rem;
  }
  .speed path {
    fill: none;
    stroke: var(--accent);
    stroke-width: 2;
    stroke-linejoin: round;
  }
  .speed .axis {
    stroke: var(--line);
    stroke-width: 1;
  }
  .axisnote {
    display: flex;
    justify-content: space-between;
    color: var(--ink-3);
    font-size: 1.2rem;
  }
  .totals {
    display: flex;
    flex-direction: column;
    justify-content: space-between;
    gap: 0.4rem;
  }
  .num {
    font-size: 2.8rem;
    font-weight: 700;
    line-height: 1.1;
    font-variant-numeric: tabular-nums;
  }
  .muted {
    color: var(--ink-3);
    font-size: 1.4rem;
  }
  .days {
    flex-shrink: 0;
    height: 10.5rem;
    display: flex;
    flex-direction: column;
    gap: 0.6rem;
  }
  .bars {
    flex: 1;
    min-height: 0;
    display: flex;
    gap: 0.4rem;
  }
  .day {
    flex: 1;
    display: flex;
    flex-direction: column;
    justify-content: flex-end;
    align-items: center;
    gap: 0.3rem;
    min-width: 0;
  }
  .bar {
    width: 70%;
    min-height: 2px;
    border-radius: 4px 4px 0 0;
    background: var(--accent);
  }
  .bar.none {
    background: var(--line);
  }
  .day span {
    color: var(--ink-3);
    font-size: 1rem;
    line-height: 1;
  }
</style>
