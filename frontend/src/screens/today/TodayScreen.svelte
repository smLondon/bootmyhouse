<script lang="ts">
  import { CalendarClock, Car, CircleCheck, ClipboardList, MapPin, Package, Sparkles, TriangleAlert } from '@lucide/svelte';
  import type { ScreenProps } from '..';
  import AlertBanners from '../../shell/AlertBanners.svelte';
  import { clock, display, formatTime } from '../../lib/clock.svelte';
  import { fit } from '../../lib/fit';
  import { MEMBER_COLORS } from '../family/types';
  import type { Deadline, Delivery, TodayData, TodayEvent, TodayMember } from './types';

  let { data }: ScreenProps<TodayData> = $props();
  const d = $derived(data!);

  const members = $derived(new Map(d.members.map((m, i) => [m.id, { ...m, color: MEMBER_COLORS[i % MEMBER_COLORS.length] }])));
  const events = $derived(new Map(d.events.map((e) => [e.id, e])));
  const deadlines = $derived(new Map(d.deadlines.map((x) => [x.id, x])));

  const dayDate = $derived(new Date(`${d.day}T12:00`));
  const heading = $derived(
    `${d.is_tomorrow ? 'Tomorrow' : 'Today'}, ${new Intl.DateTimeFormat(display.locale, { weekday: 'long' }).format(dayDate)}`,
  );

  const time = (iso: string) => formatTime(new Date(iso));
  const place = (loc: string) => loc.split(',')[0].trim();
  const minutes = (s: number) => `${Math.max(1, Math.round(s / 60))} min`;

  /** "Due" (on the day shown), "Due Thu", "Overdue" or "To do". */
  function dueLabel(x: Deadline) {
    if (!x.due) return 'To do';
    const diff = Math.round((new Date(`${x.due}T12:00`).getTime() - dayDate.getTime()) / 86_400_000);
    if (diff < 0) return 'Overdue';
    if (diff === 0) return 'Due';
    return `Due ${new Intl.DateTimeFormat(display.locale, { weekday: 'short' }).format(new Date(`${x.due}T12:00`))}`;
  }

  /** Short names for events, from the day's list where Gemini wrote one. */
  const summaries = $derived(new Map(d.today.map((it) => [it.ref, it.text])));

  /** The clashing events' times, one per line: "18:00–19:30 Layla's football training". */
  function clashTimes(refs: string[]) {
    return refs
      .map((r) => events.get(r))
      .filter((e): e is TodayEvent => !!e && !e.all_day)
      .sort((a, b) => a.start.localeCompare(b.start))
      .map((e) => ({
        id: e.id,
        times: `${time(e.start)}–${time(e.end)}`,
        name: summaries.get(e.id) ?? e.title,
        leave: e.journey ? time(e.journey.leave_by) : null,
      }));
  }

  function clashText(c: TodayData['clashes'][number]) {
    if (c.text) return c.text;
    const titles = c.refs.map((r) => events.get(r)?.title ?? deadlines.get(r)?.title).filter(Boolean);
    return c.kind === 'tight_journey' ? `Tight for time: ${titles.join(' and ')}` : `Overlapping: ${titles.join(', ')}`;
  }

  /** "Amazon parcel arriving today, 14:00–16:00": the wording and times come from code. */
  function parcel(p: Delivery) {
    const hhmm = (t: string) => formatTime(new Date(`${p.date ?? d.day}T${t}`));
    const window = p.from_time && p.to_time ? `${hhmm(p.from_time)}–${hhmm(p.to_time)}` : p.from_time ? `from ${hhmm(p.from_time)}` : p.to_time ? `by ${hhmm(p.to_time)}` : '';
    let when = '';
    if (p.date) {
      const t = clock.now;
      const today = `${t.getFullYear()}-${String(t.getMonth() + 1).padStart(2, '0')}-${String(t.getDate()).padStart(2, '0')}`;
      const diff = Math.round((new Date(`${p.date}T12:00`).getTime() - new Date(`${today}T12:00`).getTime()) / 86_400_000);
      when = diff === 0 ? 'today' : diff === 1 ? 'tomorrow' : new Intl.DateTimeFormat(display.locale, { weekday: 'long' }).format(new Date(`${p.date}T12:00`));
    }
    switch (p.status) {
      case 'ready_to_collect':
        return { text: `${p.shop} parcel to collect`, window: '', sub: [p.collect_from, p.courier].filter(Boolean).join(' · ') };
      case 'missed':
        return { text: `Missed ${p.shop} delivery`, window: '', sub: [p.collect_from ? `Collect from ${p.collect_from}` : 'Rearrange or collect', p.courier].filter(Boolean).join(' · ') };
      default: {
        const verb = p.status === 'out_for_delivery' && (!p.date || when === 'today') ? 'out for delivery' : when ? `arriving ${when}` : 'on its way';
        return { text: `${p.shop} parcel ${verb}`, window, sub: p.courier ?? '' };
      }
    }
  }
  const parcels = $derived((d.deliveries ?? []).map((p) => ({ id: p.id, ...parcel(p) })));

  const who = (ids: string[]) => ids.map((id) => members.get(id)).filter((m): m is TodayMember & { color: string } => !!m);
  const initials = (name: string) => name.slice(0, 1).toUpperCase();
</script>

{#snippet avatars(ids: string[])}
  {#if ids.length}
    <span class="avatars">
      {#each who(ids) as m (m.id)}
        <span class="avatar" style:--c={m.color} title={m.name}>
          {#if m.photo}<img src={m.photo} alt="" />{:else}{initials(m.name)}{/if}
        </span>
      {/each}
    </span>
  {/if}
{/snippet}

<div class="today">
  <AlertBanners />
  <div class="cols">
    <section class="panel day">
      <h2><CalendarClock size="2rem" /> {heading}</h2>
      {#if d.today.length}
        <ul class="list" use:fit={d.today}>
          {#each d.today as it (it.ref)}
            {@const e = events.get(it.ref)}
            {@const x = deadlines.get(it.ref)}
            <li class="item row">
              <div class="when">
                {#if e}
                  {#if e.all_day}<span class="t small">All day</span>
                  {:else}<span class="t">{time(e.start)}</span><span class="until">–{time(e.end)}</span>{/if}
                {:else if x}
                  {@const label = dueLabel(x)}
                  <span class="due" class:urgent={label === 'Overdue' || label === 'Due today'}>{label}</span>
                {/if}
              </div>
              <div class="what">
                <div class="title">{@render avatars(e?.people ?? x?.people ?? [])}<span>{it.text}</span></div>
                {#if e && (e.location || e.journey)}
                  <div class="sub">
                    {#if e.location}<span class="loc"><MapPin size="1.3rem" />{place(e.location)}</span>{/if}
                    {#if e.journey}
                      <span class="leave"><Car size="1.4rem" />Leave {time(e.journey.leave_by)} · {minutes(e.journey.duration_s)} drive</span>
                    {/if}
                  </div>
                {:else if x?.from}
                  <div class="sub">{x.from}</div>
                {/if}
              </div>
            </li>
          {/each}
          <li class="more"></li>
        </ul>
      {:else}
        <p class="quiet">{d.calendar_ok ? 'Nothing planned' : 'Calendar not loaded yet'}</p>
      {/if}
      {#if d.source === 'gemini'}
        <div class="credit"><Sparkles size="1.1rem" /> Summaries by Gemini · times from your calendar and Google Maps</div>
      {:else if d.source === 'ollama'}
        <div class="credit"><Sparkles size="1.1rem" /> Summaries by the backup model (Gemini unavailable) · times from your calendar and Google Maps</div>
      {/if}
    </section>

    <div class="side">
      <section class="panel remember">
        <h2><ClipboardList size="2rem" /> Don't forget</h2>
        {#if d.dont_forget.length || parcels.length}
          <ul class="list" use:fit={[parcels, d.dont_forget]}>
            {#each parcels as p (p.id)}
              <li class="item note parcel">
                <Package size="1.7rem" />
                <span class="text">
                  {p.text}{#if p.window},&nbsp;<span class="window">{p.window}</span>{/if}
                  {#if p.sub}<span class="via">{p.sub}</span>{/if}
                </span>
              </li>
            {/each}
            {#each d.dont_forget as it}
              <li class="item note">
                <CircleCheck size="1.7rem" />
                <span class="text">{it.text}</span>
                {@render avatars(it.people)}
              </li>
            {/each}
            <li class="more"></li>
          </ul>
        {:else}
          <p class="quiet">Nothing to remember</p>
        {/if}
      </section>

      <section class="panel clashes">
        <h2><TriangleAlert size="2rem" /> Potential clashes</h2>
        {#if d.clashes.length}
          <ul class="list" use:fit={d.clashes}>
            {#each d.clashes as c}
              <li class="item clash">
                <div class="text">{clashText(c)}</div>
                {#each clashTimes(c.refs) as t (t.id)}
                  <div class="sub"><span class="times">{t.times}</span> {t.name}{#if t.leave}<span class="leave-at">&nbsp;· leave {t.leave}</span>{/if}</div>
                {/each}
              </li>
            {/each}
            <li class="more"></li>
          </ul>
        {:else}
          <p class="quiet ok"><CircleCheck size="1.7rem" /> No clashes spotted</p>
        {/if}
      </section>
    </div>
  </div>
</div>

<style>
  .today {
    height: 100%;
    display: flex;
    flex-direction: column;
  }
  .credit {
    display: flex;
    align-items: center;
    gap: 0.5rem;
    font-size: 1.2rem;
    color: var(--ink-3);
    white-space: nowrap;
  }
  .cols {
    flex: 1;
    min-height: 0;
    display: grid;
    grid-template-columns: minmax(0, 1.2fr) minmax(0, 1fr);
    gap: var(--gutter);
  }
  /* Don't forget takes the room; clashes take what they need, up to half. */
  .side {
    min-height: 0;
    display: flex;
    flex-direction: column;
    gap: var(--gutter);
  }
  .remember {
    flex: 1 1 0;
  }
  .clashes {
    flex: 0 1 auto;
    max-height: 55%;
  }
  .clashes .list {
    flex: 0 1 auto;
  }
  section {
    position: relative;
    min-height: 0;
    display: flex;
    flex-direction: column;
    gap: 1.2rem;
    padding: 1.8rem 2.2rem;
    overflow: hidden;
  }
  h2 {
    margin: 0;
    display: flex;
    align-items: center;
    gap: 0.8rem;
    font-size: 2.2rem;
    font-weight: 600;
  }
  .day h2 :global(svg) {
    color: var(--accent);
  }
  .remember h2 :global(svg) {
    color: var(--good);
  }
  .clashes h2 :global(svg) {
    color: var(--warm);
  }

  .list {
    list-style: none;
    margin: 0;
    padding: 0;
    flex: 1 1 0;
    min-height: 0;
    overflow: hidden;
    display: flex;
    flex-direction: column;
    gap: 1.3rem;
  }
  .list > li.more {
    position: absolute;
    top: 2rem;
    right: 2rem;
    padding: 0.2rem 0.9rem;
    border-radius: 99rem;
    background: var(--bg-raised);
    color: var(--ink-2);
    font-size: 1.2rem;
    font-weight: 600;
  }

  /* The day's list: a time column, then what and where. */
  .row {
    flex-shrink: 0;
    display: grid;
    grid-template-columns: 8.4rem minmax(0, 1fr);
    gap: 1.4rem;
    align-items: start;
  }
  .when {
    display: flex;
    flex-direction: column;
    line-height: 1.1;
  }
  .t {
    font-size: 2.4rem;
    font-weight: 600;
    font-variant-numeric: tabular-nums;
  }
  .t.small {
    font-size: 1.6rem;
    color: var(--ink-2);
    padding-top: 0.4rem;
  }
  .until {
    font-size: 1.3rem;
    color: var(--ink-3);
    font-variant-numeric: tabular-nums;
  }
  .due {
    margin-top: 0.3rem;
    align-self: flex-start;
    padding: 0.2rem 0.7rem;
    border-radius: 0.5rem;
    background: var(--bg-raised);
    color: var(--ink-2);
    font-size: 1.3rem;
    font-weight: 600;
    white-space: nowrap;
  }
  .due.urgent {
    color: var(--warm);
  }
  .what {
    min-width: 0;
  }
  .title {
    display: flex;
    align-items: center;
    gap: 0.8rem;
    font-size: 2.1rem;
    font-weight: 500;
    line-height: 1.25;
  }
  .title > span:last-child {
    min-width: 0;
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
  }
  .sub {
    display: flex;
    flex-wrap: wrap;
    gap: 0.3rem 1.4rem;
    margin-top: 0.3rem;
    font-size: 1.4rem;
    color: var(--ink-3);
  }
  .loc,
  .leave {
    display: inline-flex;
    align-items: center;
    gap: 0.4rem;
    white-space: nowrap;
  }
  .leave {
    color: var(--cool);
    font-weight: 500;
  }

  .avatars {
    flex: none;
    display: inline-flex;
  }
  .avatar {
    width: 2.6rem;
    height: 2.6rem;
    border-radius: 50%;
    overflow: hidden;
    display: inline-grid;
    place-items: center;
    font-size: 1.2rem;
    font-weight: 700;
    color: var(--c);
    background: var(--bg-raised);
    box-shadow: 0 0 0 0.18rem var(--c);
  }
  .avatar + .avatar {
    margin-left: -0.5rem;
  }
  .avatar img {
    width: 100%;
    height: 100%;
    object-fit: cover;
  }

  .note {
    flex-shrink: 0;
    display: flex;
    align-items: center;
    gap: 0.9rem;
    font-size: 1.8rem;
    line-height: 1.3;
  }
  .note > :global(svg) {
    flex: none;
    color: var(--good);
  }
  .note .text {
    min-width: 0;
    flex: 1;
  }
  .parcel > :global(svg) {
    color: var(--warm);
  }
  .window {
    white-space: nowrap;
    font-weight: 600;
  }
  .via {
    display: block;
    font-size: 1.4rem;
    color: var(--ink-3);
  }

  .clash {
    flex-shrink: 0;
    padding-left: 1.2rem;
    border-left: 0.3rem solid var(--warm);
  }
  .clash .text {
    font-size: 1.8rem;
    line-height: 1.3;
  }
  .clash .text {
    margin-bottom: 0.3rem;
  }
  .clash .sub {
    display: block;
    margin-top: 0.1rem;
    white-space: nowrap;
    overflow: hidden;
    text-overflow: ellipsis;
  }
  .times {
    color: var(--ink-2);
    font-weight: 500;
    font-variant-numeric: tabular-nums;
  }
  .leave-at {
    color: var(--cool);
  }

  .quiet {
    margin: 0;
    display: flex;
    align-items: center;
    gap: 0.6rem;
    font-size: 1.6rem;
    color: var(--ink-3);
  }
  .quiet.ok :global(svg) {
    color: var(--good);
  }
</style>
