<script lang="ts">
  import { BellRing, Footprints } from '@lucide/svelte';
  import type { ScreenProps } from '..';
  import { clock, formatTime } from '../../lib/clock.svelte';
  import type { RingData } from '../home/types';

  // Shown as an interrupt when someone rings; `options` comes from the backend:
  // { kind: 'ding' | 'motion', device: string, at: unix seconds }.
  let { data, options }: ScreenProps<RingData> = $props();

  const at: number = $derived(options.at ?? clock.now.getTime() / 1000);
  const bell = $derived(data?.doorbells.find((d) => d.name === options.device) ?? data?.doorbells[0]);
  // The fresh picture takes a few seconds; until then show the previous one, dimmed.
  const fresh = $derived(!!bell?.image && bell.image.at >= at - 5);
  const motion = $derived(options.kind === 'motion');
</script>

<div class="alert">
  {#if bell?.image}
    <img src={bell.image.url} alt="Picture from {bell.name}" class:stale={!fresh} />
  {/if}
  <div class="banner">
    <span class="icon">
      {#if motion}<Footprints size="5rem" />{:else}<BellRing size="5rem" />{/if}
    </span>
    <div>
      <div class="title">{motion ? 'Someone’s by the door' : 'Someone’s at the door'}</div>
      <div class="sub">
        {options.device ?? bell?.name ?? 'Doorbell'} · {formatTime(new Date(at * 1000))}
        {#if !fresh}<span class="wait">· getting a picture…</span>{/if}
      </div>
    </div>
  </div>
</div>

<style>
  .alert {
    position: relative;
    height: 100%;
    border-radius: var(--radius);
    overflow: hidden;
    background: #000;
    box-shadow: inset 0 0 0 0.4rem var(--warm);
  }
  img {
    position: absolute;
    top: 0; /* not inset: 0 (Chromium 87+; the TVs run 68 and 79) */
    right: 0;
    bottom: 0;
    left: 0;
    width: 100%;
    height: 100%;
    object-fit: contain;
    transition: opacity 0.6s;
  }
  img.stale {
    opacity: 0.35;
  }
  .banner {
    position: absolute;
    left: 0;
    right: 0;
    top: 0;
    display: flex;
    align-items: center;
    gap: 2rem;
    padding: 2.4rem 3rem 4rem;
    background: linear-gradient(rgba(0, 0, 0, 0.8), transparent);
  }
  .icon {
    display: grid;
    color: var(--warm);
    animation: ring 1.2s ease-in-out infinite;
    transform-origin: 50% 10%;
  }
  @keyframes ring {
    0%,
    60%,
    100% {
      transform: rotate(0);
    }
    10%,
    30%,
    50% {
      transform: rotate(-14deg);
    }
    20%,
    40% {
      transform: rotate(14deg);
    }
  }
  .title {
    font-size: 5.6rem;
    font-weight: 700;
    line-height: 1.05;
    color: #fff;
  }
  .sub {
    font-size: 2.2rem;
    color: var(--ink-2);
    margin-top: 0.4rem;
  }
  .wait {
    color: var(--ink-3);
  }
</style>
