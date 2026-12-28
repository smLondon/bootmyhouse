<script lang="ts">
  import { clock } from '../lib/clock.svelte';
  import { providers } from '../lib/store.svelte';
  import { ARABIC, countdown, eventLabel, nextEvent, type PrayerData } from '../screens/prayer/schedule';

  const data = $derived(providers.prayer?.data as PrayerData | null | undefined);
  const next = $derived(data ? nextEvent(data, clock.now) : null);
  // Gentle emphasis in the last 15 minutes before a prayer or jamaat.
  const soon = $derived(next ? next.at.getTime() - clock.now.getTime() < 15 * 60_000 : false);
</script>

{#if next}
  <div class="np" class:soon>
    <div class="ar">{ARABIC[next.prayer.id]}</div>
    <div>
      <div class="what">{eventLabel(next)}</div>
      <div class="when">
        {String(next.at.getHours()).padStart(2, '0')}:{String(next.at.getMinutes()).padStart(2, '0')}
        <span class="in">in {countdown(next.at, clock.now)}</span>
      </div>
    </div>
  </div>
{/if}

<style>
  .np {
    display: flex;
    align-items: center;
    gap: 1.2rem;
    padding: 0.6rem 1.4rem;
    border-radius: 1rem;
    border: 1px solid var(--line);
    transition:
      border-color 0.6s,
      background 0.6s;
  }
  .np.soon {
    border-color: color-mix(in srgb, var(--good) 60%, transparent);
    background: color-mix(in srgb, var(--good) 8%, transparent);
  }
  .ar {
    font-family: 'Amiri', serif;
    font-size: 2.6rem;
    color: var(--ink-2);
  }
  .what {
    font-size: 1.2rem;
    color: var(--ink-3);
  }
  .when {
    white-space: nowrap;
    font-size: 2.4rem;
    font-weight: 600;
    line-height: 1.1;
  }
  .in {
    font-size: 1.4rem;
    font-weight: 500;
    color: var(--good);
    margin-left: 0.4rem;
  }
</style>
