<script lang="ts">
  import { Circle, CircleCheck, ShoppingBasket } from '@lucide/svelte';
  import type { ScreenProps } from '..';
  import { clock, relativeAge } from '../../lib/clock.svelte';
  import { fit } from '../../lib/fit';

  interface Item {
    id: string;
    text: string;
    amount: string | null;
  }
  interface List {
    id: string;
    title: string;
    emoji: string | null;
    groups: { name: string; items: Item[] }[];
    count: number;
    ticked: number;
    updated_at: string | null;
  }

  let { data }: ScreenProps<{ lists: List[] }> = $props();
  const lists = $derived(data!.lists);

  /** One row per item; a group's first item carries its heading (only
   *  worth showing with more than one group), so a heading can't be left
   *  at the foot of a column without its items. */
  const rows = (l: List) =>
    l.groups.flatMap((g) =>
      g.items.map((it, i) => ({ ...it, heading: l.groups.length > 1 && i === 0 ? g.name : null })),
    );

  const updated = (l: List) => (l.updated_at ? relativeAge(new Date(l.updated_at).getTime() / 1000, clock.now) : null);
</script>

<div class="shopping" style:--lists={lists.length}>
  {#each lists as l (l.id)}
    {@const r = rows(l)}
    <section class="panel list">
      <header>
        <h2>
          {#if l.emoji}<span class="emoji">{l.emoji}</span>{:else}<ShoppingBasket size="2.4rem" />{/if}
          {l.title}
        </h2>
        <div class="meta">
          {#if l.count}<span><strong>{l.count}</strong> {l.count === 1 ? 'thing' : 'things'} to get</span>{/if}
          {#if l.ticked}<span class="ticked"><CircleCheck size="1.4rem" />{l.ticked} in the basket</span>{/if}
          {#if updated(l)}<span>· updated {updated(l)}</span>{/if}
        </div>
      </header>
      {#if r.length}
        <ul class="items" class:single={lists.length > 1} use:fit={r}>
          {#each r as row (row.id)}
            <li class="item">
              {#if row.heading}<div class="heading">{row.heading}</div>{/if}
              <div class="thing">
                <Circle size="1.6rem" />
                <span class="text">{row.text}</span>
                {#if row.amount}<span class="amount">{row.amount}</span>{/if}
              </div>
            </li>
          {/each}
          <li class="more"></li>
        </ul>
      {:else}
        <p class="done"><CircleCheck size="3rem" /> Nothing on the list</p>
      {/if}
    </section>
  {/each}
</div>

<style>
  .shopping {
    height: 100%;
    display: grid;
    grid-template-columns: repeat(var(--lists), minmax(0, 1fr));
    gap: var(--gutter);
  }
  .list {
    position: relative;
    min-height: 0;
    display: flex;
    flex-direction: column;
    gap: 1.6rem;
    padding: 2rem 2.4rem;
    overflow: hidden;
  }
  header {
    display: flex;
    align-items: baseline;
    flex-wrap: wrap;
    gap: 0.4rem 2rem;
  }
  h2 {
    margin: 0;
    display: flex;
    align-items: center;
    gap: 0.9rem;
    font-size: 2.8rem;
    font-weight: 600;
  }
  h2 :global(svg) {
    color: var(--good);
    align-self: center;
  }
  .emoji {
    font-size: 2.6rem;
  }
  .meta {
    display: flex;
    align-items: center;
    flex-wrap: wrap;
    gap: 0.4rem 1rem;
    font-size: 1.6rem;
    color: var(--ink-3);
  }
  .meta strong {
    color: var(--ink);
    font-weight: 600;
  }
  .ticked {
    display: inline-flex;
    align-items: center;
    gap: 0.4rem;
    color: var(--good);
  }

  /* Items run down the first column, then the next, like a paper list. */
  .items {
    list-style: none;
    margin: 0;
    padding: 0;
    flex: 1;
    min-height: 0;
    overflow: hidden;
    display: flex;
    flex-direction: column;
    flex-wrap: wrap;
    align-content: flex-start;
  }
  /* Three columns; padding rather than column-gap, which old TV browsers lack. */
  .items > li.item {
    width: calc(100% / 3);
    padding-right: 3.2rem;
  }
  .items.single > li.item {
    width: 100%;
    padding-right: 0;
  }
  .items > li.more {
    position: absolute;
    top: 2.4rem;
    right: 2.4rem;
    padding: 0.2rem 0.9rem;
    border-radius: 99rem;
    background: var(--bg-raised);
    color: var(--ink-2);
    font-size: 1.2rem;
    font-weight: 600;
  }
  .heading {
    padding: 1rem 0 0.4rem;
    font-size: 1.2rem;
    font-weight: 600;
    letter-spacing: 0.08em;
    text-transform: uppercase;
    color: var(--ink-3);
  }
  .item:first-child .heading {
    padding-top: 0;
  }
  .thing {
    display: flex;
    align-items: center;
    gap: 1rem;
    padding: 0.55rem 0;
    border-bottom: 1px solid var(--line);
    font-size: 2.2rem;
    line-height: 1.25;
  }
  .thing > :global(svg) {
    flex: none;
    color: var(--ink-3);
  }
  .thing .text {
    min-width: 0;
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
  }
  .amount {
    flex: none;
    margin-left: auto;
    padding-left: 0.6rem;
    font-size: 1.6rem;
    color: var(--ink-2);
    font-variant-numeric: tabular-nums;
  }
  .done {
    margin: auto;
    display: flex;
    align-items: center;
    gap: 1rem;
    font-size: 2.4rem;
    color: var(--ink-2);
  }
  .done :global(svg) {
    color: var(--good);
  }
</style>
