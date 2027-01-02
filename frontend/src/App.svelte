<script lang="ts">
  import { onMount } from 'svelte';
  import ClockBar from './shell/ClockBar.svelte';
  import Rotator from './shell/Rotator.svelte';
  import AlertSounds from './shell/AlertSounds.svelte';
  import { connect, controls, interrupts, loadConfig, reportState, screenState } from './lib/store.svelte';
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

  // A TV on the DOS, Teletext or sports-news dashboard, brought here for the athaan card
  // (?after_athaan=dos, backend/providers/tv.py), or a screen the sports news was showing for a
  // match, brought here for the athaan or the alarm (?after=/ssn?match=1&back=/): back to it once
  // the card's gone (or anything after it, the doorbell say), or after 5 minutes if no card ever came.
  const q = new URLSearchParams(location.search);
  const afterAthaan = q.get('after_athaan');
  const afterPath = q.get('after') ?? '';
  const backTo = afterAthaan === 'dos' || afterAthaan === 'teletext' || afterAthaan === 'ssn' ? `/${afterAthaan}`
    : /^\/(ssn|dos|teletext)(\?[\w=&%./-]*)?$/.test(afterPath) ? afterPath : null;
  if (backTo) {
    let seen = false;
    const back = () => location.replace(backTo);
    setTimeout(() => !seen && back(), 5 * 60 * 1000);
    $effect(() => {
      const it = interrupts.current;
      if (it?.screen === 'athaan' || it?.screen === 'alarm') seen = true;
      else if (seen && !it) back();
    });
  }

  // A Premier League or Champions League match on: the kitchen's Fire tablet, the office TV (a
  // Chromecast) and the dining room's LG switch to the sports news (core/ssn_goals.py), which
  // comes back here after. Once per spell of matches ("since"): one sent back by hand stays back.
  // Not while the screen's off for the night, nor while something's taken it over.
  const SWITCHES = /Silk|\bKF[A-Z]{2,}|Web0S|webOS|CrKey/.test(navigator.userAgent) && !backTo && !q.has('no_ssn');
  if (SWITCHES) {
    const look = async () => {
      try {
        // (the kitchen's rotation keeps it on the sports news for a match itself: below)
        if (localStorage.getItem('view-rotates') === '1') return;
        const m = await (await fetch('/api/ssn/match', { cache: 'no-store' })).json();
        if (!m.live || String(m.since) === localStorage.getItem('ssn-match-done')) return;
        if (screenState.mode === 'off' || interrupts.current) return;
        localStorage.setItem('ssn-match-done', String(m.since));
        location.assign('/ssn?match=1&back=/');
      } catch {
        // the next look tries again
      }
    };
    setTimeout(look, 20_000);
    setInterval(look, 60_000);
  }

  // The kitchen's Fire tablet takes turns between this, the sports news and Teletext (core/views.py,
  // /api/view; the other pages have the same in backend/phone/view.js). The kiosk app reloads /
  // now and then: this sends it on to whichever it should be showing. Opened with ?hand=1 (the
  // back button on those pages): picked by hand, so it stays here till this slot's over. Not while
  // an alarm or athaan took the screen (backTo), nor while something's taken it over.
  if (!backTo) {
    let first = true;
    const lookView = async () => {
      try {
        const r = await (await fetch('/api/view', { cache: 'no-store' })).json();
        if (r.rotates) localStorage.setItem('view-rotates', '1');
        else localStorage.removeItem('view-rotates');
        if (!r.rotates) return;
        if (first) {
          first = false;
          if (q.has('hand') && r.view !== '/' && r.why !== 'night')
            localStorage.setItem('view-hand', JSON.stringify({ path: '/', slot: r.slot }));
        }
        if (interrupts.current) return;
        let h: { path: string; slot: string } | null = null;
        try { h = JSON.parse(localStorage.getItem('view-hand') || 'null'); } catch { /* none */ }
        const want = h && h.slot === r.slot && r.why !== 'night' ? h.path : r.view;
        if (want !== '/') location.replace(`${want}?view=1&back=${encodeURIComponent('/?hand=1')}`);
      } catch {
        // the next look tries again
      }
    };
    setTimeout(lookView, 3000);
    setInterval(lookView, 30_000);
  }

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
<!-- Small ways to the DOS (/dos), Teletext (/teletext) and sports-news (/ssn) dashboards, which come back here (?back=/) -->
{#if mode !== 'off'}
  <a class="ssn" href="/ssn?back=/" title="Sports news dashboard">SSN</a>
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
  .teletext,
  .ssn {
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
  .ssn {
    right: 7.6rem;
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
