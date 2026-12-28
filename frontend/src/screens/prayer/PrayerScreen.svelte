<script lang="ts">
  import { formatHijri, ramadan } from '../../lib/hijri';
  import { Moon, Sunrise } from '@lucide/svelte';
  import type { ScreenProps } from '..';
  import { untrack } from 'svelte';
  import { clock } from '../../lib/clock.svelte';
  import {
    ARABIC,
    at,
    countdown,
    currentId,
    eventLabel,
    nextEvent,
    pickVerse,
    prayersFor,
    today,
    tomorrow,
    type PrayerData,
  } from './schedule';

  let { data, options }: ScreenProps<PrayerData> = $props();
  const d = $derived(data!);
  // A new verse each time the screen comes round (options.verse: daily for one a day).
  const verse = untrack(() => pickVerse(data?.verses ?? [], options.verse ?? 'visit', new Date()));
  // Text sizes for the verse, largest first. It starts at a guess from its
  // length, then steps down until it fits the space the cards leave.
  const SIZES = ['', 'l', 'xl', 'xxl', 'xxl nocap'];
  let size = $state(verse ? (verse.english.length > 200 ? 1 : 0) : 0);
  let verseEl = $state<HTMLElement>();
  $effect(() => {
    const el = verseEl;
    if (!el) return;
    let stop = false;
    const fit = () => {
      if (stop) return;
      if (el.scrollHeight > el.clientHeight + 1 && size < SIZES.length - 1) {
        size++;
        requestAnimationFrame(fit);
      }
    };
    document.fonts.ready.then(fit);
    return () => (stop = true);
  });

  const day = $derived(today(d, clock.now));
  const tmrw = $derived(tomorrow(d, clock.now));
  const prayers = $derived(day ? prayersFor(day, d.jumuah) : []);
  const current = $derived(day ? currentId(day, clock.now) : null);
  const next = $derived(nextEvent(d, clock.now));
  const isFriday = $derived(clock.now.getDay() === 5);
  // After Isha jamaat the next thing is tomorrow, so show tomorrow's Fajr.
  const afterIsha = $derived(next != null && day != null && next.at > at(day.date, '23:59'));

  const hijri = $derived(formatHijri(clock.now, false));
  // Days until Ramadan (Umm al-Qura; the UK's start depends on the moon, so it says "about").
  const rmd = $derived(ramadan(clock.now));
  const rmdText = $derived(
    !rmd
      ? null
      : 'day' in rmd
        ? `Ramadan · day ${rmd.day}`
        : rmd.days === 1
          ? 'Ramadan begins tomorrow'
          : `${rmd.days} days until Ramadan`,
  );
  const rmdWhen = $derived(
    rmd && 'starts' in rmd && rmd.days > 1 ? `about ${rmd.starts.toLocaleDateString('en-GB', { weekday: 'short', day: 'numeric', month: 'short' })}` : null,
  );

  function isPast(date: string, p: { start: string; jamaat: string | null }) {
    return at(date, p.jamaat ?? p.start) <= clock.now;
  }
</script>

<div class="prayer">
  <header>
    <div class="title">
      {#if hijri}<span class="hijri">{hijri}</span>{/if}
      {#if rmdText}<span class="ramadan" class:now={rmd && 'day' in rmd}><Moon size="1.7rem" />{rmdText}{#if rmdWhen}<span class="when">· {rmdWhen}</span>{/if}</span>{/if}
      <span class="label">Prayer times · {d.source}</span>
    </div>
    {#if next}
      <div class="upcoming">
        {eventLabel(next)}{next.at.getDate() !== clock.now.getDate() ? ' (tomorrow)' : ''}
        <span class="next-in">in {countdown(next.at, clock.now)}</span>
      </div>
    {/if}
  </header>

  {#if day}
    <ol class="cards">
      {#each prayers as p (p.id)}
        {@const isNext = next?.prayer.id === p.id && !afterIsha}
        <li
          class="panel"
          class:sunrise={p.id === 'sunrise'}
          class:current={current === p.id}
          class:next={isNext}
          class:past={!isNext && current !== p.id && isPast(day.date, p)}
        >
          <div class="ar">{ARABIC[p.id]}</div>
          <div class="name">
            {#if p.id === 'sunrise'}<Sunrise size="2.2rem" />{/if}
            {p.name}
          </div>

          <div class="times">
            <div class="row">
              <span class="k">
                {p.id === 'sunrise' ? 'Fajr ends' : 'Begins'}{#if p.alt}<span class="alt-k">&nbsp;· {p.alt.label} {p.alt.time}</span>{/if}
              </span>
              <span class="v">{p.start}</span>
            </div>
            {#if p.jamaat}
              <div class="row jamaat">
                <span class="k">Jamaat</span>
                <span class="v">{p.jamaat}</span>
              </div>
            {/if}
          </div>

          {#if p.id === 'dhuhr' && isFriday && d.jumuah.length > 1}
            <div class="alt">Also {d.jumuah.slice(1).join(' · ')}</div>
          {/if}
          {#if current === p.id}<div class="tag">Now</div>{/if}
        </li>
      {/each}
    </ol>

    {#if verse}
      <figure class="verse panel {SIZES[size]}" bind:this={verseEl}>
        <div class="en">
          <blockquote>{verse.english}</blockquote>
          <cite>{verse.surah} {verse.ref}</cite>
        </div>
        <blockquote class="ar" lang="ar" dir="rtl">{verse.arabic}</blockquote>
      </figure>
    {/if}

    <footer>
      {#if tmrw}
        {@const f = tmrw.prayers[0]}
        <span class:emph={afterIsha}>Tomorrow · Fajr {f.start} · Jamaat {f.jamaat}</span>
      {/if}
      {#if d.jumuah.length && !isFriday}
        <span>Jumu'ah jamaat {d.jumuah.join(' · ')}</span>
      {/if}
    </footer>
  {:else}
    <p class="label">No timetable for today yet</p>
  {/if}
</div>

<style>
  .prayer {
    height: 100%;
    display: grid;
    /* The cards keep their size; the verse gets the space that's left. */
    grid-template-rows: auto auto minmax(0, 1fr) auto;
    grid-template-columns: minmax(0, 1fr); /* never wider than the screen, however long the header */
    gap: 1.2rem;
  }
  header {
    display: flex;
    justify-content: space-between;
    align-items: baseline;
    gap: 2rem;
    white-space: nowrap;
  }
  .title {
    display: flex;
    align-items: baseline;
    gap: 1.6rem;
    min-width: 0;
  }
  .hijri,
  .ramadan,
  .upcoming {
    flex: none;
  }
  .title .label {
    min-width: 0; /* the one that gives way when the header's full */
    overflow: hidden;
    text-overflow: ellipsis;
  }
  .hijri {
    font-size: 2.4rem;
    font-weight: 500;
  }
  .ramadan {
    display: inline-flex;
    align-items: center;
    gap: 0.6rem;
    align-self: center;
    padding: 0.35rem 1.1rem;
    border-radius: 999px;
    border: 1px solid var(--line, rgba(255, 255, 255, 0.12));
    font-size: 1.6rem;
    font-weight: 500;
    color: var(--ink);
  }
  .ramadan.now {
    color: var(--good);
  }
  .ramadan .when {
    color: var(--ink-3);
    font-weight: 400;
  }
  .upcoming {
    font-size: 1.6rem;
    color: var(--ink-2);
  }
  .next-in {
    margin-left: 0.4rem;
    font-size: 2.6rem;
    font-weight: 600;
    color: var(--good);
  }

  .cards {
    list-style: none;
    margin: 0;
    padding: 0;
    display: grid;
    grid-template-columns: 1fr 0.75fr 1fr 1fr 1fr 1fr;
    gap: 1.2rem;
    min-height: 0;
  }
  .cards li {
    position: relative;
    display: flex;
    flex-direction: column;
    align-items: center;
    padding: 1.4rem 1rem 1.2rem;
    text-align: center;
    transition: opacity 0.6s;
  }
  .ar {
    font-family: 'Amiri', serif;
    font-size: 2.2rem;
    line-height: 1.25;
    color: var(--ink-2);
  }
  .name {
    display: flex;
    align-items: center;
    gap: 0.6rem;
    font-size: 2.3rem;
    font-weight: 600;
    margin-bottom: auto;
  }
  .sunrise .name {
    font-size: 2rem;
    color: var(--warm);
  }
  .times {
    display: flex;
    flex-direction: column;
    gap: 0.6rem;
    width: 100%;
    margin-top: 0.8rem;
  }
  .row {
    display: flex;
    flex-direction: column;
  }
  .k {
    font-size: 1.1rem;
    font-weight: 500;
    letter-spacing: 0.08em;
    text-transform: uppercase;
    color: var(--ink-3);
  }
  .v {
    font-size: 3rem;
    font-weight: 400;
    line-height: 1.15;
  }
  .k {
    white-space: nowrap;
  }
  .alt-k {
    text-transform: none;
    letter-spacing: 0.02em;
  }
  .jamaat .v {
    font-weight: 600;
    color: var(--accent);
  }
  .sunrise .v {
    font-size: 2.8rem;
    color: var(--ink-2);
  }
  .alt {
    margin-top: 0.6rem;
    font-size: 1.3rem;
    color: var(--ink-3);
  }

  .past {
    opacity: 0.4;
  }
  .current {
    background: var(--bg-raised);
    border-color: color-mix(in srgb, var(--good) 50%, transparent);
  }
  .cards li.next {
    border-color: color-mix(in srgb, var(--accent) 70%, transparent);
    box-shadow: 0 0 0 1px color-mix(in srgb, var(--accent) 50%, transparent);
  }
  .tag {
    position: absolute;
    top: 0.9rem;
    right: 0.9rem;
    font-size: 1rem;
    font-weight: 600;
    letter-spacing: 0.08em;
    text-transform: uppercase;
    color: var(--bg);
    background: var(--good);
    border-radius: 99rem;
    padding: 0.2rem 0.7rem;
  }

  .verse {
    margin: 0;
    min-height: 0;
    overflow: hidden;
    padding: 1.2rem 2.4rem 1rem;
    align-content: safe center; /* overflow shows at the bottom, where the fitting can see it */
    display: grid;
    grid-template-columns: 1fr 1.15fr;
    column-gap: 3.2rem;
    align-items: center;
  }
  .verse blockquote {
    margin: 0;
  }
  .verse .en {
    font-size: 1.6rem;
    line-height: 1.4;
    color: var(--ink-2);
  }
  .verse .ar {
    font-family: 'Amiri', serif;
    font-size: 2.6rem;
    line-height: 1.7;
    text-align: right;
  }
  .verse.l .en {
    font-size: 1.4rem;
  }
  .verse.l .ar {
    font-size: 2.2rem;
  }
  .verse.xl .en {
    font-size: 1.2rem;
  }
  .verse.xl .ar {
    font-size: 1.85rem;
  }
  .verse.xxl .en {
    font-size: 1.05rem;
  }
  .verse.xxl .ar {
    font-size: 1.6rem;
  }
  .verse.nocap cite {
    display: none;
  }
  .verse cite {
    display: block;
    font-style: normal;
    margin-top: 0.6rem;
    font-size: 1.1rem;
    letter-spacing: 0.06em;
    color: var(--ink-3);
  }

  footer {
    display: flex;
    justify-content: space-between;
    gap: 2rem;
    font-size: 1.5rem;
    color: var(--ink-3);
    white-space: nowrap; /* one line, never wrapping up behind the cards */
    overflow: hidden;
  }
  footer span {
    overflow: hidden;
    text-overflow: ellipsis;
  }
  .emph {
    color: var(--ink);
    font-weight: 500;
  }
</style>
