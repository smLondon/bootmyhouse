<script lang="ts">
  // What's in the loft, for the kitchen tablet. One tap does each thing:
  // - a thing in the loft: it's run out (it moves down to "Run out", with Undo for a few seconds);
  // - a thing that's run out: it's back up there;
  // - "Something else": type a new thing, Enter.
  // Saved on the Pi (backend/providers/loft.py), so the phone and every screen agree.
  import { Package, Plus, Undo2, X } from '@lucide/svelte';
  import type { ScreenProps } from '..';

  interface Loft {
    items: string[];
    out: string[];
    changed: number | null;
  }

  let { data }: ScreenProps<Loft> = $props();
  // What the Pi said after our own change, until the next update arrives by itself.
  let mine = $state<Loft | null>(null);
  $effect(() => {
    void data;
    mine = null;
  });
  const loft = $derived(mine ?? data!);

  let toast = $state<{ text: string; undo?: () => void } | null>(null);
  let toastTimer: ReturnType<typeof setTimeout> | undefined;
  function say(text: string, undo?: () => void) {
    clearTimeout(toastTimer);
    toast = { text, undo };
    toastTimer = setTimeout(() => (toast = null), 8000);
  }

  let busy = $state(false);
  async function send(name: string, there: boolean): Promise<boolean> {
    busy = true;
    try {
      const r = await fetch('/api/loft', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ name, in: there }),
      });
      if (!r.ok) throw new Error(String(r.status));
      mine = await r.json();
      return true;
    } catch {
      say("Couldn't save that: try again");
      return false;
    } finally {
      busy = false;
    }
  }

  async function runOut(name: string) {
    if (busy) return;
    if (await send(name, false)) say(`${name}: run out`, () => send(name, true).then(() => (toast = null)));
  }
  async function putBack(name: string) {
    if (busy) return;
    if (await send(name, true)) say(`${name}: back in the loft`, () => send(name, false).then(() => (toast = null)));
  }

  // A new thing: a box at the top (the tablet's keyboard covers the bottom half).
  let adding = $state(false);
  let text = $state('');
  let input: HTMLInputElement | undefined = $state();
  $effect(() => {
    if (adding) input?.focus();
  });
  async function add(e: Event) {
    e.preventDefault();
    const name = text.trim();
    if (!name || busy) return;
    if (await send(name, true)) {
      say(`${name.charAt(0).toUpperCase() + name.slice(1)}: added to the loft`); // as the Pi saves it
      text = '';
      adding = false;
      input?.blur();
    }
  }
  function cancel() {
    text = '';
    adding = false;
    input?.blur();
  }
</script>

<div class="loft">
  <header>
    <h2><Package size="2.4rem" /> In the loft</h2>
    {#if toast}
      <div class="toast">
        <span>{toast.text}</span>
        {#if toast.undo}<button type="button" onclick={toast.undo}><Undo2 size="1.5rem" /> Undo</button>{/if}
      </div>
    {:else}
      <span class="hint">{loft.items.length ? 'Tap a thing when it runs out' : ''}</span>
    {/if}
  </header>

  {#if adding}
    <form class="panel add" onsubmit={add}>
      <input bind:this={input} bind:value={text} placeholder="What's gone up there?" maxlength="40" autocomplete="off" enterkeyhint="done" />
      <button type="submit" class="go" disabled={!text.trim() || busy}><Plus size="1.8rem" /> Add</button>
      <button type="button" class="cancel" aria-label="Cancel" onclick={cancel}><X size="1.8rem" /></button>
    </form>
  {/if}

  {#if loft.items.length}
    <ul class="items">
      {#each loft.items as name (name)}
        <li><button type="button" class="tile" onclick={() => runOut(name)}>{name}</button></li>
      {/each}
    </ul>
  {:else}
    <p class="empty">Nothing in the loft</p>
  {/if}

  <section class="out">
    <h3 class="label">{loft.out.length ? 'Run out · tap to put back' : 'Add'}</h3>
    <ul>
      {#each loft.out as name (name)}
        <li><button type="button" class="chip" onclick={() => putBack(name)}><Plus size="1.4rem" /> {name}</button></li>
      {/each}
      {#if !adding}
        <li><button type="button" class="chip other" onclick={() => (adding = true)}><Plus size="1.4rem" /> Something else…</button></li>
      {/if}
    </ul>
  </section>

</div>

<style>
  .loft {
    position: relative;
    height: 100%;
    display: flex;
    flex-direction: column;
    gap: 1.4rem;
    min-height: 0;
  }
  header {
    display: flex;
    align-items: center;
    min-height: 5rem;
    justify-content: space-between;
  }
  h2 {
    display: flex;
    align-items: center;
    gap: 0.8rem;
    margin: 0;
    font-size: 2.6rem;
    font-weight: 600;
  }
  .hint {
    color: var(--ink-3);
    font-size: 1.4rem;
  }
  button {
    font: inherit;
    color: inherit;
    border: 0;
    -webkit-tap-highlight-color: transparent;
    touch-action: manipulation;
  }
  ul {
    list-style: none;
    margin: 0;
    padding: 0;
  }

  /* The things up there: big tiles, read from across the kitchen, easy to hit */
  .items {
    flex: 1;
    min-height: 0;
    overflow: hidden;
    display: grid;
    grid-template-columns: repeat(auto-fill, minmax(17rem, 1fr));
    grid-auto-rows: 6.4rem;
    gap: 1rem;
    align-content: start;
  }
  .tile {
    width: 100%;
    height: 100%;
    padding: 0 1.2rem;
    border-radius: var(--radius);
    background: var(--bg-elevated);
    border: 1px solid var(--line);
    font-size: 2rem;
    font-weight: 500;
    line-height: 1.1;
    text-align: left;
    overflow: hidden;
  }
  .tile:active {
    background: var(--bg-raised);
    border-color: var(--warm);
  }
  .empty {
    flex: 1;
    margin: 0;
    color: var(--ink-3);
    font-size: 2rem;
  }

  /* Run out: smaller, dimmer, one tap puts it back */
  .out ul {
    display: flex;
    flex-wrap: wrap;
    gap: 0.8rem;
    margin-top: 0.8rem;
  }
  .chip {
    display: flex;
    align-items: center;
    gap: 0.4rem;
    height: 4rem;
    padding: 0 1.2rem 0 0.9rem;
    border-radius: 2rem;
    background: none;
    border: 1px dashed var(--ink-3);
    color: var(--ink-2);
    font-size: 1.5rem;
  }
  .chip:active {
    background: var(--bg-raised);
  }
  .chip.other {
    border-style: solid;
    border-color: var(--accent);
    color: var(--accent);
  }

  .add {
    display: flex;
    align-items: center;
    gap: 0.8rem;
    padding: 0.8rem;
  }
  .add input {
    flex: 1;
    min-width: 0;
    height: 4.6rem;
    padding: 0 1.2rem;
    border-radius: 0.8rem;
    border: 1px solid var(--line);
    background: var(--bg);
    color: var(--ink);
    font: inherit;
    font-size: 1.8rem;
  }
  .add .go,
  .add .cancel {
    display: flex;
    align-items: center;
    gap: 0.4rem;
    height: 4.6rem;
    padding: 0 1.4rem;
    border-radius: 0.8rem;
    font-size: 1.6rem;
  }
  .add .go {
    background: var(--accent);
    color: #0b0f17;
    font-weight: 600;
  }
  .add .go[disabled] {
    opacity: 0.4;
  }
  .add .cancel {
    background: var(--bg-raised);
  }

  .toast {
    display: flex;
    align-items: center;
    gap: 1.4rem;
    padding: 0.7rem 0.7rem 0.7rem 1.6rem;
    border-radius: 2.4rem;
    background: var(--bg-raised);
    border: 1px solid var(--line);
    font-size: 1.5rem;
    white-space: nowrap;
  }
  .toast button {
    display: flex;
    align-items: center;
    gap: 0.4rem;
    height: 3.6rem;
    padding: 0 1.2rem;
    border-radius: 1.8rem;
    background: var(--accent);
    color: #0b0f17;
    font-weight: 600;
  }
</style>
