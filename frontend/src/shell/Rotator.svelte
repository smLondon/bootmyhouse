<script lang="ts">
  import { onDestroy, onMount, untrack } from 'svelte';
  import { fade } from 'svelte/transition';
  import { screens, type ScreenDef } from '../screens';
  import { clock, inWindow, relativeAge } from '../lib/clock.svelte';
  import { controls, interrupts, loaded, providers, reportState, screenState } from '../lib/store.svelte';
  import type { RotationEntry } from '../lib/types';

  let { rotation, transitionMs }: { rotation: RotationEntry[]; transitionMs: number } = $props();

  const DEFAULT_SECONDS = 20;
  // A screen picked by tapping its name in the footer stays up at least this long.
  const PICKED_SECONDS = 60;

  // ?screen=<id or title> pins one screen (handy when developing a new screen).
  const pinned = new URLSearchParams(location.search).get('screen');
  const pinnedIndex = untrack(() => rotation.findIndex((r) => r.screen === pinned || r.title?.toLowerCase() === pinned));
  let index = $state(Math.max(pinnedIndex, 0));
  let paused = $state(pinnedIndex >= 0);
  let picked = $state(false);
  let timer: ReturnType<typeof setTimeout> | undefined;
  // Bumped on every change so the progress bar animation restarts.
  let generation = $state(0);

  const idsOf = (def: ScreenDef) => (def.provider === undefined ? [] : [def.provider].flat());

  /** What the screen component gets as `data` (see ScreenDef.provider). */
  function dataFor(def: ScreenDef) {
    if (!Array.isArray(def.provider)) return def.provider ? (providers[def.provider]?.data ?? null) : null;
    const ids = def.provider;
    if (!ids.some((id) => providers[id]?.data)) return null;
    return Object.fromEntries(ids.map((id) => [id, providers[id]?.data ?? null]));
  }

  function eligible(entry: RotationEntry) {
    const def = screens[entry.screen];
    if (!def) return false;
    if (entry.hours && !inWindow(new Date(), entry.hours)) return false;
    // Skip screens whose sources have failed and never produced data (e.g. no API key).
    const ps = idsOf(def).map((id) => providers[id]);
    if (ps.length && ps.every((p) => p && !p.data && p.error)) return false;
    // Its data source isn't enabled in config.yaml at all.
    if (ps.length && loaded.providers && ps.every((p) => !p)) return false;
    const data = dataFor(def);
    if (data && def.hasContent && !def.hasContent(data)) return false;
    return true;
  }

  /** In the rotation: can be shown, and isn't one only shown when its name is tapped (`on_tap`). */
  const rotates = (entry: RotationEntry) => !entry.on_tap && eligible(entry);

  function step(dir: 1 | -1) {
    picked = false;
    const n = rotation.length;
    for (let i = 1; i <= n; i++) {
      const next = (((index + dir * i) % n) + n) % n;
      if (rotates(rotation[next])) {
        index = next;
        break;
      }
    }
    schedule();
  }

  function schedule() {
    clearTimeout(timer);
    generation++;
    if (paused || interrupts.current) return;
    timer = setTimeout(() => step(1), seconds * 1000);
  }

  /** Jump straight to a rotation entry (footer tap). */
  function pick(i: number) {
    interrupts.current = null;
    clearTimeout(interruptTimer);
    interruptTimer = undefined;
    index = i;
    picked = true;
    schedule();
  }

  // An interrupt (e.g. doorbell) takes over until it expires, then rotation resumes.
  let interruptTimer: ReturnType<typeof setTimeout> | undefined;
  $effect(() => {
    const it = interrupts.current;
    if (!it) {
      // Closed early (a tap on the athaan's card): back to the rotation now, not when it would have ended.
      if (interruptTimer) {
        clearTimeout(interruptTimer);
        interruptTimer = undefined;
        untrack(() => schedule());
      }
      return;
    }
    if (!screens[it.screen]) {
      // One this page doesn't know (e.g. sent before it reloaded with a new version): ignored, not
      // "Unknown screen".
      console.warn(`interrupt for an unknown screen "${it.screen}": ignored`);
      untrack(() => (interrupts.current = null));
      return;
    }
    clearTimeout(timer);
    clearTimeout(interruptTimer);
    untrack(() => generation++);
    interruptTimer = setTimeout(() => {
      interruptTimer = undefined;
      interrupts.current = null;
      schedule();
    }, (it.seconds ?? 30) * 1000);
  });

  // The thing actually on screen: an interrupt, or the current rotation entry.
  const active = $derived<RotationEntry>(interrupts.current ?? rotation[index]);
  const def = $derived(screens[active.screen]);
  const seconds = $derived(Math.max(active.seconds ?? DEFAULT_SECONDS, picked && !interrupts.current ? PICKED_SECONDS : 0));
  const data = $derived(def ? dataFor(def) : null);
  // For the footer's "Updated …": the first source with data, else the first source.
  const entry = $derived.by(() => {
    const ps = def ? idsOf(def).map((id) => providers[id]) : [];
    return ps.find((p) => p?.data) ?? ps[0];
  });

  // Remote control from /admin.
  controls.next = () => step(1);
  controls.prev = () => step(-1);
  controls.pause = () => {
    paused = true;
    schedule();
  };
  controls.resume = () => {
    paused = false;
    schedule();
  };
  controls.show = (c) => {
    if (c.screen === undefined || !rotation[c.screen]) return;
    pick(c.screen);
  };

  $effect(() => {
    screenState.screen = active.title ?? def?.title ?? active.screen;
    screenState.paused = paused;
    reportState();
  });

  /** A tap or typing on a screen that's used by touch (the loft's): it stays up another minute. */
  function touched() {
    if (!def?.interactive || interrupts.current || paused) return;
    picked = true;
    schedule();
  }

  function onKey(e: KeyboardEvent) {
    // Typing in a box on a screen (a new thing for the loft): not the rotation's keys.
    const el = e.target as HTMLElement | null;
    if (el && (el.tagName === 'INPUT' || el.tagName === 'TEXTAREA')) return touched();
    if (e.key === 'ArrowRight') step(1);
    else if (e.key === 'ArrowLeft') step(-1);
    else if (e.key === ' ') {
      paused = !paused;
      schedule();
    }
  }

  // When the names don't all fit, keep the current one in view.
  // Faded edges show there are more names off to that side.
  let nav: HTMLElement | undefined = $state();
  let moreLeft = $state(false);
  let moreRight = $state(false);
  $effect(() => {
    void [index, interrupts.current, clock.now.getMinutes()]; // re-run when the screen (or the list) changes
    const on = nav?.querySelector<HTMLElement>('.dot.on');
    if (!nav || !on) return;
    const left = on.offsetLeft;
    const right = left + on.offsetWidth;
    if (right > nav.scrollLeft + nav.clientWidth) nav.scrollLeft = right - nav.clientWidth + 24;
    else if (left < nav.scrollLeft) nav.scrollLeft = Math.max(0, left - 24);
    moreLeft = nav.scrollLeft > 1;
    moreRight = nav.scrollLeft + nav.clientWidth < nav.scrollWidth - 1;
  });

  onMount(() => {
    for (const r of rotation) {
      if (!screens[r.screen]) console.warn(`config.yaml rotation: unknown screen "${r.screen}"`);
    }
    if (!paused && !rotates(rotation[index])) step(1);
    else schedule();
  });
  onDestroy(() => {
    clearTimeout(timer);
    clearTimeout(interruptTimer);
  });
</script>

<svelte:window onkeydown={onKey} />

<main onpointerdown={touched}>
  {#key active}
    <section class="stage" transition:fade={{ duration: transitionMs }}>
      {#if !def}
        <div class="placeholder label">Unknown screen “{active.screen}”</div>
      {:else if def.provider && !data}
        <div class="placeholder">
          <p class="label">{def.title}</p>
          <p class="sub">
            {entry?.error
              ? `Couldn't load: ${entry.error}`
              : loaded.providers && !entry
                ? `Not enabled: add "${idsOf(def).join('", "')}" under providers in config.yaml`
                : 'Loading…'}
          </p>
        </div>
      {:else}
        <def.component {data} options={active.options ?? {}} />
      {/if}
    </section>
  {/key}
</main>

<footer>
  <nav bind:this={nav} class:fade-left={moreLeft} class:fade-right={moreRight}>
    {#each rotation as r, i}
      <!-- Only screens that can be shown (not ones waiting for an API key, say), and the current one. -->
      {#if screens[r.screen] && (i === index || eligible(r))}
        <button type="button" class="dot" class:on={!interrupts.current && i === index} onclick={() => pick(i)}>
          {r.title ?? screens[r.screen].title}
        </button>
      {/if}
    {/each}
  </nav>
  <div class="status">
    {#if paused}<span class="paused">paused</span>{/if}
    {#if entry?.updated_at}
      <span class:warn={!!entry.error} title={entry.error ?? ''}>
        {entry.error ? 'Stale · ' : ''}Updated {relativeAge(entry.updated_at, clock.now)}
      </span>
    {/if}
  </div>
  {#key generation}
    <div class="progress" style:animation-duration="{seconds}s" class:still={paused}></div>
  {/key}
</footer>

<style>
  main {
    position: relative;
    min-height: 0;
  }
  .stage {
    position: absolute;
    top: 0; /* not inset: 0 (Chromium 87+; the TVs run 68 and 79) */
    right: 0;
    bottom: 0;
    left: 0;
  }
  .placeholder {
    height: 100%;
    display: grid;
    align-content: center; /* not place-content: Safari 10 */
    justify-items: center;
    text-align: center;
  }
  .placeholder .sub {
    color: var(--ink-3);
    font-size: 1.4rem;
  }

  footer {
    position: relative;
    display: flex;
    align-items: center;
    justify-content: space-between;
    padding-top: 0.8rem;
    font-size: 1.1rem;
    color: var(--ink-3);
  }
  nav {
    position: relative; /* for the buttons' offsetLeft */
    display: flex;
    min-width: 0;
    overflow: hidden;
    margin-left: -0.6rem;
    margin-right: 1.6rem;
  }
  nav.fade-right {
    -webkit-mask-image: linear-gradient(to right, #000 calc(100% - 4rem), transparent);
    mask-image: linear-gradient(to right, #000 calc(100% - 4rem), transparent);
  }
  nav.fade-left {
    -webkit-mask-image: linear-gradient(to right, transparent, #000 4rem);
    mask-image: linear-gradient(to right, transparent, #000 4rem);
  }
  nav.fade-left.fade-right {
    -webkit-mask-image: linear-gradient(to right, transparent, #000 4rem, #000 calc(100% - 4rem), transparent);
    mask-image: linear-gradient(to right, transparent, #000 4rem, #000 calc(100% - 4rem), transparent);
  }
  /* Tap a name to jump to that screen. Padded so it's an easy target on a touchscreen. */
  .dot {
    display: flex;
    align-items: center;
    gap: 0.5rem;
    padding: 0.6rem;
    margin: -0.6rem 0;
    border: 0;
    border-radius: 0.6rem;
    background: none;
    font: inherit;
    color: inherit;
    white-space: nowrap;
    -webkit-tap-highlight-color: transparent;
    transition: color 0.4s;
  }
  .dot:active {
    background: var(--bg-raised);
  }
  .dot::before {
    content: '';
    width: 0.5rem;
    height: 0.5rem;
    border-radius: 50%;
    background: currentColor;
    opacity: 0.5;
  }
  :global(html.no-flex-gap) .dot::before {
    margin-right: 0.5rem; /* old browsers: no flex gap, and ::before isn't a child */
  }
  .dot.on {
    color: var(--ink);
  }
  .dot.on::before {
    background: var(--accent);
    opacity: 1;
  }
  .status {
    flex: none;
    display: flex;
    gap: 1.2rem;
    white-space: nowrap;
  }
  .warn {
    color: var(--warm);
  }
  .paused {
    color: var(--accent);
    text-transform: uppercase;
    letter-spacing: 0.08em;
  }
  .progress {
    position: absolute;
    top: 0;
    left: 0;
    height: 2px;
    width: 100%;
    background: var(--accent);
    opacity: 0.5;
    transform-origin: left;
    animation-name: progress;
    animation-timing-function: linear;
    animation-fill-mode: forwards;
  }
  .progress.still {
    animation: none;
    transform: scaleX(0);
  }
  @keyframes progress {
    from {
      transform: scaleX(0);
    }
    to {
      transform: scaleX(1);
    }
  }
</style>
