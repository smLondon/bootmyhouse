<script lang="ts">
  import type { ScreenProps } from '..';
  import { clock, display } from '../../lib/clock.svelte';
  import { isoDate } from '../prayer/schedule';
  import MatchRow from './MatchRow.svelte';
  import type { FootballData, Match } from './types';

  let { data, options }: ScreenProps<FootballData> = $props();
  const d = $derived(data!);
  const rows: number = $derived(options.rows ?? 8);

  function dayLabel(utc: string) {
    const dt = new Date(utc);
    const diff = Math.round(
      (new Date(isoDate(dt)).getTime() - new Date(isoDate(clock.now)).getTime()) / 86_400_000,
    );
    if (diff === 0) return 'Today';
    if (diff === 1) return 'Tomorrow';
    if (diff === -1) return 'Yesterday';
    return new Intl.DateTimeFormat(display.locale, { weekday: 'short', day: 'numeric', month: 'short' }).format(dt);
  }

  /** Group consecutive matches under "day + competition" headings. */
  function byDay(ms: Match[]) {
    const groups: { label: string; comp: string; matches: Match[] }[] = [];
    for (const m of ms) {
      const label = dayLabel(m.utc);
      const last = groups.at(-1);
      if (last?.label === label && last.comp === m.comp) last.matches.push(m);
      else groups.push({ label, comp: m.comp, matches: [m] });
    }
    return groups;
  }

  const latest = $derived(byDay(d.results.slice(0, Math.max(rows - d.live.length, 0))));
  const upcoming = $derived(byDay(d.fixtures.slice(0, rows)));
  const fav = (name: string) => d.favourites.includes(name);
</script>

{#snippet heading(label: string, comp: string)}
  <div class="day">
    <span>{label}</span>
    <span class="comp">
      {#if d.competitions[comp]?.emblem}<img src={d.competitions[comp].emblem} alt="" />{/if}
      {d.competitions[comp]?.name ?? comp}
    </span>
  </div>
{/snippet}

<div class="football">
  <section class="panel">
    {#if d.live.length}
      <div class="label live-label"><span class="pulse"></span>Live</div>
      {#each d.live as m (m.id)}
        <MatchRow match={m} favourites={d.favourites} />
      {/each}
    {/if}
    <div class="label">Results</div>
    {#each latest as g}
      {@render heading(g.label, g.comp)}
      {#each g.matches as m (m.id)}
        <MatchRow match={m} favourites={d.favourites} />
      {/each}
    {:else}
      <p class="none">No recent results</p>
    {/each}
  </section>

  <section class="panel">
    <div class="label">Fixtures</div>
    {#each upcoming as g}
      {@render heading(g.label, g.comp)}
      {#each g.matches as m (m.id)}
        <MatchRow match={m} favourites={d.favourites} />
      {/each}
    {:else}
      <p class="none">No upcoming fixtures</p>
    {/each}
  </section>

  {#if d.table}
    <section class="panel table">
      <div class="label">{d.competitions[d.table.comp]?.name ?? d.table.comp}</div>
      <table>
        <thead>
          <tr><th></th><th></th><th class="n">P</th><th class="n">GD</th><th class="n">Pts</th></tr>
        </thead>
        <tbody>
          {#each d.table.rows as r (r.pos)}
            <tr class:fav={fav(r.team.name)} class:ucl={r.pos <= 4} class:drop={r.pos > d.table.rows.length - 3}>
              <td class="pos">{r.pos}</td>
              <td class="tm">
                {#if r.team.crest}<img src={r.team.crest} alt="" />{/if}
                {r.team.name}
              </td>
              <td class="n">{r.played}</td>
              <td class="n">{r.gd > 0 ? `+${r.gd}` : r.gd}</td>
              <td class="n pts">{r.points}</td>
            </tr>
          {/each}
        </tbody>
      </table>
    </section>
  {/if}
</div>

<style>
  .football {
    height: 100%;
    display: grid;
    grid-template-columns: 1fr 1fr 0.72fr;
    gap: 1.6rem;
  }
  section {
    padding: 1.4rem 1.4rem;
    min-height: 0;
    overflow: hidden;
    /* If a column has more than fits, fade it out rather than cut a row in half. */
    mask-image: linear-gradient(to bottom, #000 88%, transparent);
  }
  section.table {
    mask-image: none;
  }
  .label {
    padding: 0 0.8rem 0.4rem;
  }
  .live-label {
    display: flex;
    align-items: center;
    gap: 0.6rem;
    color: var(--hot);
  }
  .live-label ~ .label {
    margin-top: 1rem;
  }
  .pulse {
    width: 0.8rem;
    height: 0.8rem;
    border-radius: 50%;
    background: var(--hot);
    animation: pulse 1.6s ease-in-out infinite;
  }
  @keyframes pulse {
    50% {
      opacity: 0.3;
    }
  }
  .day {
    display: flex;
    justify-content: space-between;
    align-items: center;
    font-size: 1.15rem;
    font-weight: 600;
    color: var(--ink-3);
    padding: 0.8rem 0.8rem 0.2rem;
  }
  .day .comp {
    display: flex;
    align-items: center;
    gap: 0.4rem;
    font-weight: 500;
    font-size: 1rem;
  }
  .day .comp img {
    width: 1.4rem;
    height: 1.4rem;
    object-fit: contain;
    filter: brightness(0) invert(0.6); /* league logos are often dark-on-transparent */
  }
  .none {
    color: var(--ink-3);
    padding: 0 0.8rem;
  }

  table {
    width: 100%;
    border-collapse: collapse;
    font-size: 1.15rem;
  }
  th {
    font-weight: 500;
    font-size: 1rem;
    color: var(--ink-3);
    text-align: left;
  }
  td {
    padding: 0.05rem 0.4rem;
    color: var(--ink-2);
  }
  .n {
    text-align: right;
    width: 3rem;
  }
  .pos {
    width: 2.2rem;
    text-align: right;
    color: var(--ink-3);
    border-left: 3px solid transparent;
  }
  .ucl .pos {
    border-left-color: var(--accent);
  }
  .drop .pos {
    border-left-color: var(--hot);
  }
  .tm {
    display: flex;
    align-items: center;
    gap: 0.6rem;
    white-space: nowrap;
  }
  .tm img {
    width: 1.35rem;
    height: 1.35rem;
    object-fit: contain;
  }
  .pts {
    font-weight: 700;
    color: var(--ink);
  }
  tr.fav td {
    background: color-mix(in srgb, var(--accent) 14%, transparent);
    color: var(--ink);
  }
</style>
