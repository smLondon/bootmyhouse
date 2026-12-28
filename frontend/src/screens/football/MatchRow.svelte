<script lang="ts">
  import { formatTime } from '../../lib/clock.svelte';
  import type { Match } from './types';

  let { match, favourites }: { match: Match; favourites: string[] } = $props();

  const live = $derived(match.status === 'IN_PLAY' || match.status === 'PAUSED' || match.status === 'LIVE');
  const played = $derived(match.score.home != null && match.score.away != null);
  const fav = (name: string) => favourites.includes(name);
  const winner = $derived(
    !played || live ? null : match.score.home! > match.score.away! ? 'home' : match.score.home! < match.score.away! ? 'away' : null,
  );
</script>

<div class="row" class:live class:fav={fav(match.home.name) || fav(match.away.name)}>
  <span class="team home" class:win={winner === 'home'}>
    <span class="nm">{match.home.name}</span>
    {#if match.home.crest}<img src={match.home.crest} alt="" />{/if}
  </span>
  <span class="mid">
    {#if played}
      <span class="score">{match.score.home}–{match.score.away}</span>
      {#if live}<span class="min">{match.status === 'PAUSED' ? 'HT' : match.minute ? `${match.minute}′` : 'LIVE'}</span>{/if}
    {:else}
      <span class="ko">{formatTime(new Date(match.utc))}</span>
    {/if}
  </span>
  <span class="team away" class:win={winner === 'away'}>
    {#if match.away.crest}<img src={match.away.crest} alt="" />{/if}
    <span class="nm">{match.away.name}</span>
  </span>
</div>

<style>
  .row {
    display: grid;
    grid-template-columns: minmax(0, 1fr) 6rem minmax(0, 1fr);
    align-items: center;
    gap: 0.7rem;
    padding: 0.55rem 0.8rem;
    border-radius: 0.6rem;
    font-size: 1.5rem;
  }
  .row.fav {
    background: color-mix(in srgb, var(--accent) 12%, transparent);
  }
  .team {
    display: flex;
    align-items: center;
    gap: 0.7rem;
    min-width: 0;
    color: var(--ink-2);
  }
  .nm {
    white-space: nowrap;
    overflow: hidden;
    text-overflow: ellipsis;
  }
  .team.home {
    justify-content: flex-end;
  }
  .team.win {
    color: var(--ink);
    font-weight: 600;
  }
  .team img {
    width: 2rem;
    height: 2rem;
    object-fit: contain;
    flex: none;
  }
  .mid {
    display: flex;
    flex-direction: column;
    align-items: center;
  }
  .score {
    font-weight: 700;
    font-size: 1.7rem;
    background: var(--bg-raised);
    border-radius: 0.4rem;
    padding: 0.1rem 0.8rem;
  }
  .live .score {
    background: var(--hot);
    color: #fff;
  }
  .min {
    font-size: 1rem;
    font-weight: 600;
    color: var(--hot);
    margin-top: 0.15rem;
  }
  .ko {
    font-size: 1.5rem;
    color: var(--ink-2);
  }
</style>
