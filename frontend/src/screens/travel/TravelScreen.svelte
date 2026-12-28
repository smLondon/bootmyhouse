<script lang="ts">
  import { Bus, CircleAlert, TrainFront, TrainFrontTunnel, TriangleAlert } from '@lucide/svelte';
  import type { ScreenProps } from '..';
  import { clock } from '../../lib/clock.svelte';
    import { LINE_COLORS, type LineStatus, type TravelData } from './types';

  let { data }: ScreenProps<TravelData> = $props();
  const d = $derived(data!);

  const problems = $derived(d.tube.filter((l) => l.level === 'minor' || l.level === 'severe'));
  const good = $derived(d.tube.filter((l) => l.level === 'good'));
  const closed = $derived(d.tube.filter((l) => l.level === 'closed'));

  /** "Piccadilly Line: Severe delays due to..." -> "Severe delays due to..." */
  const reasonText = (l: LineStatus) => (l.reason ?? '').replace(/^[^:]{0,40}:\s*/, '');

  /** A route's next buses as minutes from now, "due, 5": counted down every second between
   * the Pi's looks (every 30 s). One that's gone (over a minute ago) is dropped. */
  function minsText(at: number[]) {
    const now = clock.now.getTime() / 1000;
    return at
      .map((t) => Math.floor((t - now) / 60))
      .filter((m) => m >= -1)
      .map((m) => (m <= 0 ? 'due' : String(m)))
      .join(', ');
  }

  function delayed(dep: { expected: string; due: string }) {
    return /^\d\d:\d\d$/.test(dep.expected) && dep.expected !== dep.due;
  }
</script>

<div class="travel">
  <!-- Underground -->
  <section class="panel col">
    <div class="label"><TrainFrontTunnel size="1.2rem" /> Underground</div>
    {#if !problems.length}
      <div class="allgood">{good.length ? 'Good service' : 'Closed for the night'}</div>
      <div class="sub">{good.length ? (closed.length ? 'on all open lines' : 'on all lines') : 'Back in the morning'}</div>
    {/if}
    <ul class="problems">
      {#each problems as l (l.id)}
        <li>
          <span class="sw" style:background={LINE_COLORS[l.id] ?? 'var(--ink-3)'}></span>
          <div class="grow">
            <div class="ln">
              {l.name} <span class="st {l.level}">{l.status}</span>
            </div>
            {#if l.reason}<div class="why">{reasonText(l)}</div>{/if}
          </div>
        </li>
      {/each}
    </ul>
    {#if problems.length && good.length}
      <div class="group">
        <div class="gl">Good service</div>
        <div class="chips">
          {#each good as l (l.id)}<span class="chip"><span class="sw sm" style:background={LINE_COLORS[l.id]}></span>{l.name}</span>{/each}
        </div>
      </div>
    {/if}
    {#if closed.length && good.length}
      <div class="muted">Closed: {closed.map((l) => l.name).join(', ')}</div>
    {/if}
  </section>

  <!-- Trains -->
  <section class="panel col">
    <div class="label"><TrainFront size="1.2rem" /> Trains · {d.rail?.station ?? ''}</div>
    {#if d.rail}
      <div class="chips">
        {#each d.rail.lines as l (l.id)}
          <span class="chip"
            ><span class="sw sm" style:background={LINE_COLORS[l.id] ?? 'var(--ink-3)'}></span>{l.name}:
            <span class="st {l.level}">{l.status}</span></span
          >
        {/each}
      </div>
      {#if d.rail.departures === null}
        <div class="muted">Live departures appear once a National Rail key is added.</div>
      {:else if !d.rail.departures.length}
        <div class="muted big">No trains in the next 2 hours</div>
      {:else}
        <ol class="deps">
          {#each d.rail.departures as dep}
            <li class:cancelled={dep.cancelled}>
              <span class="due">{dep.due}</span>
              <div class="grow">
                <div class="dest">{dep.destination}</div>
                <div class="op">{dep.operator}</div>
              </div>
              <div class="right">
                <span
                  class="exp"
                  class:ok={dep.expected === 'On time'}
                  class:late={delayed(dep) || dep.expected === 'Delayed'}
                  class:gone={dep.cancelled}
                  >{dep.cancelled ? 'Cancelled' : dep.expected === 'On time' ? 'On time' : delayed(dep) ? `Exp ${dep.expected}` : dep.expected}</span
                >
                {#if dep.platform && !dep.cancelled}<span class="plat">Platform {dep.platform}</span>{/if}
              </div>
            </li>
          {/each}
        </ol>
      {/if}
      {#each d.rail.messages as m}<div class="msg"><CircleAlert size="1.2rem" /> {m}</div>{/each}
    {/if}
  </section>

  <!-- Buses (the drive to what's next is on the Today page) -->
  <section class="panel col">
    <div class="label"><Bus size="1.2rem" /> Buses <span class="unit">· minutes</span></div>
    {#if !d.buses}
      <div class="muted big">Bus times aren't coming through from TfL just now.</div>
    {:else}
      {#each d.buses as s (s.letter)}
        <div class="stop">
          <div class="stophead">
            <span class="flag">{s.letter}</span>
            <span class="towards">{s.towards ? `towards ${s.towards}` : s.name}</span>
          </div>
          <div class="routes">
            {#each s.routes as r (r.route)}
              <span class="route"><span class="num">{r.route}</span><span class="mins">{minsText(r.at)}</span></span>
            {:else}
              <span class="muted">Nothing in the next half hour</span>
            {/each}
          </div>
        </div>
      {/each}
    {/if}

    <div class="label roads"><TriangleAlert size="1.1rem" /> Road news{#if d.road_news.length > 1}<span class="unit">· 1 of {d.road_news.length}</span>{/if}</div>
    {#if !d.road_news.length}
      <div class="muted">No major roadworks or incidents near home.</div>
    {/if}
    <ul class="news">
      {#each d.road_news.slice(0, 1) as r}
        <li>
          <div class="road">
            {r.road}
            <span class="st {r.severity === 'Moderate' ? 'minor' : 'severe'}">{r.closure ? 'Closure' : r.severity}</span>
          </div>
          <div class="why one">{r.summary.replace(/^\[[^\]]+\]\s*/, '')}</div>
          {#if r.on_route_to.length}<div class="onroute">On the way to {r.on_route_to.join(', ')}</div>{/if}
        </li>
      {/each}
    </ul>
  </section>
</div>

<style>
  .travel {
    height: 100%;
    display: grid;
    grid-template-columns: minmax(0, 0.95fr) minmax(0, 1.1fr) minmax(0, 1.15fr);
    gap: 1.2rem;
  }
  .col {
    display: flex;
    flex-direction: column;
    gap: 1rem;
    padding: 1.6rem 1.8rem;
    min-height: 0;
    overflow: hidden;
  }
  .label {
    display: flex;
    align-items: center;
    gap: 0.5rem;
  }
  /* Never squash a block below its content (older TV browsers do, and it overlaps). */
  .col > :global(*),
  .problems > li,
  .deps > li {
    flex-shrink: 0;
  }
  .label.roads {
    margin-top: auto;
    padding-top: 0.6rem;
  }
  .grow {
    flex: 1;
    min-width: 0;
  }
  .muted {
    color: var(--ink-3);
    font-size: 1.3rem;
  }
  .muted.big {
    font-size: 1.7rem;
  }

  /* Status words: colour plus the TfL wording, never colour alone. */
  .st {
    font-weight: 600;
  }
  .st.good {
    color: var(--good);
  }
  .st.minor {
    color: var(--warm);
  }
  .st.severe {
    color: var(--hot);
  }
  .st.closed {
    color: var(--ink-3);
  }

  .sw {
    flex: none;
    width: 0.9rem;
    height: 2.4rem;
    border-radius: 0.3rem;
    box-shadow: 0 0 0 1px rgba(255, 255, 255, 0.25); /* keeps the black Northern line visible */
  }
  .sw.sm {
    width: 0.7rem;
    height: 0.7rem;
    border-radius: 50%;
  }

  .allgood {
    font-size: 4rem;
    font-weight: 700;
    line-height: 1.05;
    color: var(--good);
  }
  .sub {
    font-size: 1.6rem;
    color: var(--ink-2);
    margin-top: -0.4rem;
  }
  ul,
  ol {
    list-style: none;
    margin: 0;
    padding: 0;
  }
  .problems {
    display: flex;
    flex-direction: column;
    gap: 1rem;
  }
  .problems li {
    display: flex;
    gap: 1rem;
    align-items: flex-start;
  }
  .ln {
    font-size: 1.9rem;
    font-weight: 600;
    line-height: 1.2;
  }
  .ln .st {
    font-size: 1.5rem;
    margin-left: 0.4rem;
  }
  .why {
    font-size: 1.3rem;
    line-height: 1.35;
    color: var(--ink-2);
    margin-top: 0.2rem;
    display: -webkit-box;
    -webkit-line-clamp: 2;
    line-clamp: 2;
    -webkit-box-orient: vertical;
    overflow: hidden;
  }
  .gl {
    font-size: 1.3rem;
    color: var(--good);
    font-weight: 600;
    margin-bottom: 0.4rem;
  }
  .chips {
    display: flex;
    flex-wrap: wrap;
    gap: 0.5rem 1.2rem;
  }
  .chip {
    display: inline-flex;
    align-items: center;
    gap: 0.4rem;
    font-size: 1.3rem;
    color: var(--ink-2);
    white-space: nowrap;
  }

  .deps {
    display: flex;
    flex-direction: column;
  }
  .deps li {
    display: flex;
    align-items: center;
    gap: 1.2rem;
    padding: 0.6rem 0;
    border-top: 1px solid var(--line);
  }
  .deps li:first-child {
    border-top: 0;
  }
  .due {
    font-size: 2.1rem;
    font-weight: 600;
    width: 6rem;
    flex: none;
  }
  .dest {
    font-size: 1.7rem;
    font-weight: 500;
    white-space: nowrap;
    overflow: hidden;
    text-overflow: ellipsis;
  }
  .op {
    font-size: 1.15rem;
    color: var(--ink-3);
    white-space: nowrap;
    overflow: hidden;
    text-overflow: ellipsis;
  }
  .right {
    display: flex;
    flex-direction: column;
    align-items: flex-end;
  }
  .plat {
    font-size: 1.15rem;
    color: var(--ink-2);
    white-space: nowrap;
  }
  .exp {
    font-size: 1.5rem;
    font-weight: 600;
    white-space: nowrap;
    color: var(--ink-2);
  }
  .exp.ok {
    color: var(--good);
  }
  .exp.late {
    color: var(--warm);
  }
  .exp.gone {
    color: var(--hot);
  }
  .cancelled .due,
  .cancelled .dest {
    text-decoration: line-through;
    color: var(--ink-3);
  }
  .msg {
    display: flex;
    gap: 0.5rem;
    font-size: 1.2rem;
    color: var(--warm);
  }

  /* Buses: a stop's flag (its letter, white on TfL red), which way it goes, then each route's next buses. */
  .unit {
    text-transform: none;
    letter-spacing: 0;
    color: var(--ink-3);
  }
  .stop {
    display: flex;
    flex-direction: column;
    gap: 0.25rem;
  }
  .stophead {
    display: flex;
    align-items: center;
    gap: 0.7rem;
    min-width: 0;
  }
  .flag {
    flex: none;
    min-width: 2.4rem;
    height: 2.4rem;
    padding: 0 0.4rem;
    border-radius: 1.2rem;
    background: #e1251b;
    color: #fff;
    font-size: 1.15rem;
    font-weight: 700;
    display: flex;
    align-items: center;
    justify-content: center;
  }
  .towards {
    font-size: 1.3rem;
    color: var(--ink-2);
    white-space: nowrap;
    overflow: hidden;
    text-overflow: ellipsis;
  }
  .routes {
    display: flex;
    flex-wrap: wrap;
    gap: 0.2rem 1.4rem;
    padding-left: 3.1rem;
  }
  .route {
    display: inline-flex;
    align-items: baseline;
    gap: 0.5rem;
    font-size: 1.6rem;
  }
  .num {
    font-weight: 700;
    font-size: 1.35rem;
    padding: 0.05rem 0.45rem;
    border-radius: 0.3rem;
    background: var(--bg-raised);
    box-shadow: inset 0 0 0 1px var(--line);
  }
  .mins {
    font-variant-numeric: tabular-nums;
  }
  .news {
    display: flex;
    flex-direction: column;
    gap: 0.8rem;
  }
  .road {
    font-size: 1.5rem;
    font-weight: 600;
  }
  .road .st {
    font-size: 1.2rem;
    margin-left: 0.4rem;
  }
  .why.one {
    -webkit-line-clamp: 1;
    line-clamp: 1;
  }
  .onroute {
    font-size: 1.15rem;
    color: var(--accent);
  }
</style>
