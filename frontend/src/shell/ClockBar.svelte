<script lang="ts">
  import { clock, display, formatTime } from '../lib/clock.svelte';
  import { connection, providers } from '../lib/store.svelte';
  import { House } from '@lucide/svelte';
  import { formatHijri } from '../lib/hijri';
  import WeatherIcon from '../screens/weather/WeatherIcon.svelte';
  import NextPrayer from './NextPrayer.svelte';
  import { describe } from '../screens/weather/codes';
  import type { WeatherData } from '../screens/weather/types';
  import type { HiveData } from '../screens/home/types';

  let { location }: { location?: { name?: string } } = $props();

  const hm = $derived(formatTime(clock.now));
  const secs = $derived(String(clock.now.getSeconds()).padStart(2, '0'));
  const date = $derived(
    new Intl.DateTimeFormat(display.locale, { weekday: 'long', day: 'numeric', month: 'long' }).format(clock.now),
  );
  const hijri = $derived(formatHijri(clock.now));

  const weather = $derived(providers.weather?.data as WeatherData | null | undefined);
  const indoor = $derived((providers.hive?.data as HiveData | null | undefined)?.zones.find((z) => z.current !== null));
</script>

<header>
  <div class="time">
    <span class="hm">{hm}</span><span class="s">{secs}</span>
  </div>
  <div class="date">
    <div class="day">{date}</div>
    {#if hijri}<div class="hijri">{hijri}</div>{/if}
  </div>

  <div class="widgets">
    <NextPrayer />
    {#if weather}
      <div class="widget">
        <WeatherIcon code={weather.current.code} isDay={weather.current.is_day} size="3.4rem" />
        <div>
          <div class="w-temp">{weather.current.temp}°</div>
          {#if indoor}
            <div class="w-sub indoor"><House size="1.2rem" /> {Math.round(indoor.current!)}° indoors</div>
          {:else}
            <div class="w-sub">{location?.name ?? describe(weather.current.code)}</div>
          {/if}
        </div>
      </div>
    {/if}
    {#if !connection.online}
      <div class="offline" title="Lost connection to the dashboard server">offline</div>
    {/if}
  </div>
</header>

<style>
  header {
    display: flex;
    align-items: center;
    gap: 2.4rem;
    padding-bottom: 1.4rem;
    border-bottom: 1px solid var(--line);
  }
  .time {
    display: flex;
    align-items: baseline;
    line-height: 1;
  }
  .hm {
    font-size: 6.4rem;
    font-weight: 600;
    letter-spacing: -0.03em;
  }
  .s {
    font-size: 2.2rem;
    font-weight: 400;
    color: var(--ink-3);
    margin-left: 0.6rem;
    width: 2.8rem;
  }
  .day {
    white-space: nowrap;
    font-size: 2.4rem;
    font-weight: 500;
  }
  .hijri {
    font-size: 1.5rem;
    color: var(--ink-2);
    margin-top: 0.3rem;
  }
  .widgets {
    margin-left: auto;
    display: flex;
    align-items: center;
    gap: 2.4rem;
  }
  .widget {
    display: flex;
    align-items: center;
    gap: 1rem;
  }
  .w-temp {
    font-size: 3rem;
    font-weight: 600;
    line-height: 1;
  }
  .w-sub {
    font-size: 1.2rem;
    color: var(--ink-3);
    white-space: nowrap;
  }
  .w-sub.indoor {
    display: flex;
    align-items: center;
    gap: 0.4rem;
    margin-top: 0.3rem;
    font-size: 1.5rem;
    color: var(--ink-2);
  }
  .offline {
    font-size: 1.1rem;
    text-transform: uppercase;
    letter-spacing: 0.08em;
    color: var(--hot);
    border: 1px solid currentColor;
    border-radius: 99rem;
    padding: 0.3rem 0.9rem;
  }
</style>
