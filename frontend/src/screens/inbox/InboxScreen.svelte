<script lang="ts">
  import { AlarmClock, CalendarClock, CircleAlert, Package, Receipt, Reply, School, Sparkles } from '@lucide/svelte';
  import type { Component } from 'svelte';
  import type { ScreenProps } from '..';
  import { clock, display, formatTime } from '../../lib/clock.svelte';

  interface Item {
    title: string;
    detail: string;
    from: string;
    category: 'bill' | 'school' | 'appointment' | 'delivery' | 'deadline' | 'reply' | 'other';
    urgency: 'high' | 'medium' | 'low';
    due: string | null; // YYYY-MM-DD
  }
  interface InboxData {
    generated_at: number;
    emails_read: number;
    headline: string;
    items: Item[];
  }

  let { data }: ScreenProps<InboxData> = $props();
  const d = $derived(data!);

  const ICONS: Record<Item['category'], Component<any>> = {
    bill: Receipt,
    school: School,
    appointment: CalendarClock,
    delivery: Package,
    deadline: AlarmClock,
    reply: Reply,
    other: CircleAlert,
  };

  /** "Due tomorrow", "Overdue", "Fri", "24 Oct"... Appointments and deliveries read as a day, not a deadline. */
  function dueLabel(it: Item): { text: string; late: boolean } | null {
    if (!it.due) return null;
    const [y, m, dd] = it.due.split('-').map(Number);
    const due = new Date(y, m - 1, dd);
    const today = new Date(clock.now.getFullYear(), clock.now.getMonth(), clock.now.getDate());
    const days = Math.round((due.getTime() - today.getTime()) / 86_400_000);
    const isEvent = it.category === 'appointment' || it.category === 'delivery';
    let when: string;
    if (days < 0) return isEvent ? null : { text: 'Overdue', late: true };
    if (days === 0) when = 'today';
    else if (days === 1) when = 'tomorrow';
    else if (days < 7) when = new Intl.DateTimeFormat(display.locale, { weekday: 'long' }).format(due);
    else when = new Intl.DateTimeFormat(display.locale, { day: 'numeric', month: 'short' }).format(due);
    if (isEvent) return { text: when[0].toUpperCase() + when.slice(1), late: false };
    return { text: `Due ${when}`, late: days === 0 };
  }

  const URGENCY = { high: 'Urgent', medium: 'Soon', low: '' };
</script>

<div class="inbox">
  <header>
    <div>
      <div class="label"><Sparkles size="1.1rem" /> From your email</div>
      <h1>{d.headline}</h1>
    </div>
    <div class="meta">Read {d.emails_read} emails · {formatTime(new Date(d.generated_at * 1000))}</div>
  </header>

  <ol class:two={d.items.length > 2} class:dense={d.items.length > 4}>
    {#each d.items as it}
      {@const Icon = ICONS[it.category] ?? CircleAlert}
      {@const due = dueLabel(it)}
      <li class="panel {it.urgency}">
        <span class="icon"><Icon size="2.4rem" /></span>
        <div class="body">
          <div class="title">{it.title}</div>
          <div class="detail">{it.detail}</div>
          <div class="foot">
            {#if URGENCY[it.urgency]}<span class="pill">{URGENCY[it.urgency]}</span>{/if}
            {#if due}<span class="due" class:late={due.late}>{due.text}</span>{/if}
            <span class="from">{it.from}</span>
          </div>
        </div>
      </li>
    {/each}
  </ol>
</div>

<style>
  .inbox {
    height: 100%;
    display: grid;
    grid-template-rows: auto minmax(0, 1fr);
    grid-template-columns: minmax(0, 1fr);
    gap: 1.6rem;
  }
  header {
    display: flex;
    justify-content: space-between;
    align-items: flex-end;
    gap: 2rem;
  }
  .label {
    display: flex;
    align-items: center;
    gap: 0.5rem;
  }
  header > div {
    flex: 1;
    min-width: 0;
  }
  h1 {
    margin: 0.4rem 0 0;
    font-size: 2.4rem;
    font-weight: 600;
    line-height: 1.2;
    white-space: nowrap;
    overflow: hidden;
    text-overflow: ellipsis;
  }
  .meta {
    flex: none;
    font-size: 1.2rem;
    color: var(--ink-3);
    white-space: nowrap;
  }

  ol {
    list-style: none;
    margin: 0;
    padding: 0;
    display: grid;
    grid-auto-rows: minmax(0, 1fr);
    gap: 1.2rem;
    min-height: 0;
    overflow: hidden;
  }
  ol.two {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }
  li {
    display: flex;
    gap: 1.6rem;
    align-items: center;
    padding: 1.6rem 2rem;
    border-left: 0.4rem solid var(--line);
    min-height: 0;
    overflow: hidden;
  }
  li.high {
    border-left-color: var(--hot);
  }
  li.medium {
    border-left-color: var(--warm);
  }
  .icon {
    flex: none;
    display: grid;
    place-items: center;
    width: 4.4rem;
    height: 4.4rem;
    border-radius: 50%;
    background: var(--bg-raised);
    color: var(--accent);
  }
  .body {
    min-width: 0;
  }
  /* Five or six items: three rows, so keep each card to its essentials. */
  .dense li {
    padding: 1rem 1.6rem;
  }
  .dense .title {
    font-size: 1.9rem;
    white-space: nowrap;
    overflow: hidden;
    text-overflow: ellipsis;
  }
  .dense .detail {
    font-size: 1.4rem;
    -webkit-line-clamp: 1;
    line-clamp: 1;
  }
  .dense .foot {
    margin-top: 0.4rem;
  }
  .title {
    font-size: 2.2rem;
    font-weight: 600;
    line-height: 1.2;
  }
  .detail {
    margin-top: 0.4rem;
    font-size: 1.6rem;
    line-height: 1.35;
    color: var(--ink-2);
    display: -webkit-box;
    -webkit-line-clamp: 2;
    line-clamp: 2;
    -webkit-box-orient: vertical;
    overflow: hidden;
  }
  .foot {
    display: flex;
    align-items: center;
    gap: 1rem;
    margin-top: 0.8rem;
    font-size: 1.3rem;
    color: var(--ink-3);
    white-space: nowrap;
  }
  .pill {
    font-size: 1rem;
    font-weight: 600;
    letter-spacing: 0.08em;
    text-transform: uppercase;
    padding: 0.15rem 0.7rem;
    border-radius: 99rem;
    color: var(--bg);
  }
  .high .pill {
    background: var(--hot);
  }
  .medium .pill {
    background: var(--warm);
  }
  .due {
    font-weight: 600;
    color: var(--ink);
  }
  .due.late {
    color: var(--hot);
  }
  .from {
    overflow: hidden;
    text-overflow: ellipsis;
  }
</style>
