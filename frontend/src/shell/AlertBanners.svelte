<!--
  Things needing attention (the alerts provider), as banners across the top of a screen.
  Nothing at all while all's well. The most urgent first; a few at most, then "and N more".
-->
<script lang="ts">
  import { Activity, BatteryWarning, CloudOff, CloudRain, Cpu, Droplets, FlameKindling, Info, Lightbulb, LightbulbOff, ShieldAlert, Shirt, Siren, TriangleAlert, UtensilsCrossed, WashingMachine, WifiOff } from '@lucide/svelte';
  import type { Component } from 'svelte';
  import { providers } from '../lib/store.svelte';

  let { max = 3 }: { max?: number } = $props();

  type Alert = { id: string; level: 'critical' | 'warning' | 'info'; icon: string; title: string; detail: string };

  const ICONS: Record<string, Component<any>> = {
    siren: Siren,
    'wifi-off': WifiOff,
    shield: ShieldAlert,
    lamp: Lightbulb,
    'lamp-off': LightbulbOff,
    sensor: Activity,
    battery: BatteryWarning,
    droplets: Droplets,
    dishwasher: UtensilsCrossed,
    washer: WashingMachine,
    'cloud-off': CloudOff,
    'flame-off': FlameKindling,
    cpu: Cpu,
    rain: CloudRain,
    shirt: Shirt,
  };

  const alerts = $derived<Alert[]>((providers.alerts?.data as { alerts?: Alert[] } | null)?.alerts ?? []);
  const shown = $derived(alerts.slice(0, alerts.length > max ? max - 1 : max));
  const more = $derived(alerts.length - shown.length);
</script>

{#if alerts.length}
  <div class="banners" role="status">
    {#each shown as a (a.id)}
      {@const Icon = ICONS[a.icon] ?? (a.level === 'info' ? Info : TriangleAlert)}
      <div class="banner {a.level}">
        <Icon size="1.9rem" />
        <div class="words">
          <div class="title">{a.title}</div>
          {#if a.detail}<div class="detail">{a.detail}</div>{/if}
        </div>
      </div>
    {/each}
    {#if more > 0}
      <div class="banner more">and {more} more</div>
    {/if}
  </div>
{/if}

<style>
  /* Margins, not flex gap: the kitchen tablet's browser predates gap in flexbox. */
  .banners {
    flex: none;
    display: flex;
    flex-wrap: wrap;
    margin: 0 -0.4rem 0.8rem;
  }
  .banner {
    flex: 1 1 22rem;
    display: flex;
    align-items: center;
    min-width: 0;
    margin: 0.4rem;
    padding: 0.8rem 1.2rem;
    border-radius: 1rem;
    background: var(--bg-elevated);
    border: 1px solid var(--line);
    border-left: 0.45rem solid var(--accent);
    color: var(--ink);
  }
  .banner > :global(svg) {
    flex: none;
    margin-right: 0.9rem;
  }
  .banner.warning {
    border-left-color: var(--warm);
  }
  .banner.warning > :global(svg) {
    color: var(--warm);
  }
  .banner.critical {
    border-color: var(--hot);
    border-left-color: var(--hot);
    background: rgba(255, 122, 89, 0.16);
    animation: throb 1.6s ease-in-out infinite;
  }
  .banner.critical > :global(svg) {
    color: var(--hot);
  }
  .banner.info > :global(svg) {
    color: var(--accent);
  }
  @keyframes throb {
    50% {
      background: rgba(255, 122, 89, 0.3);
    }
  }
  .words {
    min-width: 0;
  }
  .title {
    font-size: 1.45rem;
    font-weight: 600;
    white-space: nowrap;
    overflow: hidden;
    text-overflow: ellipsis;
  }
  .detail {
    font-size: 1.1rem;
    color: var(--ink-2);
    white-space: nowrap;
    overflow: hidden;
    text-overflow: ellipsis;
  }
  .banner.more {
    flex: 0 0 auto;
    color: var(--ink-3);
    font-size: 1.2rem;
    border-left-color: var(--line);
  }
</style>
