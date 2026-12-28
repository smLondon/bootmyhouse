<!--
  Alerts out loud, for the kitchen's Fire tablet: a sound when a new alert appears (the alerts
  provider, as AlertBanners shows them), a ding-dong when the doorbell takes over the screen, and a
  fanfare when Arsenal score (the "GOAL!" screen).
  The same sounds as the iPad's page (backend/phone/ipad.html).

  - information (the dishwasher's finished): a soft chime
  - a warning (a lamp not answering): two rising notes
  - critical (the alarm, the boiler): urgent beeps, again every CRITICAL_EVERY_S for up to
    CRITICAL_FOR_S, until the screen's touched
  - an alert that comes back within REHEAR_H stays silent; from QUIET_FROM to QUIET_TO only the
    critical ones and the doorbell make a sound

  Only where it's wanted: on the Fire tablet by default (its browser calls itself Silk or KF...),
  anywhere with ?sound=1 in the address, and nowhere with ?sound=0 (the TVs stay silent).
  Browsers allow sound only after a touch: until the screen's been touched once, a small "Tap for
  sound" shows in the corner.
-->
<script lang="ts">
  import { onMount } from 'svelte';
  import { interrupts, providers } from '../lib/store.svelte';

  const QUIET_FROM = '20:30';
  const QUIET_TO = '07:00';
  const REHEAR_H = 6;
  const CRITICAL_EVERY_S = 15;
  const CRITICAL_FOR_S = 300;

  type Alert = { id: string; level: 'critical' | 'warning' | 'info'; title: string };

  const asked = new URLSearchParams(location.search).get('sound');
  const enabled = asked === '1' || (asked !== '0' && /Silk|; KF/.test(navigator.userAgent));

  let ctx: AudioContext | null = null;
  let ready = $state(false);

  function audio(): AudioContext | null {
    if (ctx) return ctx;
    const C = window.AudioContext || (window as unknown as { webkitAudioContext?: typeof AudioContext }).webkitAudioContext;
    if (!C) return null;
    try {
      ctx = new C();
    } catch {
      return null;
    }
    return ctx;
  }

  function unlock() {
    const c = audio();
    if (!c) return;
    if (c.state !== 'running') c.resume().catch(() => {});
    ready = c.state === 'running';
    // resume() settles a moment later
    setTimeout(() => (ready = c.state === 'running'), 300);
  }

  function tone(freq: number, at: number, dur: number, vol: number, type: OscillatorType = 'sine') {
    const c = ctx!;
    const t0 = c.currentTime + at;
    const o = c.createOscillator();
    const g = c.createGain();
    o.type = type;
    o.frequency.value = freq;
    g.gain.setValueAtTime(0.0001, t0);
    g.gain.linearRampToValueAtTime(vol, t0 + 0.02);
    g.gain.exponentialRampToValueAtTime(0.0001, t0 + dur);
    o.connect(g);
    g.connect(c.destination);
    o.start(t0);
    o.stop(t0 + dur + 0.05);
  }

  const SOUNDS = {
    bell: () => {
      tone(659, 0, 1.3, 0.5, 'triangle');
      tone(523, 0.5, 1.8, 0.5, 'triangle');
      tone(659, 2.4, 1.3, 0.5, 'triangle');
      tone(523, 2.9, 1.8, 0.5, 'triangle');
    },
    critical: () => {
      for (let i = 0; i < 8; i++) tone(i % 2 ? 660 : 880, i * 0.28, 0.24, 0.35, 'square');
    },
    warning: () => {
      tone(587, 0, 0.4, 0.45);
      tone(880, 0.22, 0.6, 0.45);
    },
    info: () => {
      tone(1047, 0, 1.0, 0.3);
      tone(1319, 0.14, 1.2, 0.25);
    },
    // Arsenal scoring: the office speaker's fanfare (backend/providers/speaker.py CHIMES).
    goal: () => {
      tone(523, 0, 0.3, 0.4, 'triangle');
      tone(659, 0.16, 0.3, 0.4, 'triangle');
      tone(784, 0.32, 0.3, 0.4, 'triangle');
      tone(1047, 0.48, 0.55, 0.45, 'triangle');
      tone(784, 0.86, 0.22, 0.4, 'triangle');
      tone(1047, 1.02, 1.3, 0.5, 'triangle');
    },
  };

  function play(kind: keyof typeof SOUNDS) {
    if (!enabled || !ctx || ctx.state !== 'running') return;
    try {
      SOUNDS[kind]();
    } catch {
      /* no sound, no harm */
    }
  }

  function minutes(hhmm: string) {
    const [h, m] = hhmm.split(':').map(Number);
    return h * 60 + m;
  }
  function quiet() {
    const d = new Date();
    const n = d.getHours() * 60 + d.getMinutes();
    const a = minutes(QUIET_FROM);
    const b = minutes(QUIET_TO);
    return a <= b ? n >= a && n < b : n >= a || n < b;
  }

  // alert id -> when it last sounded (or was there on loading), kept over reloads
  let heard: Record<string, number> = {};
  try {
    heard = JSON.parse(localStorage.getItem('alert-sounds-heard') || '{}') || {};
  } catch {
    heard = {};
  }
  let seen: Record<string, true> | null = null;
  const critical: Record<string, { from: number; last: number; hushed: boolean }> = {};

  function check() {
    const list = ((providers.alerts?.data as { alerts?: Alert[] } | null)?.alerts ?? []) as Alert[];
    if (!providers.alerts) return; // not loaded yet
    const now = Date.now();
    const first = seen === null;
    const ids: Record<string, true> = {};
    for (const a of list) {
      ids[a.id] = true;
      if (a.level === 'critical') {
        const c = (critical[a.id] ??= { from: now, last: 0, hushed: false });
        if (!c.hushed && now - c.from < CRITICAL_FOR_S * 1000 && now - c.last >= CRITICAL_EVERY_S * 1000) {
          c.last = now;
          play('critical');
        }
        continue;
      }
      if (seen && seen[a.id]) continue;
      const before = heard[a.id];
      heard[a.id] = now;
      if (first || (before && now - before < REHEAR_H * 3600_000) || quiet()) continue;
      play(a.level === 'warning' ? 'warning' : 'info');
    }
    for (const id of Object.keys(critical)) if (!ids[id]) delete critical[id];
    for (const id of Object.keys(heard)) if (now - heard[id] > 2 * 86400_000) delete heard[id];
    seen = ids;
    try {
      localStorage.setItem('alert-sounds-heard', JSON.stringify(heard));
    } catch {
      /* private mode */
    }
  }

  // New alerts as they arrive, and the critical ones' repeats.
  $effect(() => {
    void providers.alerts?.data;
    if (enabled) check();
  });

  // The doorbell: its screen taking over.
  let lastBell: Interrupt | null = null;
  type Interrupt = typeof interrupts.current;
  $effect(() => {
    const i = interrupts.current;
    if (enabled && i && i !== lastBell && i.screen === 'doorbell') play('bell');
    if (enabled && i && i !== lastBell && i.screen === 'goal') play('goal'); // quiet hours or not: the family's choice
    lastBell = i;
  });

  // A touch: sound allowed from now on, and the critical beeps quietened.
  function touched() {
    unlock();
    for (const c of Object.values(critical)) c.hushed = true;
  }

  onMount(() => {
    if (!enabled) return;
    audio();
    ready = ctx?.state === 'running';
    const opts = { capture: true, passive: true };
    for (const ev of ['pointerup', 'touchend', 'click']) window.addEventListener(ev, touched, opts);
    const repeat = setInterval(() => {
      ready = ctx?.state === 'running';
      if (Object.keys(critical).length) check();
    }, 5000);
    return () => {
      clearInterval(repeat);
      for (const ev of ['pointerup', 'touchend', 'click']) window.removeEventListener(ev, touched, opts);
    };
  });
</script>

{#if enabled && !ready}
  <div class="tap" aria-hidden="true">Tap for sound</div>
{/if}

<style>
  .tap {
    position: fixed;
    left: 1rem;
    bottom: 1rem;
    z-index: 50;
    padding: 0.4rem 0.9rem;
    border-radius: 1rem;
    background: rgba(0, 0, 0, 0.55);
    color: #ffc94d;
    font-size: 1.1rem;
    pointer-events: none;
  }
</style>
