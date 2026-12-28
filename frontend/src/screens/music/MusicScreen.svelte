<!--
  The month on Spotify: the top 5 tracks (Spotify's own list, every device), the top 5 podcasts
  (by time listened, from the Pi's log of plays), and each person's most played track (by the
  devices that are theirs: spotify: listeners: in config.yaml).
-->
<script lang="ts">
  import { Headphones, Mic, Music } from '@lucide/svelte';
  import type { ScreenProps } from '..';
  import { display } from '../../lib/clock.svelte';

  type Item = { title: string; by?: string; art?: string; plays?: number | null };
  type Podcast = { show: string; episode: string; art?: string; episodes: number; minutes: number };
  type Person = { name: string; devices: string[]; top: Item | null; plays: number; minutes: number };
  type Stats = { top_tracks: Item[]; top_source: 'spotify' | 'log'; podcasts: Podcast[]; people: Person[]; since: number | null; plays: number };

  let { data }: ScreenProps<{ stats?: Stats }> = $props();
  const s = $derived(data?.stats);

  const day = (t: number) => new Intl.DateTimeFormat(display.locale, { day: 'numeric', month: 'short' }).format(new Date(t * 1000));
  /** Logged for under a month yet: say since when. */
  const since = $derived(s?.since && Date.now() / 1000 - s.since < 29 * 86400 ? `since ${day(s.since)}` : 'last 30 days');
  const hours = (m: number) => (m >= 90 ? `${Math.round(m / 60)} h` : `${m} min`);
</script>

{#snippet cover(art: string | undefined, big = false)}
  {#if art}<img class="art" class:big src={art} alt="" />{:else}<div class="art blank" class:big><Music size={big ? '3rem' : '2rem'} /></div>{/if}
{/snippet}

{#if s}
  <div class="music">
    <section class="panel">
      <div class="label"><Music size="1.3rem" /> Top tracks <span class="when">{s.top_source === 'spotify' ? 'last 4 weeks' : since}</span></div>
      <ol>
        {#each s.top_tracks as t, i}
          <li>
            <span class="rank">{i + 1}</span>
            {@render cover(t.art)}
            <div class="words">
              <div class="title">{t.title}</div>
              <div class="by">{t.by}</div>
            </div>
            {#if t.plays}<span class="figure">{t.plays}×</span>{/if}
          </li>
        {:else}
          <p class="none">Nothing yet</p>
        {/each}
      </ol>
    </section>

    <section class="panel">
      <div class="label"><Mic size="1.3rem" /> Top podcasts <span class="when">{since}</span></div>
      <ol>
        {#each s.podcasts as p, i}
          <li>
            <span class="rank">{i + 1}</span>
            {@render cover(p.art)}
            <div class="words">
              <div class="title">{p.show}</div>
              <div class="by">{p.episodes > 1 ? `${p.episodes} episodes` : p.episode}</div>
            </div>
            <span class="figure">{hours(p.minutes)}</span>
          </li>
        {:else}
          <p class="none">No podcasts played {since}</p>
        {/each}
      </ol>
    </section>

    <section class="panel people">
      <div class="label"><Headphones size="1.3rem" /> Most played <span class="when">{since}</span></div>
      {#each s.people as p (p.name)}
        <div class="person">
          {@render cover(p.top?.art, true)}
          <div class="words">
            <div class="who">{p.name}</div>
            {#if p.top}
              <div class="title">{p.top.title}</div>
              <div class="by">{p.top.by}{p.top.plays && p.top.plays > 1 ? ` · ${p.top.plays}×` : ''}</div>
            {:else if !p.devices.length}
              <div class="by">Phone not known yet</div>
            {:else}
              <div class="by">Nothing played {since}</div>
            {/if}
          </div>
        </div>
      {/each}
    </section>
  </div>
{/if}

<style>
  .music {
    height: 100%;
    display: grid;
    grid-template-columns: minmax(0, 1fr) minmax(0, 1fr) minmax(0, 1fr);
    gap: var(--gutter);
  }
  .panel {
    min-height: 0;
    overflow: hidden;
    padding: 1.6rem 1.8rem;
    display: flex;
    flex-direction: column;
  }
  .label {
    display: flex;
    align-items: center;
    margin-bottom: 1.2rem;
  }
  .label > :global(svg) {
    margin-right: 0.6rem;
  }
  .when {
    margin-left: auto;
    text-transform: none;
    letter-spacing: 0;
  }
  ol {
    list-style: none;
    margin: 0;
    padding: 0;
    flex: 1;
    display: flex;
    flex-direction: column;
  }
  li {
    flex: 0 0 20%; /* five to a panel; fewer stay at the top */
    display: flex;
    align-items: center;
    min-width: 0;
    min-height: 0;
  }
  .rank {
    flex: none;
    width: 2.2rem;
    font-size: 1.8rem;
    font-weight: 600;
    color: var(--ink-3);
  }
  .art {
    flex: none;
    width: 4.6rem;
    height: 4.6rem;
    border-radius: 0.6rem;
    object-fit: cover;
    margin-right: 1.1rem;
    box-shadow: 0 0 0 1px var(--line);
  }
  .art.big {
    width: 7rem;
    height: 7rem;
    margin-right: 1.4rem;
  }
  .art.blank {
    display: flex;
    align-items: center;
    justify-content: center;
    background: var(--bg-raised);
    color: var(--ink-3);
  }
  .words {
    flex: 1;
    min-width: 0;
  }
  .title {
    font-size: 1.6rem;
    font-weight: 600;
    line-height: 1.25;
    white-space: nowrap;
    overflow: hidden;
    text-overflow: ellipsis;
  }
  .by {
    font-size: 1.25rem;
    color: var(--ink-2);
    white-space: nowrap;
    overflow: hidden;
    text-overflow: ellipsis;
  }
  .figure {
    flex: none;
    margin-left: 1rem;
    font-size: 1.3rem;
    color: var(--ink-3);
  }
  .people {
    justify-content: flex-start;
  }
  .person {
    flex: 1;
    display: flex;
    align-items: center;
    min-width: 0;
    border-top: 1px solid var(--line);
  }
  .label + .person {
    border-top: 0;
  }
  .who {
    font-size: 1.15rem;
    font-weight: 600;
    letter-spacing: 0.06em;
    text-transform: uppercase;
    color: var(--warm);
    margin-bottom: 0.2rem;
  }
  .none {
    color: var(--ink-3);
    font-size: 1.3rem;
  }
</style>
