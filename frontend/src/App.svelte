<script lang="ts">
  import { onMount } from 'svelte';
  import ClockBar from './shell/ClockBar.svelte';
  import Rotator from './shell/Rotator.svelte';
  import AlertSounds from './shell/AlertSounds.svelte';
  import { connect, controls, loadConfig, reportState, screenState } from './lib/store.svelte';
  import { clock, display } from './lib/clock.svelte';
  import { modeAt, night, override } from './lib/night.svelte';
  import type { DashboardConfig } from './lib/types';

  let config = $state<DashboardConfig | null>(null);
  let error = $state<string | null>(null);

  onMount(async () => {
    // The backend may still be starting (e.g. at boot), so keep retrying.
    while (!config) {
      try {
        config = await loadConfig();
        Object.assign(display, {
          locale: config.display.locale ?? display.locale,
          hour12: config.display.hour12 ?? display.hour12,
        });
        night.config = config.night;
        connect();
      } catch (e) {
        error = String(e);
        await new Promise((r) => setTimeout(r, 3000));
      }
    }
  });

  const mode = $derived(modeAt(clock.now));
  $effect(() => {
    screenState.mode = mode;
    reportState();
  });

  const WAKE_SECONDS = $derived(night.config?.wake_on_touch ?? 120);

  // Commands from /admin.
  controls.wake = (c) => override('day', (c.minutes ?? 30) * 60);
  controls.sleep = (c) => override('off', (c.minutes ?? 8 * 60) * 60);
  controls.auto = () => override(null);
  controls.reload = () => location.reload();

  // At night, a tap or key press wakes the screen for a couple of minutes,
  // and is swallowed so it doesn't also change the screen.
  function wakeOnInput(e: Event) {
    if (mode !== 'off') return;
    override('day', WAKE_SECONDS);
    e.stopImmediatePropagation();
    e.preventDefault();
  }
</script>

<svelte:window onkeydowncapture={wakeOnInput} onpointerdowncapture={wakeOnInput} />

<div class="shell" style:filter={mode === 'dim' ? `brightness(${night.config?.dim_brightness ?? 0.45})` : null}>
  <ClockBar location={config?.location} />
  {#if config}
    <Rotator rotation={config.rotation} transitionMs={config.display.transition_ms ?? 800} />
  {:else}
    <main class="waiting">
      <p class="label">Connecting to dashboard server…</p>
      {#if error}<p class="err">{error}</p>{/if}
    </main>
  {/if}
</div>
<div class="night" class:on={mode === 'off'} aria-hidden="true"></div>
<!-- Small ways to the DOS (/dos) and Teletext (/teletext) dashboards, which come back here (?back=/) -->
{#if mode !== 'off'}
  <a class="teletext" href="/teletext?back=/" title="Teletext / Ceefax dashboard">P100</a>
  <a class="dos" href="/dos?back=/" title="DOS dashboard">C:\&gt;</a>
{/if}
<AlertSounds />

<style>
  .shell {
    height: 100%;
    display: grid;
    grid-template-rows: auto 1fr auto;
    grid-template-columns: minmax(0, 1fr); /* never wider than the screen, whatever's in it */
    padding: var(--gutter) var(--gutter) 1.2rem;
    gap: 1.6rem;
  }
  .shell {
    transition: filter 4s;
  }
  /* Overnight: everything goes black. (Turning the monitor off too comes with the Pi setup.) */
  .night {
    position: fixed;
    top: 0; /* not inset: 0 (Chromium 87+; the TVs run 68 and 79) */
    right: 0;
    bottom: 0;
    left: 0;
    background: #000;
    opacity: 0;
    pointer-events: none;
    transition: opacity 0.4s; /* waking: fast, e.g. for the doorbell */
  }
  .night.on {
    opacity: 1;
    transition: opacity 4s; /* going dark: a slow fade */
  }
  .dos,
  .teletext {
    position: fixed;
    top: 0; /* in the gutter above the clock bar's weather */
    right: 0.4rem;
    padding: 0.4rem 0.6rem; /* a bigger target than it looks */
    font-family: var(--mono);
    font-size: 0.85rem;
    color: var(--ink-3);
    opacity: 0.35;
    text-decoration: none;
  }
  .teletext {
    right: 4rem;
  }
  .waiting {
    display: grid;
    align-content: center; /* not place-content: Safari 10 */
    justify-items: center;
    text-align: center;
  }
  .err {
    color: var(--ink-3);
    font-family: var(--mono);
  }
</style>
