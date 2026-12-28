<script lang="ts">
  import { Cake, Gift, MapPin, PartyPopper } from '@lucide/svelte';
  import type { ScreenProps } from '..';
  import { clock, display, formatTime } from '../../lib/clock.svelte';
  import { fit } from '../../lib/fit';
  import { MEMBER_COLORS } from '../family/types';

  interface Party {
    title: string;
    start: string;
    end: string;
    all_day: boolean;
    location: string | null;
    people?: string[];
  }
  interface Person {
    id: string;
    name: string;
    role: string | null;
    photo: string | null;
    index: number;
    born: string | null; // YYYY-MM-DD, from the admin page
    show_age: boolean;
    calendar_date: string | null; // their birthday from the calendar, when there's no date of birth
    parties: Party[];
  }

  let { data, options }: ScreenProps<{ members: Person[]; parties: Party[] }> = $props();
  const d = $derived(data!);
  // "sleeps" suits children; `options: { unit: days }` for grown-ups.
  const unit = $derived(options?.unit === 'days' ? 'day' : 'sleep');

  const DAY = 86_400_000;
  const midnight = (t: Date) => new Date(t.getFullYear(), t.getMonth(), t.getDate());
  const ymd = (s: string) => {
    const [y, m, dd] = s.slice(0, 10).split('-').map(Number);
    return new Date(y, m - 1, dd);
  };
  const daysBetween = (a: Date, b: Date) => Math.round((midnight(b).getTime() - midnight(a).getTime()) / DAY);

  /** The birthday in a year; 29 February falls on the 28th in other years. */
  function birthdayIn(born: Date, year: number) {
    const leap = new Date(year, 1, 29).getMonth() === 1;
    if (born.getMonth() === 1 && born.getDate() === 29 && !leap) return new Date(year, 1, 28);
    return new Date(year, born.getMonth(), born.getDate());
  }

  const people = $derived.by(() => {
    const today = midnight(clock.now);
    return d.members
      .filter((m) => m.born || m.calendar_date)
      .map((m) => {
        // Without a date of birth, the calendar's date stands in (and there's no age).
        const born = ymd((m.born ?? m.calendar_date)!);
        let next = birthdayIn(born, today.getFullYear());
        if (next < today) next = birthdayIn(born, today.getFullYear() + 1);
        const last = birthdayIn(born, next.getFullYear() - 1);
        const days = daysBetween(today, next);
        // Their own party, if it's around this birthday (not last year's or next year's).
        const party = m.parties.find((p) => {
          const off = daysBetween(next, ymd(p.start));
          return off >= -35 && off <= 21 && ymd(p.end) > today;
        });
        return {
          ...m,
          color: MEMBER_COLORS[m.index % MEMBER_COLORS.length],
          next,
          days,
          turns: m.born && m.show_age ? next.getFullYear() - born.getFullYear() : null,
          // How far through the year since their last birthday (full on the day).
          progress: days === 0 ? 1 : daysBetween(last, today) / daysBetween(last, next),
          party,
        };
      })
      .sort((a, b) => a.days - b.days || a.index - b.index);
  });

  /** Everyone whose birthday is the soonest (twins share the spotlight). */
  const spotlight = $derived(people.filter((p) => p.days === people[0]?.days));
  const rest = $derived(people.slice(spotlight.length));
  const missing = $derived(d.members.filter((m) => !m.born && !m.calendar_date));
  const byId = $derived(new Map(people.map((p) => [p.id, p])));
  const colorOf = (id: string) => {
    const m = d.members.find((x) => x.id === id);
    return MEMBER_COLORS[(m?.index ?? 0) % MEMBER_COLORS.length];
  };

  const fmt = (date: Date, o: Intl.DateTimeFormatOptions) => new Intl.DateTimeFormat(display.locale, o).format(date);
  const longDate = (t: Date) => fmt(t, { weekday: 'long', day: 'numeric', month: 'long' });
  const shortDate = (t: Date) => fmt(t, { weekday: 'short', day: 'numeric', month: 'short' });

  function ordinal(n: number) {
    const s = ['th', 'st', 'nd', 'rd'];
    const v = n % 100;
    return n + (s[(v - 20) % 10] || s[v] || s[0]);
  }

  /** "3 weeks and 2 days", once it's more than a week away. */
  function weeks(days: number) {
    if (days < 7) return null;
    const w = Math.floor(days / 7);
    const r = days % 7;
    return `${w} week${w === 1 ? '' : 's'}${r ? ` and ${r} day${r === 1 ? '' : 's'}` : ''}`;
  }

  function when(p: Party) {
    const start = p.all_day ? ymd(p.start) : new Date(p.start);
    return shortDate(start) + (p.all_day ? '' : ` · ${formatTime(start)}`);
  }
  /** "Zara, Sara and Rayan" */
  const listNames = (names: string[]) =>
    names.length < 2 ? names.join('') : `${names.slice(0, -1).join(', ')} and ${names[names.length - 1]}`;
  const place = (loc: string) => loc.split(',')[0].trim();
  const initial = (name: string) => name.slice(0, 1).toUpperCase();

  // The photo's ring: how much of the year has gone since the last birthday.
  const R = 47;
  const C = 2 * Math.PI * R;

  // Confetti for the day itself: fixed pieces, so it looks the same each visit.
  const CONFETTI = Array.from({ length: 36 }, (_, i) => ({
    left: (i * 37) % 100,
    delay: ((i * 7) % 30) / 10,
    duration: 4 + ((i * 13) % 30) / 10,
    color: MEMBER_COLORS[i % MEMBER_COLORS.length],
    tilt: (i * 47) % 360,
  }));
</script>

{#snippet face(p: { name: string; photo: string | null }, cls: string)}
  <span class={cls}>
    {#if p.photo}<img src={p.photo} alt="" />{:else}<span>{initial(p.name)}</span>{/if}
  </span>
{/snippet}

<div class="birthdays">
  {#if spotlight.length}
  <section class="panel hero" class:today={spotlight[0]?.days === 0} style:--c={spotlight[0]?.color}>
    {#if spotlight[0]?.days === 0}
      <div class="confetti" aria-hidden="true">
        {#each CONFETTI as c}
          <i
            style:left="{c.left}%"
            style:background={c.color}
            style:animation-delay="{c.delay}s"
            style:animation-duration="{c.duration}s"
            style:--tilt="{c.tilt}deg"
          ></i>
        {/each}
      </div>
    {/if}

    <div class="stars" class:many={spotlight.length > 1}>
      {#each spotlight as p (p.id)}
        <div class="star" style:--c={p.color}>
          <div class="ring">
            <svg viewBox="0 0 100 100" aria-hidden="true">
              <circle class="track" cx="50" cy="50" r={R} />
              <circle
                class="done"
                cx="50"
                cy="50"
                r={R}
                stroke-dasharray={C}
                stroke-dashoffset={C * (1 - p.progress)}
              />
            </svg>
            {@render face(p, 'photo')}
          </div>
          <div class="name">{p.name}</div>
        </div>
      {/each}
    </div>

    <div class="count">
      {#if spotlight[0].days === 0}
        <div class="kicker"><Cake size="2.4rem" /> Today!</div>
        <div class="big-line">Happy birthday{spotlight.length === 1 ? `, ${spotlight[0].name}` : ''}!</div>
        {#if spotlight.some((p) => p.turns)}
          <div class="detail">
            {spotlight
              .filter((p) => p.turns)
              .map((p) => (spotlight.length > 1 ? `${p.name} is ${p.turns}` : `${p.turns} today`))
              .join(' · ')}
          </div>
        {/if}
      {:else}
        <div class="kicker"><Gift size="2.4rem" /> Next birthday</div>
        <div class="number">
          <span class="n">{spotlight[0].days}</span>
          <span class="unit">{spotlight[0].days === 1 ? unit : `${unit}s`} to go</span>
        </div>
        <div class="detail">
          {#if spotlight.length === 1 && spotlight[0].turns}
            Turning <strong>{spotlight[0].turns}</strong> on {longDate(spotlight[0].next)}
          {:else if spotlight.length === 1}
            {spotlight[0].name}'s birthday is {longDate(spotlight[0].next)}
          {:else}
            {longDate(spotlight[0].next)}
          {/if}
        </div>
        {#if spotlight[0].days <= 14}
          <div class="sleeps" aria-hidden="true">
            {#each Array(spotlight[0].days) as _, i}<i class:last={i === spotlight[0].days - 1}></i>{/each}
          </div>
        {:else if weeks(spotlight[0].days)}
          <div class="sub">That's {weeks(spotlight[0].days)}</div>
        {/if}
      {/if}

      {#each spotlight.filter((p) => p.party) as p (p.id)}
        <div class="party">
          <PartyPopper size="2.4rem" />
          <div>
            <div class="plabel">{spotlight.length > 1 ? `${p.name}'s party` : 'Party'}</div>
            <div class="ptime">{when(p.party!)}</div>
            {#if p.party!.location}<div class="where"><MapPin size="1.4rem" />{place(p.party!.location)}</div>{/if}
          </div>
        </div>
      {/each}
    </div>
  </section>
  {/if}

  <div class="side">
    {#if rest.length}
      <section class="panel upcoming">
        <h2><Cake size="2rem" /> Coming up</h2>
        <ul class="list" use:fit={rest}>
          {#each rest as p (p.id)}
            <li class="item person" style:--c={p.color}>
              {@render face(p, 'avatar')}
              <div class="who">
                <div class="pname">{p.name}{#if p.turns}<span class="turns">&nbsp;· {ordinal(p.turns)}</span>{/if}</div>
                {#if p.party}<div class="has-party"><PartyPopper size="1.3rem" /> Party {shortDate(p.party.all_day ? ymd(p.party.start) : new Date(p.party.start))}</div>{/if}
              </div>
              <div class="date">{fmt(p.next, { day: 'numeric', month: 'short' })}</div>
              <div class="days"><span class="dn">{p.days}</span>&nbsp;{p.days === 1 ? 'day' : 'days'}</div>
            </li>
          {/each}
          <li class="more"></li>
        </ul>
      </section>
    {/if}

    {#if d.parties.length}
      <section class="panel parties" class:alone={!rest.length}>
        <h2><PartyPopper size="2rem" /> Other birthdays</h2>
        <ul class="list" use:fit={d.parties}>
          {#each d.parties as p}
            <li class="item invite">
              <span class="pdate">{when(p)}</span>
              <span class="ptitle">{p.title}</span>
              {#if p.people?.length}
                <span class="faces">
                  {#each p.people as id}
                    {@const m = byId.get(id) ?? d.members.find((x) => x.id === id)}
                    {#if m}
                      <span class="mini" style:--c={colorOf(id)} title={m.name}>
                        {#if m.photo}<img src={m.photo} alt="" />{:else}{initial(m.name)}{/if}
                      </span>
                    {/if}
                  {/each}
                </span>
              {/if}
            </li>
          {/each}
          <li class="more"></li>
        </ul>
      </section>
    {/if}

    {#if missing.length}
      <p class="missing">
        {missing.length === 1 ? `Add ${missing[0].name}'s birthday` : `Add birthdays for ${listNames(missing.map((m) => m.name))}`}
        on the admin page
      </p>
    {/if}
  </div>
</div>

<style>
  .birthdays {
    height: 100%;
    display: grid;
    grid-template-columns: minmax(0, 1.4fr) minmax(0, 1fr);
    gap: var(--gutter);
  }

  /* The spotlight: photo with a ring that fills up as the day gets closer. */
  .hero {
    position: relative;
    overflow: hidden;
    display: flex;
    align-items: center;
    justify-content: center;
    gap: 3.6rem;
    padding: 2.4rem 3rem;
    background:
      radial-gradient(circle at 28% 50%, color-mix(in srgb, var(--c) 22%, transparent), transparent 60%),
      var(--bg-elevated);
  }
  .stars {
    flex: none;
    display: flex;
    flex-direction: column;
    gap: 2rem;
  }
  .star {
    display: flex;
    flex-direction: column;
    align-items: center;
    gap: 1rem;
  }
  .ring {
    position: relative;
    width: 17rem;
    height: 17rem;
  }
  .stars.many .ring {
    width: 12rem;
    height: 12rem;
  }
  .ring svg {
    position: absolute;
    top: 0;
    right: 0;
    bottom: 0;
    left: 0;
    width: 100%;
    height: 100%;
    transform: rotate(-90deg);
  }
  .ring circle {
    fill: none;
    stroke-width: 3.5;
  }
  .track {
    stroke: var(--bg-raised);
  }
  .done {
    stroke: var(--c);
    stroke-linecap: round;
  }
  .photo {
    position: absolute;
    top: 9%;
    right: 9%;
    bottom: 9%;
    left: 9%;
    border-radius: 50%;
    overflow: hidden;
    display: grid;
    place-items: center;
    background: var(--bg-raised);
    color: var(--c);
    font-size: 6rem;
    font-weight: 700;
  }
  .photo img,
  .avatar img,
  .mini img {
    width: 100%;
    height: 100%;
    object-fit: cover;
  }
  .name {
    font-size: 3.4rem;
    font-weight: 600;
    letter-spacing: -0.01em;
    line-height: 1.1;
  }
  .stars.many .name {
    font-size: 2.4rem;
  }

  .count {
    flex: 1;
    min-width: 0;
    max-height: 100%;
    display: flex;
    flex-direction: column;
    align-items: flex-start;
    gap: 1rem;
  }
  .kicker {
    display: flex;
    align-items: center;
    gap: 0.7rem;
    font-size: 1.8rem;
    font-weight: 600;
    letter-spacing: 0.06em;
    text-transform: uppercase;
    color: var(--c);
  }
  .number {
    display: flex;
    flex-wrap: wrap;
    align-items: baseline;
    gap: 0 1.4rem;
    line-height: 1;
  }
  .n {
    font-size: 9rem;
    font-weight: 700;
    letter-spacing: -0.04em;
    font-variant-numeric: tabular-nums;
  }
  .unit {
    font-size: 2.8rem;
    font-weight: 500;
    color: var(--ink-2);
  }
  .big-line {
    font-size: 5rem;
    font-weight: 700;
    letter-spacing: -0.02em;
    line-height: 1.1;
  }
  .detail {
    font-size: 2.2rem;
    line-height: 1.3;
    color: var(--ink-2);
  }
  .detail strong {
    color: var(--ink);
  }
  .sub {
    font-size: 1.8rem;
    color: var(--ink-3);
  }
  /* One dot per sleep left; the last one is the birthday. */
  .sleeps {
    display: flex;
    flex-wrap: wrap;
    gap: 0.8rem;
    margin-top: 0.4rem;
  }
  .sleeps i {
    width: 1.4rem;
    height: 1.4rem;
    border-radius: 50%;
    background: var(--c);
    opacity: 0.45;
  }
  .sleeps i.last {
    opacity: 1;
    box-shadow: 0 0 0 0.3rem var(--bg-raised);
  }
  .party {
    margin-top: 0.6rem;
    max-width: 100%;
    display: flex;
    align-items: center;
    gap: 1.2rem;
    padding: 1rem 1.8rem;
    border-radius: 1rem;
    background: var(--bg-raised);
  }
  .plabel {
    font-size: 1.2rem;
    font-weight: 600;
    letter-spacing: 0.08em;
    text-transform: uppercase;
    color: var(--warm);
  }
  .ptime {
    font-size: 1.9rem;
    font-weight: 500;
  }
  .party > :global(svg) {
    color: var(--warm);
    flex: none;
  }
  .where {
    display: flex;
    align-items: center;
    gap: 0.4rem;
    font-size: 1.5rem;
    color: var(--ink-3);
  }

  .confetti {
    position: absolute;
    top: 0;
    right: 0;
    bottom: 0;
    left: 0;
    pointer-events: none;
  }
  .stars,
  .count {
    position: relative; /* above the confetti */
  }
  .confetti i {
    position: absolute;
    top: -2rem;
    width: 0.9rem;
    height: 1.6rem;
    border-radius: 0.2rem;
    opacity: 0.85;
    animation: fall linear infinite;
  }
  @keyframes fall {
    from {
      transform: translateY(0) rotate(var(--tilt));
    }
    to {
      transform: translateY(60rem) rotate(calc(var(--tilt) + 540deg));
    }
  }

  /* The rest of the family, soonest first. */
  .side {
    min-height: 0;
    display: flex;
    flex-direction: column;
    gap: var(--gutter);
  }
  .side section {
    position: relative;
    min-height: 0;
    display: flex;
    flex-direction: column;
    gap: 1rem;
    padding: 1.5rem 2rem;
    overflow: hidden;
  }
  .upcoming {
    flex: 1 1 auto;
  }
  .parties {
    flex: 0 1 auto;
    max-height: 30%;
  }
  .parties.alone {
    max-height: none;
  }
  h2 {
    margin: 0;
    display: flex;
    align-items: center;
    gap: 0.8rem;
    font-size: 2rem;
    font-weight: 600;
  }
  .upcoming h2 :global(svg) {
    color: var(--accent);
  }
  .parties h2 :global(svg) {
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
    gap: 0.8rem;
  }
  .parties .list {
    flex: 0 1 auto;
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
  .person {
    flex-shrink: 0;
    display: flex;
    align-items: center;
    gap: 1.2rem;
  }
  .avatar {
    flex: none;
    width: 3rem;
    height: 3rem;
    border-radius: 50%;
    overflow: hidden;
    display: grid;
    place-items: center;
    background: var(--bg-raised);
    color: var(--c);
    font-size: 1.6rem;
    font-weight: 700;
    box-shadow: 0 0 0 0.2rem var(--c);
  }
  .who {
    min-width: 0;
    flex: 1;
  }
  .pname {
    font-size: 1.9rem;
    font-weight: 600;
    line-height: 1.2;
    white-space: nowrap;
    overflow: hidden;
    text-overflow: ellipsis;
  }
  .turns {
    font-size: 1.5rem;
    font-weight: 400;
    color: var(--ink-2);
  }
  .date {
    flex: none;
    font-size: 1.5rem;
    color: var(--ink-2);
    white-space: nowrap;
  }
  .has-party {
    display: flex;
    align-items: center;
    gap: 0.4rem;
    font-size: 1.4rem;
    color: var(--ink-3);
    white-space: nowrap;
    overflow: hidden;
  }
  .has-party :global(svg) {
    flex: none;
    color: var(--warm);
  }
  .days {
    flex: none;
    min-width: 7.4rem;
    font-size: 1.4rem;
    color: var(--ink-3);
    text-align: right;
    white-space: nowrap;
  }
  .dn {
    font-size: 2.2rem;
    font-weight: 600;
    color: var(--ink);
    font-variant-numeric: tabular-nums;
  }

  .invite {
    flex-shrink: 0;
    display: flex;
    align-items: center;
    gap: 1.2rem;
    font-size: 1.6rem;
  }
  .pdate {
    flex: none;
    font-size: 1.4rem;
    color: var(--ink-2);
    font-variant-numeric: tabular-nums;
  }
  .ptitle {
    min-width: 0;
    flex: 1;
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
  }
  .faces {
    flex: none;
    display: inline-flex;
  }
  .mini {
    width: 2.6rem;
    height: 2.6rem;
    border-radius: 50%;
    overflow: hidden;
    display: inline-grid;
    place-items: center;
    background: var(--bg-raised);
    color: var(--c);
    font-size: 1.2rem;
    font-weight: 700;
    box-shadow: 0 0 0 0.18rem var(--c);
  }
  .mini + .mini {
    margin-left: -0.5rem;
  }
  .missing {
    margin: -0.8rem 0 0;
    font-size: 1.4rem;
    color: var(--ink-3);
  }
</style>
