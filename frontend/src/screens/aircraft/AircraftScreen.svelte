<script lang="ts" module>
  // Kept between visits to the screen: the map only changes with the centre.
  let cached: any = null;
</script>

<script lang="ts">
  // The aircraft overhead, on a map of the local area (about 8 km out from the house).
  // The planes come from the flights provider (backend/providers/flights.py: adsb.lol, asked about
  // the whole of London), already in km east and north of the house, so nothing here knows where
  // the house is. The map is London's OpenStreetMap data, cut out around the same centre by the Pi
  // (GET /api/flights/map). In demo mode both are centred on Charing Cross instead.
  // Between updates (every 8 s while this is showing) each plane is moved on along its heading at
  // its speed, so they glide rather than jump; a short trail shows where each has been.
  import { onDestroy, onMount } from 'svelte';
  import type { ScreenProps } from '..';

  interface Plane {
    id: string;
    cs: string;
    x: number;
    y: number;
    km: number;
    trk: number;
    ft: number;
    kmh: number;
    up: number;
    kind: 'jet' | 'heavy' | 'light' | 'heli';
    model: string | null;
    owner: string | null;
    from: string | null;
    to: string | null;
  }
  interface Flights {
    planes: Plane[];
    range_km: number;
    centre?: 'home' | 'london';
    at: number;
  }
  interface Named {
    name: string;
    x: number;
    y: number;
    size?: string;
    tube?: boolean;
    iata?: string | null;
  }
  interface MapData {
    centre: string;
    layers: Record<string, number[][]>;
    places: Named[];
    stations: Named[];
    airports: Named[];
    missing?: boolean;
  }

  let { data }: ScreenProps<Flights> = $props();

  const R = 8; // km from the centre to the top and bottom edges
  const RINGS = [2, 4, 6, 8];

  // --- The map (fetched once per centre, kept between visits) ---------------------------------
  let map = $state<MapData | null>(cached);
  const centre = $derived(data?.centre ?? 'home');
  $effect(() => {
    if (map?.centre === centre) return;
    fetch('/api/flights/map')
      .then((r) => (r.ok ? r.json() : null))
      .then((m: MapData | null) => {
        if (m) map = cached = m;
      })
      .catch(() => {});
  });

  // One path per layer: thousands of road pieces as separate elements would be slow on the tablet.
  function path(shapes: number[][] | undefined, closed: boolean): string {
    if (!shapes) return '';
    let d = '';
    for (const s of shapes) {
      d += `M${s[0]},${-s[1]}`;
      for (let i = 2; i < s.length; i += 2) d += `L${s[i]},${-s[i + 1]}`;
      if (closed) d += 'Z';
    }
    return d;
  }
  // Kept plain (1 Jan 2027, the user: "too detailed"): the water, the bigger parks, main roads and
  // motorways; no railways, canals, minor roads or stations, and fewer names.
  const PARK_KM2 = 0.4; // smaller green patches aren't drawn
  function area(s: number[]): number {
    let a = 0;
    for (let i = 0; i + 3 < s.length; i += 2) a += s[i] * s[i + 3] - s[i + 2] * s[i + 1];
    return Math.abs(a) / 2;
  }
  const paths = $derived.by(() => {
    const L = map?.layers ?? {};
    return {
      water: path(L.water, true),
      green: path((L.green ?? []).filter((s) => area(s) > PARK_KM2), true),
      airfield: path(L.airfield, true),
      primary: path(L.primary, false),
      motorway: path(L.motorway, false),
    };
  });

  // Place names, thinned out so they don't pile up: towns, then districts (no villages or quarters),
  // each only where no name already placed is within about 3.5 km.
  const RANK: Record<string, number> = { town: 0, suburb: 1, village: 2, quarter: 3 };
  const places = $derived.by(() => {
    const all = [...(map?.places ?? [])].sort((a, b) => (RANK[a.size ?? ''] ?? 9) - (RANK[b.size ?? ''] ?? 9));
    const kept: Named[] = [];
    for (const pl of all) {
      if (Math.abs(pl.y) > R + 0.5 || (pl.size !== 'town' && pl.size !== 'suburb')) continue;
      const gap = pl.size === 'town' ? 3.6 : 3.4;
      if (Math.hypot(pl.x, pl.y) < 0.8) continue; // leave the middle to Home
      if (kept.every((k) => Math.hypot(k.x - pl.x, (k.y - pl.y) * 2.2) > gap)) kept.push(pl); // names are wide, not tall
    }
    return kept;
  });

  // --- Telling the Pi we're looking (it then asks every 8 s rather than every 2 minutes) ------
  const watch = () => fetch('/api/flights/watch', { method: 'POST' }).catch(() => {});
  let watchTimer: ReturnType<typeof setInterval> | undefined;
  let tick: ReturnType<typeof setInterval> | undefined;
  let now = $state(Date.now() / 1000);
  onMount(() => {
    watch();
    watchTimer = setInterval(watch, 60_000);
    tick = setInterval(() => (now = Date.now() / 1000), 250);
  });
  onDestroy(() => {
    clearInterval(watchTimer);
    clearInterval(tick);
  });

  // --- Where each plane is now, and where it's been -------------------------------------------
  const trails = new Map<string, { pts: [number, number][]; seen: number }>();
  let trailsVersion = $state(0);
  $effect(() => {
    if (!data) return;
    const t = data.at;
    for (const p of data.planes) {
      const tr = trails.get(p.id) ?? { pts: [], seen: t };
      const last = tr.pts[tr.pts.length - 1];
      if (!last || Math.hypot(last[0] - p.x, last[1] - p.y) > 0.05) tr.pts.push([p.x, p.y]);
      if (tr.pts.length > 12) tr.pts.shift();
      tr.seen = t;
      trails.set(p.id, tr);
    }
    for (const [id, tr] of trails) if (t - tr.seen > 120) trails.delete(id);
    trailsVersion++;
  });

  function moved(p: Plane): [number, number] {
    const dt = Math.min(Math.max(now - (data?.at ?? now), 0), 30); // never guess more than 30 s ahead
    const km = (p.kmh / 3600) * dt;
    const a = (p.trk * Math.PI) / 180;
    return [p.x + km * Math.sin(a), p.y + km * Math.cos(a)];
  }

  const planes = $derived((data?.planes ?? []).map((p) => ({ ...p, at: moved(p) })));
  const near = $derived(planes.filter((p) => p.km <= R + 2).slice(0, 4)); // the nearest four: as many as fit

  function colour(ft: number): string {
    return ft < 3000 ? 'var(--hot)' : ft < 10000 ? 'var(--warm)' : 'var(--cool)';
  }
  const thousands = (n: number) => n.toLocaleString('en-GB');
  function heightWords(p: Plane): string {
    const arrow = p.up > 300 ? ' ↑' : p.up < -300 ? ' ↓' : '';
    return `${thousands(Math.round(p.ft / 100) * 100)} ft${arrow}`;
  }
  function what(p: Plane): string {
    if (p.from && p.to) return `${p.from} → ${p.to}`;
    return p.model ?? (p.kind === 'heli' ? 'Helicopter' : '');
  }

  // --- Sizing: the map is R km to the top and bottom, as wide as the space allows -------------
  let w = $state(1000);
  let h = $state(800);
  const half = $derived((R * w) / Math.max(h, 1));
  const viewBox = $derived(`${-half} ${-R} ${2 * half} ${2 * R}`);
  const px = $derived((2 * R) / Math.max(h, 1)); // one screen pixel, in km
</script>

<section class="aircraft">
  <div class="map" bind:clientWidth={w} bind:clientHeight={h}>
    <svg {viewBox} preserveAspectRatio="xMidYMid meet" role="img" aria-label="Aircraft over the local area">
      <path d={paths.green} class="green" />
      <path d={paths.airfield} class="airfield" />
      <path d={paths.water} class="water" />
      <path d={paths.primary} class="road primary" stroke-width={1.6 * px} />
      <path d={paths.motorway} class="road motorway" stroke-width={3 * px} />

      {#each RINGS as r (r)}
        <circle cx="0" cy="0" {r} class="ring" stroke-width={px} stroke-dasharray="{4 * px} {6 * px}" />
        <text x={r * 0.7071 + 4 * px} y={-r * 0.7071 - 4 * px} class="ring-label" font-size={13 * px}>{r} km</text>
      {/each}

      {#each places as pl (pl.name)}
        <text x={pl.x} y={-pl.y} class="place" class:town={pl.size === 'town'} font-size={(pl.size === 'town' ? 19 : 14) * px}>{pl.name}</text>
      {/each}
      {#each map?.airports ?? [] as a (a.name)}
        <text x={a.x} y={-a.y} class="airport" font-size={15 * px}>✈ {a.name}</text>
      {/each}

      {#if centre === 'home'}
        <circle cx="0" cy="0" r={14 * px} class="home-glow" />
        <circle cx="0" cy="0" r={5 * px} class="home" />
        <text x="0" y={22 * px} class="home-label" font-size={14 * px}>Home</text>
      {/if}

      {#key trailsVersion}
        {#each planes as p (p.id)}
          {@const tr = trails.get(p.id)}
          {#if tr && tr.pts.length > 1}
            <polyline points={[...tr.pts, p.at].map(([x, y]) => `${x},${-y}`).join(' ')} class="trail" stroke={colour(p.ft)} stroke-width={2 * px} />
          {/if}
        {/each}
      {/key}

      {#each planes as p (p.id)}
        <g transform="translate({p.at[0]} {-p.at[1]})" style="color: {colour(p.ft)}">
          <g transform="rotate({p.trk}) scale({(p.kind === 'heavy' ? 1.25 : p.kind === 'light' ? 0.8 : 1) * px})">
            {#if p.kind === 'heli'}
              <circle r="7" fill="currentColor" />
              <path d="M-16,-16 L16,16 M16,-16 L-16,16" stroke="currentColor" stroke-width="3" />
            {:else}
              <path d="M0,-18 L3,-10 L3,-4 L17,4 L17,8 L3,4 L3,12 L8,16 L8,19 L0,17 L-8,19 L-8,16 L-3,12 L-3,4 L-17,8 L-17,4 L-3,-4 L-3,-10 Z" fill="currentColor" stroke="#0b0f17" stroke-width="1.5" />
            {/if}
          </g>
          <text x={16 * px} y={-10 * px} class="plane-label" font-size={15 * px}>{p.cs}</text>
          <text x={16 * px} y={7 * px} class="plane-height" font-size={13 * px}>{heightWords(p)}</text>
        </g>
      {/each}
    </svg>
    <div class="credit">Map © OpenStreetMap contributors · planes from adsb.lol</div>
    {#if map?.missing}<div class="nomap">No map yet: run backend/tools/flight_map.py</div>{/if}
  </div>

  <aside>
    <h2>Overhead</h2>
    <p class="sub">{planes.filter((p) => p.km <= R + 2).length ? `${planes.filter((p) => p.km <= R + 2).length} within ${R + 2} km` : `Nothing within ${R + 2} km just now`}{centre === 'london' ? ' of central London' : ''}</p>
    <ul>
      {#each near as p (p.id)}
        <li>
          <span class="dot" style="background: {colour(p.ft)}"></span>
          <div class="cs">{p.cs}</div>
          <div class="what">{what(p)}</div>
          <div class="nums">{heightWords(p)} · {thousands(p.kmh)} km/h · {p.km} km away</div>
          {#if p.from && p.to && p.model}<div class="model">{p.model}</div>{/if}
        </li>
      {/each}
    </ul>
  </aside>
</section>

<style>
  .aircraft {
    display: grid;
    grid-template-columns: 1fr 24rem;
    gap: var(--gutter);
    height: 100%;
    min-height: 0;
  }
  .map {
    position: relative;
    min-height: 0;
    border-radius: var(--radius);
    overflow: hidden;
    background: #0a1220;
  }
  svg {
    width: 100%;
    height: 100%;
    display: block;
  }
  .green {
    fill: #0f2119;
  }
  .airfield {
    fill: #1a2030;
  }
  .water {
    fill: #12345a;
  }
  .road {
    fill: none;
    stroke: #1f2840;
    stroke-linecap: round;
    stroke-linejoin: round;
  }
  .road.primary {
    stroke: #1c2438;
  }
  .road.motorway {
    stroke: #3a4663;
  }
  .ring {
    fill: none;
    stroke: rgba(106, 168, 255, 0.28);
  }
  .ring-label {
    fill: rgba(106, 168, 255, 0.5);
    font-family: var(--font);
  }
  .place {
    fill: #7a8497;
    font-family: var(--font);
    text-anchor: middle;
    dominant-baseline: middle;
    paint-order: stroke;
    stroke: #0a1220;
    stroke-width: 0.06;
  }
  .place.town {
    fill: #a3acbd;
    font-weight: 600;
  }
  .airport {
    fill: #b4bccb;
    font-family: var(--font);
    text-anchor: middle;
    font-weight: 600;
  }
  .home {
    fill: var(--accent);
  }
  .home-glow {
    fill: rgba(106, 168, 255, 0.18);
  }
  .home-label {
    fill: var(--accent);
    font-family: var(--font);
    font-weight: 700;
    text-anchor: middle;
  }
  .trail {
    fill: none;
    opacity: 0.45;
    stroke-linecap: round;
    stroke-linejoin: round;
  }
  .plane-label {
    fill: var(--ink);
    font-family: var(--font);
    font-weight: 700;
    paint-order: stroke;
    stroke: #0a1220;
    stroke-width: 0.08;
  }
  .plane-height {
    fill: var(--ink-2);
    font-family: var(--font);
    paint-order: stroke;
    stroke: #0a1220;
    stroke-width: 0.06;
  }
  .credit {
    position: absolute;
    right: 0;
    bottom: 0;
    padding: 0.25rem 0.7rem;
    font-size: 0.85rem;
    color: var(--ink-3);
    background: rgba(10, 18, 32, 0.85);
    border-top-left-radius: 0.6rem;
  }
  .nomap {
    position: absolute;
    left: 1rem;
    top: 1rem;
    color: var(--warm);
  }
  aside {
    min-height: 0;
    overflow: hidden;
  }
  h2 {
    margin: 0;
    font-size: 2.4rem;
  }
  .sub {
    margin: 0.3rem 0 1.2rem;
    color: var(--ink-3);
    font-size: 1.2rem;
  }
  ul {
    list-style: none;
    margin: 0;
    padding: 0;
    display: grid;
    gap: 0.9rem;
  }
  li {
    position: relative;
    padding: 0.9rem 1rem 0.9rem 2.2rem;
    background: var(--bg-elevated);
    border-radius: 0.9rem;
  }
  .dot {
    position: absolute;
    left: 0.9rem;
    top: 1.35rem;
    width: 0.75rem;
    height: 0.75rem;
    border-radius: 50%;
  }
  .cs {
    font-size: 1.5rem;
    font-weight: 700;
  }
  .what {
    font-size: 1.15rem;
    color: var(--ink-2);
  }
  .nums {
    font-size: 1rem;
    color: var(--ink-3);
    margin-top: 0.2rem;
  }
  .model {
    font-size: 0.95rem;
    color: var(--ink-3);
  }
</style>
