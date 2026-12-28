<script lang="ts">
  import { BatteryFull, BatteryLow, BatteryMedium, BatteryWarning, BellRing, Droplet, Flame, Footprints, House, Leaf, ShowerHead, UtensilsCrossed, WashingMachine } from '@lucide/svelte';
  import type { ScreenProps } from '..';
  import { clock, relativeAge } from '../../lib/clock.svelte';
  import { duration, when, zoneStatus } from './format';
  import EnergyPanel from './EnergyPanel.svelte';
  import type { Appliance, HeatingData, HiveData, OctopusData, RingData, ZigbeeData } from './types';

  let { data }: ScreenProps<{ hive: HiveData | null; ring: RingData | null; octopus: OctopusData | null; heating: HeatingData | null; zigbee: ZigbeeData | null }> = $props();
  const hive = $derived(data?.hive);
  const energy = $derived(data?.octopus);
  // The heating assistant's line under the thermostat (not while it's switched off).
  const assistant = $derived(data?.heating && data.heating.mode !== 'off' ? data.heating : null);
  const bell = $derived(data?.ring?.doorbells[0]);
  // Other rooms (Zigbee sensors), and appliances only while running or just finished.
  const rooms = $derived(data?.zigbee?.rooms ?? []);
  const appliances = $derived(
    (data?.zigbee?.appliances ?? []).filter((a) => a.state !== 'idle' || a.supplies?.low || a.supplies?.due.length),
  );
  // "30 tablets left", plus anything to top up; the warnings first.
  function supplyNote(a: Appliance) {
    const s = a.supplies;
    if (!s) return '';
    const notes: string[] = s.due.map((d) => (d === 'salt' ? 'top up salt' : 'top up rinse aid'));
    if (s.tablets !== null) notes.unshift(`${s.tablets} tablet${s.tablets === 1 ? '' : 's'} left`);
    return notes.join(' · ');
  }
  // Several tiles side by side are smaller, with shorter wording.
  const count = $derived((hive?.zones.length ?? 0) + rooms.length);
  const many = $derived(count > 1);
  // More than three don't fit across: they go three to a row instead.
  const rows = $derived(count > 3);

  // The doorbell's battery: always shown, warm from 40%, red below 20%.
  const battery = $derived.by(() => {
    const pct = bell?.battery;
    if (pct === null || pct === undefined) return null; // wired, or not reported
    if (pct < 20) return { pct, icon: BatteryWarning, tone: 'low' };
    if (pct < 40) return { pct, icon: BatteryLow, tone: 'mid' };
    if (pct < 75) return { pct, icon: BatteryMedium, tone: '' };
    return { pct, icon: BatteryFull, tone: '' };
  });

  const lastRing = $derived(bell?.events.find((e) => e.kind === 'ding'));
</script>

<div class="home" class:solo={!(hive || energy || rooms.length) || !bell} class:with-energy={!!energy}>
  {#if hive || energy || rooms.length}
  <div class="left">
  {#if hive || rooms.length}
    <section class="heating">
      <div class="label">Indoors</div>
      <div class="zones" class:many class:rows>
        {#each hive?.zones ?? [] as z (z.id)}
          {@const s = zoneStatus(z)}
          <div class="zone panel">
            <div class="name">{z.name}</div>
            <div class="temp">{z.current ?? '–'}<span class="deg">°</span></div>
            <div class="status {s.tone}">
              {#if s.tone === 'hot'}<Flame size="1.8rem" />{/if}
              {many ? s.text.replace(' · manual', '') : s.text}
            </div>
          </div>
        {/each}
        {#each rooms as r (r.name)}
          <div class="zone panel" class:stale={r.stale}>
            <div class="name">
              {r.name}
              {#if r.battery !== null && r.battery < 20}<span class="low" title="Sensor battery low"><BatteryWarning size="1.4rem" /></span>{/if}
            </div>
            <div class="temp">{r.temperature ?? '–'}<span class="deg">°</span></div>
            <div class="status idle">
              {#if r.stale}{r.at ? `Last heard ${relativeAge(r.at, clock.now)}` : 'No reading yet'}
              {:else if r.humidity !== null}<Droplet size="1.6rem" />{Math.round(r.humidity)}%{/if}
            </div>
          </div>
        {/each}
      </div>
      {#each appliances as a (a.name)}
        {@const Icon = /dish/i.test(a.name) ? UtensilsCrossed : WashingMachine}
        {@const note = supplyNote(a)}
        {@const warn = !!(a.supplies?.low || a.supplies?.due.length)}
        <div class="appliance panel" class:running={a.state === 'running'} class:warn>
          <Icon size="2.2rem" />
          {#if a.state === 'running'}
            <span><strong>{a.name}</strong> running since {when(a.since ?? 0, clock.now)}{#if note}<span class="sub" class:alert={warn}>&nbsp;· {note}</span>{:else if a.kwh}<span class="sub">&nbsp;· {a.kwh.toFixed(1)} kWh</span>{/if}</span>
          {:else if a.state === 'finished' && a.last}
            <span><strong>{a.name}</strong> finished {when(a.last.end, clock.now)}{#if warn}<span class="sub alert">&nbsp;· {note}</span>{:else}<span class="sub">&nbsp;· {duration(a.last.minutes)}{#if a.last.kwh !== null}, {a.last.kwh.toFixed(1)} kWh{/if}{#if a.last.pence !== null}, {Math.round(a.last.pence)}p{/if}{#if note}, {note}{/if}</span>{/if}</span>
          {:else}
            <span><strong>{a.name}</strong><span class="sub alert">&nbsp;· {note}</span></span>
          {/if}
        </div>
      {/each}
      {#if assistant}
        <div class="assistant panel" class:down={assistant.phase === 'setback'} class:warming={assistant.phase === 'preheat'}>
          {#if assistant.phase === 'setback'}<Leaf size="2.2rem" />{:else if assistant.phase === 'preheat'}<Flame size="2.2rem" />{:else}<House size="2.2rem" />{/if}
          <span title={assistant.status}>{assistant.status}</span>
        </div>
      {/if}
      {#if hive?.hot_water}
        <div class="water panel" class:on={hive.hot_water.on}>
          <ShowerHead size="2.2rem" />
          <span>Hot water <strong>{hive.hot_water.on ? 'on' : 'off'}</strong></span>
          {#if hive.hot_water.mode === 'BOOST'}<span class="sub">· boost, {hive.hot_water.boost_minutes} min left</span>
          {:else if hive.hot_water.mode === 'SCHEDULE'}<span class="sub">· on schedule</span>{/if}
        </div>
      {/if}
    </section>
  {/if}
  {#if energy}<EnergyPanel data={energy} />{/if}
  </div>
  {/if}

  {#if bell}
    <section class="door">
      <div class="label">
        {bell.name}
        {#if battery}
          <span class="battery {battery.tone}" title="Doorbell battery">
            <battery.icon size="1.5rem" />{battery.pct}%{#if battery.tone === 'low'}&nbsp;· charge soon{/if}
          </span>
        {/if}
      </div>
      <figure class="panel">
        {#if bell.image}
          <img src={bell.image.url} alt="Last picture from {bell.name}" />
          <figcaption>
            {#if bell.image.kind === 'ding'}<BellRing size="1.6rem" /> Rang at {when(bell.image.at, clock.now)}
            {:else if bell.image.kind === 'motion'}<Footprints size="1.6rem" /> Motion at {when(bell.image.at, clock.now)}
            {:else}Picture at {when(bell.image.at, clock.now)}{/if}
          </figcaption>
        {:else}
          <div class="noimg">No picture yet</div>
        {/if}
      </figure>
      <div class="events">
        <div class="last">
          {lastRing ? `Last rang ${relativeAge(lastRing.at, clock.now)}` : 'No rings recently'}
        </div>
        <ol>
          {#each bell.events.slice(0, 4) as e}
            <li class={e.kind}>
              {#if e.kind === 'ding'}<BellRing size="1.3rem" />{:else}<Footprints size="1.3rem" />{/if}
              {when(e.at, clock.now)}
            </li>
          {/each}
        </ol>
      </div>
    </section>
  {/if}
</div>

<style>
  .home {
    height: 100%;
    display: grid;
    grid-template-columns: minmax(0, 1fr) minmax(0, 1.35fr);
    gap: var(--gutter);
  }
  .home.solo {
    grid-template-columns: minmax(0, 1fr);
  }
  .left {
    display: flex;
    flex-direction: column;
    gap: var(--gutter);
    min-height: 0;
  }
  .heating {
    flex: 1 0 auto; /* never squeezed: its tiles and lines keep their height */
  }
  /* Room for the energy panel underneath. */
  .home.with-energy {
    grid-template-columns: minmax(0, 1fr) minmax(0, 1.1fr);
  }
  .with-energy .zone {
    padding: 1.4rem 2.4rem;
  }
  .with-energy .temp {
    font-size: 7rem;
    margin: 0.2rem 0 0.3rem;
  }
  .with-energy .many .temp {
    font-size: 4rem;
  }
  /* Side by side, at their natural height (they mustn't be squeezed under the lines below). */
  .zones.many {
    flex: none;
    grid-auto-flow: column;
    grid-auto-columns: minmax(0, 1fr);
  }
  .home .many .zone {
    padding: 1.2rem 1.6rem;
  }
  /* More than three: a compact list in two columns, each room on one line (kept short: with five
     rooms, taller tiles pushed the energy panel off the bottom). */
  .zones.many.rows {
    grid-auto-flow: row;
    grid-template-columns: repeat(2, minmax(0, 1fr));
    gap: 0.6rem 1rem;
  }
  .home .rows .zone {
    display: grid;
    grid-template-columns: minmax(0, 1fr) auto;
    align-items: center;
    column-gap: 0.8rem;
    padding: 0.2rem 1.2rem;
  }
  .rows .name {
    grid-area: 1 / 1;
  }
  .rows .status {
    grid-area: 2 / 1;
  }
  .home .rows .name,
  .home .rows .status {
    font-size: 1.3rem;
    line-height: 1.2;
  }
  .home .rows .temp {
    grid-area: 1 / 2 / 3 / 3;
    font-size: 2.6rem;
    margin: 0;
  }
  .many .name,
  .many .status {
    white-space: nowrap;
    overflow: hidden;
    text-overflow: ellipsis;
  }
  .home .many .temp {
    margin: 0.2rem 0;
  }
  section {
    display: flex;
    flex-direction: column;
    gap: 1rem;
    min-height: 0;
  }

  .zones {
    flex: 1;
    display: grid;
    gap: 1rem;
    min-height: 0;
  }
  .zone {
    display: flex;
    flex-direction: column;
    justify-content: center;
    padding: 2rem 2.4rem;
  }
  .name {
    font-size: 2rem;
    font-weight: 600;
    color: var(--ink-2);
  }
  .temp {
    font-size: 12rem;
    font-weight: 600;
    line-height: 1;
    letter-spacing: -0.04em;
    margin: 0.6rem 0 1rem;
  }
  .many .temp {
    font-size: 6.4rem;
    margin: 0.3rem 0 0.5rem;
  }
  .deg {
    color: var(--ink-3);
    font-weight: 400;
  }
  .status {
    display: flex;
    align-items: center;
    gap: 0.6rem;
    font-size: 2rem;
    font-weight: 500;
  }
  .many .status,
  .many .name {
    font-size: 1.5rem;
  }
  .status.hot {
    color: var(--warm);
  }
  .status.idle {
    color: var(--ink-2);
  }
  .status.off {
    color: var(--ink-3);
  }

  .assistant {
    display: flex;
    align-items: center;
    gap: 0.8rem;
    padding: 0.8rem 2.4rem;
    font-size: 1.7rem;
    color: var(--ink-2);
  }
  /* One line, like the appliances: wrapped, it pushed the energy panel off the bottom. */
  .assistant > span {
    white-space: nowrap;
    overflow: hidden;
    text-overflow: ellipsis;
  }
  .assistant > :global(svg) {
    flex: none;
    color: var(--ink-3);
  }
  .assistant.down > :global(svg) {
    color: var(--good);
  }
  .assistant.warming > :global(svg) {
    color: var(--warm);
  }
  .zone.stale {
    opacity: 0.55;
  }
  .name .low {
    display: inline-flex;
    margin-left: 0.4rem;
    color: var(--hot);
  }
  .status > :global(svg) {
    flex: none;
  }
  .zone .status.idle > :global(svg) {
    color: var(--cool);
  }
  .appliance {
    display: flex;
    align-items: center;
    gap: 0.8rem;
    padding: 0.8rem 2.4rem;
    font-size: 1.7rem;
    color: var(--ink-2);
  }
  .appliance > span {
    white-space: nowrap;
    overflow: hidden;
    text-overflow: ellipsis;
  }
  .appliance > :global(svg) {
    flex: none;
    color: var(--good);
  }
  .appliance.running > :global(svg) {
    color: var(--cool);
  }
  .appliance strong {
    color: var(--ink);
    font-weight: 600;
  }
  .appliance .sub {
    color: var(--ink-3);
  }
  .appliance .sub.alert,
  .appliance.warn > :global(svg) {
    color: var(--warm);
  }
  .water {
    display: flex;
    align-items: center;
    gap: 0.8rem;
    padding: 1.2rem 2.4rem;
    font-size: 1.8rem;
    color: var(--ink-3);
  }
  .water.on {
    color: var(--ink);
  }
  .water.on :global(svg) {
    color: var(--cool);
  }
  .water .sub {
    color: var(--ink-3);
  }

  .door .label {
    display: flex;
    justify-content: space-between;
    align-items: center;
    gap: 1rem;
  }
  .battery {
    display: inline-flex;
    align-items: center;
    gap: 0.4rem;
    font-size: 1.4rem;
    letter-spacing: 0;
    text-transform: none;
    color: var(--ink-2);
    font-variant-numeric: tabular-nums;
  }
  .battery.mid {
    color: var(--warm);
  }
  .battery.low {
    color: var(--hot);
  }
  figure {
    position: relative;
    flex: 1;
    min-height: 0;
    margin: 0;
    overflow: hidden;
    background: #000;
  }
  img {
    position: absolute;
    top: 0; /* not inset: 0 (Chromium 87+; the TVs run 68 and 79) */
    right: 0;
    bottom: 0;
    left: 0;
    width: 100%;
    height: 100%;
    object-fit: cover;
  }
  figcaption {
    position: absolute;
    left: 1.2rem;
    bottom: 1.2rem;
    display: flex;
    align-items: center;
    gap: 0.6rem;
    font-size: 1.6rem;
    font-weight: 500;
    color: #fff;
    background: rgba(0, 0, 0, 0.55);
    padding: 0.4rem 1rem;
    border-radius: 0.6rem;
  }
  .noimg {
    height: 100%;
    display: grid;
    align-content: center; /* not place-content: Safari 10 */
    justify-items: center;
    color: var(--ink-3);
    font-size: 1.6rem;
  }
  .events {
    display: flex;
    align-items: center;
    gap: 2rem;
  }
  .last {
    font-size: 1.8rem;
    font-weight: 600;
    white-space: nowrap;
  }
  ol {
    list-style: none;
    margin: 0 0 0 auto;
    padding: 0;
    display: flex;
    flex-wrap: wrap;
    justify-content: flex-end;
    gap: 0 1.4rem;
    height: 2rem; /* one row; entries that don't fit drop out whole rather than being cut */
    overflow: hidden;
  }
  li {
    height: 2rem;
    display: flex;
    align-items: center;
    gap: 0.4rem;
    font-size: 1.3rem;
    color: var(--ink-3);
    white-space: nowrap;
  }
  li.ding {
    color: var(--ink-2);
  }
</style>
