<script lang="ts">
  import { Droplets, Sunrise, Sunset, Umbrella, Wind } from '@lucide/svelte';
  import type { ScreenProps } from '..';
  import { display } from '../../lib/clock.svelte';
  import WeatherIcon from './WeatherIcon.svelte';
  import { describe } from './codes';
  import type { WeatherData } from './types';

  let { data }: ScreenProps<WeatherData> = $props();
  const w = $derived(data!);

  const RAIN_LIKELY = 50; // % chance at which we call it out

  // Open-Meteo times are already local ("2026-10-10T21:00"), so slice rather than parse.
  const hhmm = (iso: string) => iso.slice(11, 16);
  const hour = (iso: string) => iso.slice(11, 13);

  function dayName(isoDate: string, i: number) {
    if (i === 0) return 'Today';
    const [y, m, d] = isoDate.split('-').map(Number);
    return new Intl.DateTimeFormat(display.locale, { weekday: 'short' }).format(new Date(y, m - 1, d));
  }

  // One-line, glanceable answer to "do I need an umbrella?"
  const headline = $derived.by(() => {
    const wet = w.hourly.find((h) => h.pop >= RAIN_LIKELY);
    if (!wet) return { wet: false, text: `Dry for the next ${w.hourly.length} hours` };
    if (wet === w.hourly[0]) return { wet: true, text: 'Rain likely now' };
    return { wet: true, text: `Rain likely from ${hhmm(wet.time)}` };
  });

  // Shared scale so the week's range bars are comparable.
  const scale = $derived.by(() => {
    const lo = Math.min(...w.daily.map((d) => d.low));
    const hi = Math.max(...w.daily.map((d) => d.high));
    return { lo, span: Math.max(hi - lo, 1) };
  });
  const pct = (t: number) => ((t - scale.lo) / scale.span) * 100;
</script>

<div class="weather">
  <section class="now panel">
    <div class="label">Now</div>
    <div class="hero">
      <WeatherIcon code={w.current.code} isDay={w.current.is_day} size="9rem" />
      <div class="temp">{w.current.temp}<span class="deg">°</span></div>
    </div>
    <div class="cond">{describe(w.current.code)}</div>
    <div class="feels">
      Feels like {w.current.feels_like}° · H {w.daily[0].high}° L {w.daily[0].low}°
    </div>
    <div class="headline" class:wet={headline.wet}>
      <Umbrella size="1.6rem" />
      {headline.text}
    </div>
    <dl class="facts">
      <div><dt><Wind size="1.4rem" /></dt><dd>{w.current.wind} <small>{w.units.wind}</small></dd></div>
      <div><dt><Droplets size="1.4rem" /></dt><dd>{w.current.humidity}<small>%</small></dd></div>
      <div><dt><Sunrise size="1.4rem" /></dt><dd>{hhmm(w.today.sunrise)}</dd></div>
      <div><dt><Sunset size="1.4rem" /></dt><dd>{hhmm(w.today.sunset)}</dd></div>
    </dl>
  </section>

  <section class="hours panel">
    <div class="label">Next {w.hourly.length} hours</div>
    <ol>
      {#each w.hourly as h}
        <li>
          <span class="h">{hour(h.time)}</span>
          <WeatherIcon code={h.code} isDay={h.is_day} size="2.8rem" />
          <span class="t">{h.temp}°</span>
          <span class="pop" class:likely={h.pop >= RAIN_LIKELY} class:none={h.pop < 20}>{h.pop}%</span>
        </li>
      {/each}
    </ol>
  </section>

  <section class="week panel">
    <div class="label">This week</div>
    <ol>
      {#each w.daily as d, i}
        <li class:today={i === 0}>
          <span class="dn">{dayName(d.date, i)}</span>
          <WeatherIcon code={d.code} size="3.6rem" />
          <span class="hi">{d.high}°</span>
          <span class="track">
            <span class="bar" style:bottom="{pct(d.low)}%" style:top="{100 - pct(d.high)}%"></span>
          </span>
          <span class="lo">{d.low}°</span>
          <span class="pop" class:likely={d.pop >= RAIN_LIKELY} class:none={d.pop < 20}>
            <Droplets size="1.2rem" />{d.pop}%
          </span>
        </li>
      {/each}
    </ol>
  </section>
</div>

<style>
  .weather {
    height: 100%;
    display: grid;
    grid-template-columns: 34rem 1fr;
    grid-template-rows: auto minmax(0, 1fr);
    gap: 1.6rem;
  }
  .panel {
    padding: 1.6rem 2rem;
    min-height: 0;
  }

  /* Current conditions */
  .now {
    grid-row: span 2;
    display: flex;
    flex-direction: column;
  }
  .hero {
    display: flex;
    align-items: center;
    gap: 1.6rem;
    margin-top: 1.6rem;
  }
  .temp {
    font-size: 10rem;
    font-weight: 300;
    line-height: 0.9;
    letter-spacing: -0.04em;
  }
  .deg {
    color: var(--ink-3);
  }
  .cond {
    font-size: 2.6rem;
    font-weight: 500;
    margin-top: 1.4rem;
  }
  .feels {
    font-size: 1.5rem;
    color: var(--ink-2);
    margin-top: 0.4rem;
  }
  .headline {
    display: flex;
    align-items: center;
    gap: 0.8rem;
    margin-top: 2rem;
    padding: 0.9rem 1.2rem;
    border-radius: 0.8rem;
    background: var(--bg-raised);
    font-size: 1.5rem;
    color: var(--good);
  }
  .headline.wet {
    color: var(--rain);
  }
  .facts {
    margin: auto 0 0;
    display: grid;
    grid-template-columns: 1fr 1fr;
    gap: 1.2rem 1.6rem;
  }
  .facts div {
    display: flex;
    align-items: center;
    gap: 0.8rem;
  }
  .facts dt {
    color: var(--ink-3);
    display: flex;
  }
  .facts dd {
    margin: 0;
    font-size: 1.8rem;
    font-weight: 500;
  }
  .facts small {
    font-size: 1.1rem;
    color: var(--ink-3);
  }

  ol {
    list-style: none;
    margin: 0;
    padding: 0;
  }

  /* Hourly strip */
  .hours {
    padding-block: 1.2rem;
  }
  .hours ol {
    display: grid;
    grid-template-columns: repeat(12, 1fr);
    margin-top: 0.6rem;
  }
  .hours li {
    display: flex;
    flex-direction: column;
    align-items: center;
    gap: 0.3rem;
  }
  .hours .h {
    font-size: 1.2rem;
    color: var(--ink-3);
  }
  .hours .t {
    font-size: 1.9rem;
    font-weight: 500;
  }

  .pop {
    display: inline-flex;
    align-items: center;
    gap: 0.2rem;
    font-size: 1.2rem;
    color: var(--cool);
  }
  .pop.likely {
    color: var(--rain);
    font-weight: 600;
  }
  .pop.none {
    color: var(--ink-3);
    opacity: 0.6;
  }

  /* Week: one column per day, with temperature range bars on a shared scale */
  .week {
    display: flex;
    flex-direction: column;
  }
  .week ol {
    flex: 1;
    display: grid;
    grid-template-columns: repeat(7, 1fr);
    gap: 0.8rem;
    margin-top: 0.8rem;
    min-height: 0;
  }
  .week li {
    display: grid;
    grid-template-rows: auto auto auto minmax(0, 1fr) auto auto;
    justify-items: center;
    gap: 0.5rem;
    padding: 0.8rem 0;
    border-radius: 0.8rem;
    min-height: 0;
  }
  .week li.today {
    background: var(--bg-raised);
  }
  .dn {
    font-size: 1.6rem;
    font-weight: 600;
  }
  .today .dn {
    color: var(--accent);
  }
  .hi {
    font-size: 2.2rem;
    font-weight: 600;
  }
  .lo {
    font-size: 1.8rem;
    color: var(--ink-2);
  }
  .track {
    position: relative;
    width: 0.6rem;
    min-height: 2rem;
    border-radius: 99rem;
    background: var(--line);
  }
  .bar {
    position: absolute;
    left: 0;
    right: 0;
    border-radius: 99rem;
    background: linear-gradient(to top, var(--cool), var(--warm));
  }
</style>
