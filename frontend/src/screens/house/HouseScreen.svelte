<!--
  The House tab: the house at a glance from across the kitchen.
  - A band along the top: who's home, and the alarm; the things needing attention take it over.
  - The plan: each room tinted by its temperature (cool blue to warm amber), its temperature large,
    and icons for what's on in it (lamps, TV, music, the washing machine...). A room with a problem
    (a sensor gone quiet, a flat battery) gets a red mark.
  - Outside, on the right: the weather, rain now (the sensor on the office window sill), the chance
    of rain in the next hours, the light through the day, sunrise and sunset, and the washing.
-->
<script lang="ts">
  import { BatteryWarning, BellRing, Cast, Cctv, CloudRain, CloudSun, Droplets, Flame, Footprints, Gamepad2, House, Leaf, Lightbulb, Moon, Music, Shield, ShieldCheck, Shirt, Sun, Sunrise, Sunset, Thermometer, TriangleAlert, Tv, UtensilsCrossed, WashingMachine, WifiOff } from '@lucide/svelte';
  import type { Component } from 'svelte';
  import type { ScreenProps } from '..';
  import { clock, relativeAge } from '../../lib/clock.svelte';
  import AlertBanners from '../../shell/AlertBanners.svelte';
  import { providers } from '../../lib/store.svelte';
  import { describe } from '../weather/codes';
  import { centroid, devices, project, rooms, type Pt } from './layout';


  type Data = Record<'lights' | 'tv' | 'zigbee' | 'hive' | 'ring' | 'blink' | 'security' | 'presence' | 'ble' | 'weather' | 'heating' | 'spotify' | 'playstation' | 'rain', any>;
  let { data }: ScreenProps<Data> = $props();

  const GAP = 1.0; // between the two floors in the drawing

  // --- the drawing (fixed: the house doesn't move) -------------------------------------

  const shift: Pt[] = [[0, 0], [0, 0]]; // each floor's offset in the drawing
  const bounds = (pts: Pt[]) => {
    const xs = pts.map((p) => p[0]);
    const ys = pts.map((p) => p[1]);
    return { x0: Math.min(...xs), y0: Math.min(...ys), x1: Math.max(...xs), y1: Math.max(...ys) };
  };
  const floorPts = (f: number) => rooms.filter((r) => r.floor === f).flatMap((r) => r.poly.map(([x, y]) => project(x, y)));
  const b0 = bounds(floorPts(0));
  const b1 = bounds(floorPts(1));
  shift[1] = [b0.x1 - b1.x0 + GAP, 0]; // the first floor to the right
  const P = (f: number, x: number, y: number): Pt => {
    const [a, b] = project(x, y);
    return [a + shift[f][0], b + shift[f][1]];
  };
  const all = bounds([...floorPts(0), ...floorPts(1).map(([x, y]): Pt => [x + shift[1][0], y + shift[1][1]])]);
  const PAD = 0.3;
  const TOP = 0.9; // the floors' names
  const VB = { x: all.x0 - PAD, y: all.y0 - TOP, w: all.x1 - all.x0 + 2 * PAD, h: all.y1 - all.y0 + TOP + PAD };
  const pts = (ps: Pt[]) => ps.map((p) => `${p[0].toFixed(3)},${p[1].toFixed(3)}`).join(' ');

  const floors = rooms.map((r) => ({ ...r, d: pts(r.poly.map(([x, y]) => P(r.floor, x, y))) }));
  // Each room's width in the drawing: its words are sized to fit (the bathroom and the girls' room are small)
  const roomW: Record<string, number> = {};
  for (const r of rooms) {
    const xs = r.poly.map(([x, y]) => P(r.floor, x, y)[0]);
    roomW[r.id] = Math.max(...xs) - Math.min(...xs);
  }

  // Walls: each room's edges, once each.
  const walls: string[] = [];
  const seen = new Set<string>();
  for (const r of rooms) {
    if (r.kind === 'garden') continue;
    r.poly.forEach((a, i) => {
      const b = r.poly[(i + 1) % r.poly.length];
      const id = `${r.floor}:` + [a, b].map((p) => p.map((n) => n.toFixed(2)).join(',')).sort().join('|');
      if (seen.has(id)) return;
      seen.add(id);
      walls.push(pts([P(r.floor, a[0], a[1]), P(r.floor, b[0], b[1])]));
    });
  }

  const labelAt = (r: (typeof rooms)[number]): Pt => {
    const [x, y] = r.anchor ?? centroid(r.poly);
    return P(r.floor, x, y);
  };
  const floorTitles = [0, 1].map((f) => {
    const b = f === 0 ? b0 : b1;
    return { text: f === 0 ? 'Ground floor' : 'First floor', at: [b.x0 + shift[f][0], all.y0 - 0.15] as Pt };
  });


  // --- what's going on in each room ----------------------------------------------------

  /** An icon for something on in a room. */
  type Thing = { icon: Component<any>; tone: 'on' | 'cool' | 'alert'; art?: string };
  type RoomState = {
    temp: number | null;
    hum: number | null;
    things: Thing[]; // what's on: lamps, TV, music...
    who: string[]; // who's in it (Bluetooth): their names
    detail: string[]; // a line or two worth saying ("Heating to 21°", "Washing machine running")
    issues: string[]; // what's wrong: a red mark on the room, and listed in the band
    glow: boolean;
    moving: boolean;
    tv: boolean;
  };

  const DAMP = 65; // % humidity, unless the room says (the bathroom's 75)
  const LOW_BATTERY = 20; // %
  const nowS = () => clock.now.getTime() / 1000;
  const age = (t: number) => relativeAge(t, clock.now);
  const hhmm = (t: number) => new Date(t * 1000).toTimeString().slice(0, 5);
  const short = (lamp: string, room: string) => lamp.replace(new RegExp(`^${room}\\s*`, 'i'), '') || lamp;
  const deg = (t: number) => `${Math.round(t * 10) / 10}°`;

  // Rooms by name, as config.yaml's spotify: rooms gives them (the House screen's or the Alexa names).
  const squash = (n: string) => n.toLowerCase().replace(/[^a-z]/g, '');
  const roomByName: Record<string, string> = {};
  for (const r of rooms) roomByName[squash(r.label)] = r.id;
  for (const [n, id] of Object.entries(devices.lights)) roomByName[squash(n)] = id;
  // The light outside: "850 lx", "12k lx"
  const lux = (v: number) => (v >= 10000 ? `${Math.round(v / 1000)}k` : Math.round(v).toLocaleString()) + ' lx';
  const clip = (t: string, n: number) => (t.length > n ? t.slice(0, n - 1).trimEnd() + '…' : t);
  // "Bohemian Rhapsody - Remastered 2011" -> "Bohemian Rhapsody"; the artist too if it fits.
  const tidy = (t: string) => t.replace(/\s*[([].*?[)\]]/g, '').replace(/\s+-\s+.*(remaster|version|edit|mix|live|mono|stereo|from ).*$/i, '').trim() || t;
  const song = (p: any, n: number) => {
    const title = tidy(p.title || 'Spotify');
    const both = p.by ? `${title} – ${p.by}` : title;
    return both.length <= n ? both : clip(title, n);
  };

  // What's playing on Spotify (only while it's playing): in its room, or in the band.
  const music = $derived.by(() => {
    const placed: { id: string; text: string; art?: string }[] = [];
    const elsewhere: { text: string; art?: string }[] = [];
    for (const a of data?.spotify?.accounts ?? []) {
      const p = a.now;
      if (!p?.playing) continue;
      const id = p.room ? roomByName[squash(p.room)] : undefined;
      if (id) placed.push({ id, text: song(p, 22), art: p.art ?? undefined });
      else elsewhere.push({ text: `${song(p, 24)} · ${clip(p.device, 16)}`, art: p.art ?? undefined });
    }
    return { placed, elsewhere };
  });

  // Which room each person at home is in, from Bluetooth (backend/providers/ble.py), when known.
  const people = $derived.by<any[]>(() => {
    const rooms: Record<string, string> = {};
    for (const b of data?.ble?.people ?? []) if (b.room) rooms[b.id] = b.room;
    return (data?.presence?.people ?? []).map((p: any) => ({ ...p, room: p.home ? (rooms[p.id] ?? null) : null }));
  });

  const roomState = $derived.by(() => {
    const s: Record<string, RoomState> = {};
    const room = (id: string) => (s[id] ??= { temp: null, hum: null, things: [], detail: [], issues: [], glow: false, moving: false, tv: false, who: [] });

    for (const z of data?.zigbee?.rooms ?? []) {
      const id = devices.sensors[z.name];
      if (!id) continue;
      const st = room(id);
      if (z.stale) st.issues.push(`sensor quiet since ${z.at ? age(z.at) : 'ever'}`);
      else {
        st.temp = z.temperature ?? null;
        st.hum = z.humidity ?? null;
        // Damp: condensation and mould start above about 65% for long.
        if (st.hum !== null && st.hum >= (z.damp ?? DAMP)) st.things.push({ icon: Droplets, tone: 'alert' }), st.detail.push('Damp: open the window');
      }
      if (z.battery !== null && z.battery !== undefined && z.battery < LOW_BATTERY) st.issues.push(`sensor battery ${Math.round(z.battery)}%`);
    }
    const zone = data?.hive?.zones?.[0];
    if (zone) {
      const st = room(devices.thermostat);
      if (st.temp === null && zone.current !== null && zone.current !== undefined) st.temp = zone.current;
      const cold = ((providers.alerts?.data as any)?.alerts ?? []).some((a: any) => a.id === 'boiler');
      if (zone.online === false) st.issues.push('thermostat offline');
      else if (cold) st.issues.push('heating not warming: boiler pressure?');
      else if (zone.mode === 'BOOST') st.things.push({ icon: Flame, tone: 'on' }), st.detail.push(`Boost to ${zone.target}°${zone.boost_minutes ? `, ${zone.boost_minutes} min left` : ''}`);
      else if (zone.mode === 'OFF') st.detail.push('Heating off');
      else if (zone.heating) st.things.push({ icon: Flame, tone: 'on' }), st.detail.push(`Heating to ${zone.target}°`);
      else st.detail.push(`Set to ${zone.target}°`);
    }
    for (const r of data?.lights?.rooms ?? []) {
      const id = devices.lights[r.name];
      if (!id) continue;
      const st = room(id);
      for (const l of r.lamps) {
        if (l.error) st.issues.push(`${short(l.name, r.name).toLowerCase()} not answering`);
        else if (l.on) st.things.push({ icon: Lightbulb, tone: 'on' }), (st.glow = true);
      }
      if (r.sensor_battery !== null && r.sensor_battery !== undefined && r.sensor_battery < LOW_BATTERY) st.issues.push(`motion sensor battery ${Math.round(r.sensor_battery)}%`);
      if (r.sensor) {
        if (r.sensor_quiet_since) st.issues.push('motion sensor not reporting');
        else if (r.occupied) (st.moving = true), st.things.push({ icon: Footprints, tone: 'cool' });
      }
    }
    for (const t of data?.tv?.tvs ?? []) {
      const id = devices.tv[t.kind];
      if (!id || !t.on) continue;
      const st = room(id);
      st.tv = true;
      st.things.push({ icon: t.kind === 'chromecast' ? Cast : Tv, tone: 'cool' });
      if (t.playing?.app) st.detail.push(clip(`${t.playing.app}${t.playing.title ? `: ${t.playing.title}` : ''}`, 26));
    }
    for (const c of data?.playstation?.consoles ?? []) {
      const id = devices.consoles[c.name];
      if (!id || c.state !== 'on') continue;
      room(id).things.push({ icon: Gamepad2, tone: 'cool' });
      if (c.app) room(id).detail.push(clip(c.app, 26));
    }
    for (const a of data?.zigbee?.appliances ?? []) {
      const id = devices.appliances[a.name];
      if (!id || !a.seen) continue; // its sensor isn't paired yet
      const st = room(id);
      const icon = /dish/i.test(a.name) ? UtensilsCrossed : WashingMachine;
      if (a.state === 'running') st.things.push({ icon, tone: 'on' }), st.detail.push(`${a.name} running`);
      else if (a.state === 'finished' && a.last && nowS() - a.last.end < 3 * 3600) st.detail.push(`${a.name} done ${age(a.last.end)}`);
      if (a.supplies?.low) st.issues.push(`${a.name.toLowerCase()}: ${a.supplies.text ?? 'supplies low'}`);
    }
    const blink = data?.blink;
    if (blink?.systems && blink.armed) for (const id of Object.values(devices.cameras)) room(id).things.push({ icon: Cctv, tone: 'cool' });
    const bell = data?.ring?.doorbells?.[0];
    if (bell) {
      const st = room(devices.doorbell);
      const visit = bell.events?.find((e: any) => nowS() - e.at < 3600);
      if (visit) st.things.push({ icon: BellRing, tone: 'on' }), st.detail.push(visit.kind === 'ding' ? `Doorbell rang ${age(visit.at)}` : `Someone at the door ${age(visit.at)}`);
      if (bell.battery !== null && bell.battery !== undefined && bell.battery < LOW_BATTERY) st.issues.push(`doorbell battery ${bell.battery}%`);
    }
    for (const m of music.placed) room(m.id).things.push({ icon: Music, tone: 'on', art: m.art }), room(m.id).detail.push(m.text);
    for (const p of people) {
      const id = p.room ? roomByName[squash(p.room)] : undefined;
      if (id) room(id).who.push(p.name);
    }
    return s;
  });

  /** Each room's tint: blue below 19°, the plain floor at 19–21°, amber above. */
  const COOL = '92, 200, 255';
  const WARM = '255, 181, 71';
  function tint(t: number | null): string | null {
    if (t === null) return null;
    if (t < 19) return `rgba(${COOL}, ${(0.1 + 0.25 * Math.min(1, (19 - t) / 4)).toFixed(2)})`;
    if (t > 21) return `rgba(${WARM}, ${(0.1 + 0.25 * Math.min(1, (t - 21) / 3)).toFixed(2)})`;
    return null;
  }
  const feel = (t: number | null) => (t === null ? '' : t < 19 ? 'cool' : t > 21 ? 'warm' : '');

  // --- the band: who's home, the alarm, and what needs attention --------------------------

  const armed = $derived(!!data?.security?.armed);
  const alertCount = $derived((((providers.alerts?.data as any)?.alerts ?? []) as any[]).length);
  const issues = $derived(rooms.flatMap((r) => (roomState[r.id]?.issues ?? []).map((i) => `${r.label}: ${i}`)));
  // The heating assistant's latest step ("Down to 17°: everyone's out"), while it's on.
  const assistant = $derived.by(() => {
    const h = data?.heating;
    const last = h && h.mode !== 'off' ? h.actions?.[0] : null;
    if (!last) return null;
    const text = String(last.text).split(/[:;]/)[0]; // "Down to 17°"
    return { text: h.mode === 'watch' ? `Heating would go ${text.toLowerCase()}` : `Heating: ${text.toLowerCase()}`, at: last.t, down: h.phase === 'setback' || /down/i.test(text) };
  });

  // --- outside -----------------------------------------------------------------------------

  const outside = $derived.by(() => {
    const w = data?.weather;
    const r = data?.rain;
    const now = nowS();
    // The chance of rain, hour by hour, from this hour on
    const hours: { hour: string; pop: number }[] = (w?.hourly ?? [])
      .filter((h: any) => new Date(h.time).getTime() / 1000 > now - 3600)
      .slice(0, 8)
      .map((h: any): { hour: string; pop: number } => ({ hour: h.time.slice(11, 13), pop: Math.max(0, Math.min(100, h.pop ?? 0)) }));
    const sun = w?.today ?? null;
    const rise = sun?.sunrise ? new Date(sun.sunrise).getTime() / 1000 : null;
    const set = sun?.sunset ? new Date(sun.sunset).getTime() / 1000 : null;
    // Today's light: from an hour before sunrise to an hour after sunset, on a log scale (1 lx to 100k)
    let line = '';
    let dot: [number, number] | null = null;
    if (rise && set && r?.light_today?.length) {
      const a = rise - 3600;
      const b = set + 3600;
      const X = (t: number) => ((t - a) / (b - a)) * 100;
      const Y = (v: number) => 30 - (Math.log10(Math.max(1, v)) / 5) * 28;
      const pts = (r.light_today as [number, number][]).filter(([t]) => t >= a && t <= b);
      line = pts.map(([t, v], i) => `${i ? 'L' : 'M'}${X(t).toFixed(1)},${Y(v).toFixed(1)}`).join(' ');
      if (r.light && now >= a && now <= b) dot = [X(now), Y(r.light.lux)];
    }
    const most = Math.max(0, ...hours.map((h) => h.pop));
    const first = hours.find((h) => h.pop >= 50);
    const rainNote = most < 20 ? `dry next ${hours.length} h` : first ? `likely from ${first.hour}:00` : `up to ${most}%`;
    return {
      rainNote,
      temp: w?.current?.temp ?? null,
      feels: w?.current?.feels_like ?? null,
      what: w?.current ? describe(w.current.code) : '',
      known: !!r?.sensor?.known,
      raining: !!r?.raining,
      wet: !!r?.wet_sensor,
      since: r?.since ?? null,
      last: r?.last_rain ?? null,
      hours,
      light: r?.light?.lux ?? null,
      line,
      dot,
      sunrise: sun?.sunrise?.slice(11, 16) ?? null,
      sunset: sun?.sunset?.slice(11, 16) ?? null,
      dark: !!(rise && set && (now < rise || now > set)),
      washing: r?.season ? r.washing : null,
    };
  });

  // --- fitting it to the screen ----------------------------------------------------------

  let cw = $state(0);
  let ch = $state(0);
  let rem = $state(16);
  const scale = $derived(Math.min(cw / VB.w, ch / VB.h) || 0);

  /* Measures the stage. Not bind:clientWidth: that needs ResizeObserver, which older
     browsers (the kitchen Fire tablet's kiosk) don't have, and the screen then never starts. */
  function measure(el: HTMLElement) {
    const read = () => {
      cw = el.clientWidth;
      ch = el.clientHeight;
      rem = parseFloat(getComputedStyle(document.documentElement).fontSize) || 16;
    };
    read();
    const RO = (window as any).ResizeObserver;
    if (RO) {
      const ro = new RO(read);
      ro.observe(el);
      return { destroy: () => ro.disconnect() };
    }
    requestAnimationFrame(read); // once laid out
    window.addEventListener('resize', read);
    const tick = setInterval(read, 2000);
    return {
      destroy: () => {
        window.removeEventListener('resize', read);
        clearInterval(tick);
      },
    };
  }
  const at = (p: Pt) => `left: ${((p[0] - VB.x) * scale).toFixed(1)}px; top: ${((p[1] - VB.y) * scale).toFixed(1)}px`;
</script>

<div class="house">
  <!-- The band: who's home and the alarm on the left; on the right, whatever needs attention
       (the alerts, then any room's problem), or all's well. -->
  <div class="band">
    <div class="people">
      {#each people as p (p.id)}
        <div class="person" class:home={p.home}>
          <span class="face">{String(p.name).slice(0, 1)}</span>
          <span class="who"><b>{p.name}</b><span>{p.home ? (p.room ?? 'home') : 'out'}</span></span>
        </div>
      {/each}
      {#if data?.security}
        <span class="chip" class:alert={armed}>
          {#if data.security.night}<Moon size="1.5rem" />Night mode{:else if armed}<ShieldCheck size="1.5rem" />Armed{:else}<Shield size="1.5rem" />Not armed{/if}
        </span>
      {/if}
    </div>
    <div class="news">
      {#if alertCount}
        <AlertBanners max={2} />
      {:else if issues.length}
        {#each issues.slice(0, 3) as i}
          <span class="chip alert"><TriangleAlert size="1.5rem" />{i}</span>
        {/each}
        {#if issues.length > 3}<span class="chip">and {issues.length - 3} more</span>{/if}
      {:else}
        <span class="chip good"><House size="1.5rem" />All's well</span>
        {#if assistant}
          {@const Icon = assistant.down ? Leaf : House}
          <span class="chip"><Icon size="1.5rem" />{assistant.text} · {age(assistant.at)}</span>
        {/if}
      {/if}
      {#each music.elsewhere as m}
        <span class="chip music">{#if m.art}<img class="art" src={m.art} alt="" />{:else}<Music size="1.5rem" />{/if}{m.text}</span>
      {/each}
    </div>
  </div>

  <div class="stage" use:measure>
    {#if scale}
      <div class="plan" style="width: {VB.w * scale}px; height: {VB.h * scale}px">
        <svg viewBox="{VB.x} {VB.y} {VB.w} {VB.h}" width={VB.w * scale} height={VB.h * scale} aria-hidden="true">
          <defs>
            <radialGradient id="glow" cx="50%" cy="50%" r="60%">
              <stop offset="0%" stop-color="#ffb547" stop-opacity="0.55" />
              <stop offset="100%" stop-color="#ffb547" stop-opacity="0.06" />
            </radialGradient>
            <radialGradient id="screen" cx="50%" cy="50%" r="60%">
              <stop offset="0%" stop-color="#6aa8ff" stop-opacity="0.4" />
              <stop offset="100%" stop-color="#6aa8ff" stop-opacity="0" />
            </radialGradient>
          </defs>
          {#each floors as r (r.id)}
            {@const st = roomState[r.id]}
            {@const fill = tint(st?.temp ?? null)}
            <polygon class="floor {r.kind ?? ''}" points={r.d} />
            {#if fill}<polygon points={r.d} fill={fill} />{/if}
            {#if st?.tv}<polygon points={r.d} fill="url(#screen)" />{/if}
            {#if st?.glow}<polygon points={r.d} fill="url(#glow)" />{/if}
            {#if st?.moving}<polygon class="moving" points={r.d} />{/if}
            {#if st?.issues.length}<polygon class="trouble" points={r.d} />{/if}
          {/each}
          {#each walls as w}
            <polyline class="wall" points={w} />
          {/each}
        </svg>

        {#each floorTitles as t}
          <div class="title" style={at(t.at)}>{t.text}</div>
        {/each}
        {#each rooms as r (r.id)}
          {@const st = roomState[r.id]}
          {@const w = roomW[r.id] * scale}
          {@const narrow = !r.row && w < 11 * rem}
          <div class="card {r.kind ?? ''}" class:row={r.row} class:narrow style="{at(labelAt(r))}{r.row ? '' : `; max-width: ${(w * 0.94).toFixed(0)}px`}">
            <div class="name">{r.label}{#if st?.issues.length}<span class="mark"><TriangleAlert size="1.2rem" /></span>{/if}</div>
            {#if st?.who.length}
              <div class="here">
                {#each st.who as n}<span class="who-dot" title={n}>{n.slice(0, 1)}</span>{/each}
              </div>
            {/if}
            {#if st && st.temp !== null}
              <div class="temp {feel(st.temp)}" style="font-size: {Math.min(2.6 * rem, w / 3.6).toFixed(0)}px">{deg(st.temp)}{#if st.hum !== null && !narrow}<span class="hum">{Math.round(st.hum)}%</span>{/if}</div>
              {#if st.hum !== null && narrow}<div class="hum alone">{Math.round(st.hum)}% humidity</div>{/if}
            {/if}
            {#if st?.things.length}
              <div class="things">
                {#each st.things as t}
                  {#if t.art}<img class="art" src={t.art} alt="" />{:else}<span class="thing {t.tone}"><t.icon size="1.7rem" /></span>{/if}
                {/each}
              </div>
            {/if}
            {#each (st?.detail ?? []).slice(0, 2) as d}
              <div class="detail">{d}</div>
            {/each}
          </div>
        {/each}
      </div>
    {/if}
  </div>

  <!-- Outside -->
  <div class="outside">
    {#if outside.temp !== null}
      <div class="tile">
        <div class="label"><CloudSun size="1.4rem" />Outside</div>
        <div class="big">{Math.round(outside.temp)}°</div>
        <div class="sub">{outside.what}{outside.feels !== null ? ` · feels ${Math.round(outside.feels)}°` : ''}</div>
      </div>
    {/if}
    {#if outside.known}
      <div class="tile" class:wet={outside.raining}>
        <div class="label"><CloudRain size="1.4rem" />Rain now</div>
        <div class="big">{outside.raining ? 'Raining' : 'Dry'}</div>
        <div class="sub">
          {#if outside.raining && outside.since}since {hhmm(outside.since)}{:else if outside.wet}sensor wet, no rain measured{:else if outside.last}last rain {age(outside.last.end)} ({outside.last.minutes} min){:else}no rain logged yet{/if}
        </div>
      </div>
    {/if}
    {#if outside.hours.length}
      <div class="tile wide">
        <div class="label"><CloudRain size="1.4rem" />Chance of rain<b class="note">{outside.rainNote}</b></div>
        <div class="bars">
          {#each outside.hours as h}
            <div class="bar" title="{h.hour}:00 {h.pop}%">
              <span class="pct">{h.pop >= 20 ? `${h.pop}%` : ''}</span>
              <span class="col"><i style="height: {Math.max(4, h.pop)}%" class:likely={h.pop >= 50}></i></span>
              <span class="hr">{h.hour}</span>
            </div>
          {/each}
        </div>
      </div>
    {/if}
    {#if outside.light !== null || outside.sunset}
      <div class="tile wide">
        <div class="label"><Sun size="1.4rem" />Light{#if outside.light !== null}<b>{lux(outside.light)}</b>{/if}</div>
        {#if outside.line}
          <div class="sparkbox">
            <svg class="spark" viewBox="0 0 100 32" preserveAspectRatio="none" aria-hidden="true">
              <path d={outside.line} />
            </svg>
            {#if outside.dot}<span class="now" style="left: {outside.dot[0]}%; top: {(outside.dot[1] / 32) * 100}%"></span>{/if}
          </div>
        {/if}
        <div class="sub sun">
          {#if outside.sunrise}<span><Sunrise size="1.3rem" />{outside.sunrise}</span>{/if}
          {#if outside.sunset}<span><Sunset size="1.3rem" />{outside.sunset}</span>{/if}
          {#if outside.dark}<span>dark</span>{/if}
        </div>
      </div>
    {/if}
    {#if outside.washing}
      <div class="tile">
        <div class="label"><Shirt size="1.4rem" />Washing</div>
        <div class="big small">{outside.washing.out ? 'Out' : 'In'}</div>
        <div class="sub">{outside.washing.out ? `out since ${hhmm(outside.washing.since)}` : 'tap Washing out on the phone'}</div>
      </div>
    {/if}
  </div>
</div>

<style>
  /* Margins, not flex gap: the kitchen tablet's browser predates gap in flexbox. */
  .house {
    height: 100%;
    display: flex;
    flex-direction: column;
  }

  /* --- the band --- */
  .band {
    flex: none;
    display: flex;
    align-items: center;
    margin-bottom: 0.6rem;
  }
  .people {
    flex: none;
    display: flex;
    align-items: center;
  }
  .person {
    display: flex;
    align-items: center;
    margin-right: 1.4rem;
    color: var(--ink-3);
  }
  .face {
    width: 3.4rem;
    height: 3.4rem;
    border-radius: 50%;
    display: flex;
    align-items: center;
    justify-content: center;
    font-size: 1.7rem;
    font-weight: 700;
    background: var(--bg-elevated);
    border: 0.2rem solid var(--line);
    margin-right: 0.6rem;
  }
  .person.home .face {
    border-color: var(--good);
    color: var(--ink);
    background: rgba(79, 209, 139, 0.14);
  }
  .who {
    display: flex;
    flex-direction: column;
    line-height: 1.15;
    font-size: 1.1rem;
  }
  .who b {
    font-size: 1.35rem;
    font-weight: 600;
  }
  .person.home .who b {
    color: var(--ink);
  }
  .person.home .who span {
    color: var(--good);
  }
  .news {
    flex: 1;
    min-width: 0;
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    justify-content: flex-end;
  }
  .news > :global(.banners) {
    flex: 1;
    margin-bottom: 0;
  }
  .chip {
    display: inline-flex;
    align-items: center;
    margin: 0.25rem 0 0.25rem 0.8rem;
    padding: 0.5rem 1.2rem;
    border-radius: 999px;
    background: var(--bg-elevated);
    border: 1px solid var(--line);
    color: var(--ink-2);
    font-size: 1.4rem;
    white-space: nowrap;
  }
  .chip > :global(svg) {
    flex: none;
    margin-right: 0.5rem;
  }
  .chip.alert {
    color: var(--hot);
    border-color: var(--hot);
    background: rgba(255, 122, 89, 0.12);
  }
  .chip.good {
    color: var(--good);
  }
  .chip.music {
    color: var(--warm);
  }
  .chip .art {
    flex: none;
    width: 2.2rem;
    height: 2.2rem;
    margin: -0.3rem 0.6rem -0.3rem -0.6rem;
    border-radius: 0.3rem;
    object-fit: cover;
  }

  /* --- the plan --- */
  .stage {
    flex: 1;
    min-height: 0;
    margin: 1.6rem 0 0.8rem;
    display: flex;
    align-items: center;
    justify-content: center;
  }
  .plan {
    position: relative;
  }
  svg {
    position: absolute;
    left: 0;
    top: 0;
    overflow: visible;
  }
  .floor {
    fill: #1a2231;
    stroke: rgba(255, 255, 255, 0.06);
    stroke-width: 0.02;
  }
  .floor.hall,
  .floor.bath {
    fill: #161d2a;
  }
  .floor.garden {
    fill: #13261b;
    stroke: rgba(79, 209, 139, 0.18);
  }
  .moving {
    fill: rgba(106, 168, 255, 0.1);
    stroke: var(--accent);
    stroke-width: 0.07;
    animation: pulse 2s ease-in-out infinite;
  }
  .trouble {
    fill: none;
    stroke: var(--hot);
    stroke-width: 0.06;
    stroke-dasharray: 0.25 0.18;
  }
  @keyframes pulse {
    50% {
      stroke-opacity: 0.25;
    }
  }
  .wall {
    fill: none;
    stroke: #3d4a63;
    stroke-width: 0.14;
    stroke-linecap: square;
  }
  .title {
    position: absolute;
    transform: translate(0, -100%);
    color: var(--ink-3);
    font-size: 1.4rem;
    letter-spacing: 0.08em;
    text-transform: uppercase;
    white-space: nowrap;
  }
  /* Words on the floor, not a box over it: the room's colour shows around them. */
  .card {
    position: absolute;
    transform: translate(-50%, -50%);
    display: flex;
    flex-direction: column;
    align-items: center;
    white-space: nowrap;
    text-align: center;
    line-height: 1.2;
    text-shadow: 0 0 0.4rem #0b0f17, 0 0 0.8rem #0b0f17;
  }
  .card.row {
    flex-direction: row;
    flex-wrap: wrap;
    justify-content: center;
    width: 30rem;
  }
  .card.row > * {
    margin: 0 0.6rem;
  }
  .name {
    display: flex;
    align-items: center;
    font-size: 1.1rem;
    font-weight: 600;
    letter-spacing: 0.06em;
    text-transform: uppercase;
    color: var(--ink-2);
  }
  /* Who's in the room: their initials, like the faces in the band. */
  .here {
    display: flex;
    justify-content: center;
    margin: 0.2rem 0;
  }
  .who-dot {
    width: 2.2rem;
    height: 2.2rem;
    border-radius: 50%;
    display: flex;
    align-items: center;
    justify-content: center;
    margin: 0 0.15rem;
    font-size: 1.2rem;
    font-weight: 700;
    color: var(--ink);
    background: rgba(79, 209, 139, 0.22);
    border: 0.15rem solid var(--good);
  }
  .mark {
    display: inline-flex;
    margin-left: 0.4rem;
    color: var(--hot);
  }
  .temp {
    font-size: 2.6rem;
    font-weight: 700;
    color: var(--ink);
    font-variant-numeric: tabular-nums;
  }
  .card .name {
    white-space: normal;
    justify-content: center;
  }
  .card.narrow .detail {
    white-space: normal;
  }
  .hum.alone {
    margin-left: 0;
    font-size: 1.05rem;
  }
  .temp.cool {
    color: var(--cool);
  }
  .temp.warm {
    color: var(--warm);
  }
  .hum {
    font-size: 1.2rem;
    font-weight: 500;
    color: var(--ink-3);
    margin-left: 0.4rem;
  }
  .things {
    display: flex;
    align-items: center;
    justify-content: center;
    margin-top: 0.3rem;
  }
  .thing {
    display: inline-flex;
    margin: 0 0.25rem;
  }
  .thing.on {
    color: var(--warm);
  }
  .thing.cool {
    color: var(--accent);
  }
  .thing.alert {
    color: var(--hot);
  }
  .things .art {
    width: 2rem;
    height: 2rem;
    margin: 0 0.25rem;
    border-radius: 0.3rem;
    object-fit: cover;
    box-shadow: 0 0 0 1px rgba(255, 255, 255, 0.12);
  }
  .detail {
    font-size: 1.1rem;
    color: var(--ink-2);
    margin-top: 0.15rem;
  }

  /* --- outside --- */
  .outside {
    flex: none;
    display: flex;
    margin: 0 -0.4rem;
  }
  .tile {
    flex: 1 1 0;
    min-width: 0;
    margin: 0 0.4rem;
    padding: 1rem 1.3rem;
    border-radius: var(--radius);
    background: var(--bg-elevated);
    border: 1px solid var(--line);
  }
  .tile.wide {
    flex: 1.6 1 0;
  }
  .tile.wet {
    border-color: var(--rain);
    background: rgba(76, 141, 255, 0.14);
  }
  .tile.wet .big {
    color: var(--rain);
  }
  .label {
    display: flex;
    align-items: center;
    font-size: 1.15rem;
    color: var(--ink-3);
    text-transform: uppercase;
    letter-spacing: 0.06em;
  }
  .label > :global(svg) {
    margin-right: 0.5rem;
  }
  .label b.note {
    font-size: 1.2rem;
    font-weight: 500;
    color: var(--ink-2);
  }
  .label b {
    margin-left: auto;
    font-size: 1.5rem;
    color: var(--ink);
    text-transform: none;
    letter-spacing: 0;
  }
  .big {
    font-size: 3.4rem;
    font-weight: 700;
    line-height: 1.15;
    color: var(--ink);
  }
  .big.small {
    font-size: 2.8rem;
  }
  .sub {
    font-size: 1.15rem;
    color: var(--ink-2);
    white-space: nowrap;
    overflow: hidden;
    text-overflow: ellipsis;
  }
  .sun {
    display: flex;
    margin-top: 0.3rem;
  }
  .sun span {
    display: inline-flex;
    align-items: center;
    margin-right: 1.2rem;
  }
  .sun :global(svg) {
    margin-right: 0.35rem;
    color: var(--warm);
  }
  /* The chance of rain: a thin bar an hour, labelled where it matters. */
  .bars {
    display: flex;
    height: 5.6rem;
    margin-top: 0.4rem;
  }
  .bar {
    flex: 1;
    display: flex;
    flex-direction: column;
    align-items: center;
  }
  .pct {
    font-size: 0.95rem;
    color: var(--ink-2);
    height: 1.2rem;
  }
  .col {
    flex: 1;
    width: 1.1rem;
    display: flex;
    align-items: flex-end;
  }
  .col i {
    display: block;
    width: 100%;
    border-radius: 0.3rem 0.3rem 0 0;
    background: rgba(76, 141, 255, 0.45);
  }
  .col i.likely {
    background: var(--rain);
  }
  .hr {
    font-size: 0.95rem;
    color: var(--ink-3);
    margin-top: 0.2rem;
  }
  /* Today's light outside: a line from before sunrise to after sunset, and now. */
  .spark {
    position: static;
    display: block;
    width: 100%;
    height: 4.2rem;
  }
  .spark path {
    fill: none;
    stroke: var(--warm);
    stroke-width: 2px;
    vector-effect: non-scaling-stroke;
  }
  .sparkbox {
    position: relative;
    margin-top: 0.4rem;
  }
  /* now: a dot on the line (HTML, so the stretched drawing doesn't squash it) */
  .now {
    position: absolute;
    width: 0.9rem;
    height: 0.9rem;
    margin: -0.45rem 0 0 -0.45rem;
    border-radius: 50%;
    background: var(--warm);
    box-shadow: 0 0 0 0.2rem var(--bg-elevated);
  }
</style>
