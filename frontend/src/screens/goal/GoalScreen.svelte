<script lang="ts">
  import type { ScreenProps } from '..';

  // Shown as an interrupt when Arsenal score (backend/providers/goals.py); `options` is the goal:
  // { team, scorer, minute, penalty, own_goal, home: {name, score, logo, ours}, away: {...} }.
  type Side = { name: string; score: number; logo?: string | null; ours: boolean };
  let { options }: ScreenProps = $props();

  const home = $derived(options.home as Side);
  const away = $derived(options.away as Side);
  const who = $derived(
    [options.scorer, options.minute, options.penalty ? '(pen)' : ''].filter(Boolean).join(' '),
  );
</script>

<div class="goal">
  <div class="title">GOAL!</div>
  <div class="team">{options.team ?? 'Arsenal'} score</div>
  {#if home && away}
    <div class="score">
      <div class="side" class:ours={home.ours}>
        {#if home.logo}<img src={home.logo} alt="" />{/if}
        <span>{home.name}</span>
      </div>
      <div class="nums">{home.score} – {away.score}</div>
      <div class="side" class:ours={away.ours}>
        {#if away.logo}<img src={away.logo} alt="" />{/if}
        <span>{away.name}</span>
      </div>
    </div>
  {/if}
  {#if who}<div class="who">⚽ {who}</div>{/if}
</div>

<style>
  /* Plain flexbox and margins (no gap, no inset): the TVs run Chromium 68 and 79. */
  .goal {
    height: 100%;
    border-radius: var(--radius);
    overflow: hidden;
    display: flex;
    flex-direction: column;
    align-items: center;
    justify-content: center;
    background: radial-gradient(circle at 50% 35%, #e8213f, #9b0b22 70%);
    color: #fff;
    text-align: center;
  }
  .title {
    font-size: 14rem;
    font-weight: 900;
    line-height: 1;
    letter-spacing: 0.04em;
    text-shadow: 0 0.6rem 2rem rgba(0, 0, 0, 0.35);
    animation: pop 0.9s cubic-bezier(0.2, 1.6, 0.4, 1) both, pulse 1.6s ease-in-out 0.9s infinite;
  }
  .team {
    margin-top: 1rem;
    font-size: 3rem;
    font-weight: 600;
    opacity: 0.9;
  }
  .score {
    display: flex;
    align-items: center;
    justify-content: center;
    margin-top: 3rem;
  }
  .side {
    display: flex;
    flex-direction: column;
    align-items: center;
    width: 22rem;
    font-size: 2.6rem;
    font-weight: 600;
    opacity: 0.8;
  }
  .side.ours {
    opacity: 1;
  }
  .side img {
    width: 7rem;
    height: 7rem;
    object-fit: contain;
    margin-bottom: 1rem;
    filter: drop-shadow(0 0.3rem 0.6rem rgba(0, 0, 0, 0.4));
  }
  .nums {
    margin: 0 3rem;
    font-size: 8rem;
    font-weight: 800;
    font-variant-numeric: tabular-nums;
  }
  .who {
    margin-top: 2.5rem;
    font-size: 3rem;
    font-weight: 500;
  }
  @keyframes pop {
    from {
      transform: scale(0.3);
      opacity: 0;
    }
    to {
      transform: scale(1);
      opacity: 1;
    }
  }
  @keyframes pulse {
    0%,
    100% {
      transform: scale(1);
    }
    50% {
      transform: scale(1.06);
    }
  }
</style>
