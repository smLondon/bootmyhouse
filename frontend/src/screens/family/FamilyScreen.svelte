<script lang="ts">
  import { CalendarDays, CircleCheck } from '@lucide/svelte';
  import type { ScreenProps } from '..';
  import { clock, display, formatTime } from '../../lib/clock.svelte';
  import { fit } from '../../lib/fit';
  import { MEMBER_COLORS, type FamilyData, type FamilyEvent } from './types';

  let { data }: ScreenProps<FamilyData> = $props();
  const d = $derived(data!);

  const midnight = (t: Date) => new Date(t.getFullYear(), t.getMonth(), t.getDate());

  /** "Today 11:45", "Tomorrow", "Wed 16:00". All-day events that started earlier count from today. */
  function when(e: FamilyEvent, now: Date) {
    const today = midnight(now);
    const start = e.all_day ? new Date(`${e.start}T00:00`) : new Date(e.start);
    const day = midnight(start < today ? today : start);
    const diff = Math.round((day.getTime() - today.getTime()) / 86_400_000);
    const label =
      diff === 0
        ? 'Today'
        : diff === 1
          ? 'Tomorrow'
          : new Intl.DateTimeFormat(display.locale, { weekday: 'short' }).format(day);
    const time = e.all_day || start < today ? '' : ` ${formatTime(start)}`;
    return { text: label + time, today: diff === 0, soon: diff <= 1 };
  }

  type Line = { kind: 'event' | 'note'; text: string; today: boolean; title: string };

  /** Today's and tomorrow's events, then notes, then the rest of the week. */
  function linesFor(m: { events: FamilyEvent[]; notes: string[] }, now: Date): Line[] {
    const events = m.events.map((e) => ({ kind: 'event' as const, ...when(e, now), title: e.title }));
    const notes = m.notes.map((n) => ({ kind: 'note' as const, text: '', today: false, soon: false, title: n }));
    return [...events.filter((e) => e.soon), ...notes, ...events.filter((e) => !e.soon)];
  }

  function initials(name: string) {
    return name
      .split(/\s+/)
      .map((w) => w[0])
      .join('')
      .slice(0, 2)
      .toUpperCase();
  }

  const cols = $derived(d.members.length <= 4 ? 2 : d.members.length <= 6 ? 3 : 4);
</script>

<div class="family">
  {#if !d.calendar_ok}<div class="label warn">Calendar not loaded yet</div>{/if}
  <ul class="grid" style:--cols={cols}>
    {#each d.members as m, i (m.id)}
      {@const lines = linesFor(m, clock.now)}
      <li class="panel member" style:--c={MEMBER_COLORS[i % MEMBER_COLORS.length]}>
        <div class="who">
          <div class="avatar">
            {#if m.photo}
              <img src={m.photo} alt="" />
            {:else}
              <span>{initials(m.name)}</span>
            {/if}
          </div>
          <div>
            <div class="name">{m.name}</div>
            {#if m.role}<div class="role">{m.role}</div>{/if}
          </div>
        </div>

        {#if lines.length}
          <ul class="items" use:fit={lines}>
            {#each lines as line}
              <li class="item" class:today={line.today} class:note={line.kind === 'note'}>
                {#if line.kind === 'event'}
                  <span class="when"><CalendarDays size="1.3rem" />{line.text}</span>
                {:else}
                  <span class="when"><CircleCheck size="1.3rem" /></span>
                {/if}
                <span class="what">{line.title}</span>
              </li>
            {/each}
            <li class="more"></li>
          </ul>
        {:else}
          <p class="quiet">Nothing planned this week</p>
        {/if}
      </li>
    {/each}
  </ul>
</div>

<style>
  .family {
    height: 100%;
    display: flex;
    flex-direction: column;
    gap: 1.2rem;
  }
  .warn {
    color: var(--warm);
  }
  .grid {
    list-style: none;
    margin: 0;
    padding: 0;
    display: grid;
    grid-template-columns: repeat(var(--cols), minmax(0, 1fr));
    grid-auto-rows: minmax(0, 1fr);
    gap: 1.2rem;
    flex: 1;
    min-height: 0;
  }
  .member {
    position: relative;
    display: flex;
    flex-direction: column;
    gap: 1.1rem;
    padding: 1.4rem 1.8rem;
    min-height: 0;
    overflow: hidden;
    border-top: 0.3rem solid var(--c);
  }
  .who {
    display: flex;
    align-items: center;
    gap: 1.4rem;
  }
  .avatar {
    flex: none;
    width: 5.6rem;
    height: 5.6rem;
    border-radius: 50%;
    overflow: hidden;
    display: grid;
    place-items: center;
    background: color-mix(in srgb, var(--c) 22%, var(--bg-raised));
    box-shadow: 0 0 0 0.25rem var(--c);
  }
  .avatar img {
    width: 100%;
    height: 100%;
    object-fit: cover;
  }
  .avatar span {
    font-size: 2.2rem;
    font-weight: 600;
    color: var(--c);
  }
  .name {
    font-size: 2.6rem;
    font-weight: 600;
    line-height: 1.1;
  }
  .role {
    font-size: 1.4rem;
    color: var(--ink-3);
  }

  .items {
    list-style: none;
    margin: 0;
    padding: 0;
    display: flex;
    flex-direction: column;
    gap: 0.45rem;
    flex: 1 1 0;
    min-height: 0;
    overflow: hidden;
  }
  .items li {
    display: flex;
    align-items: baseline;
    gap: 1rem;
    font-size: 1.45rem;
    line-height: 1.35;
    color: var(--ink-2);
    white-space: nowrap;
  }
  .when {
    flex: none;
    display: inline-flex;
    align-items: center;
    gap: 0.5rem;
    font-size: 1.25rem;
    font-weight: 600;
    color: var(--ink-3);
    align-self: center;
  }
  .what {
    overflow: hidden;
    text-overflow: ellipsis;
  }
  .items li.today {
    color: var(--ink);
  }
  .items li.today .when {
    color: var(--c);
  }
  .items li.note .when {
    color: var(--c);
  }
  .items li.note {
    color: var(--ink);
  }
  /* Top-right of the card, so it doesn't take a line from the list. */
  .items li.more {
    position: absolute;
    top: 1.6rem;
    right: 1.6rem;
    padding: 0.2rem 0.9rem;
    border-radius: 99rem;
    background: var(--bg-raised);
    color: var(--ink-2);
    font-size: 1.2rem;
    font-weight: 600;
  }
  .quiet {
    margin: 0;
    font-size: 1.4rem;
    color: var(--ink-3);
  }
</style>
