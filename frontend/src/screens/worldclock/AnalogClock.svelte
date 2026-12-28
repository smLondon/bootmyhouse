<script lang="ts">
  let { h, m, s, night = false }: { h: number; m: number; s: number; night?: boolean } = $props();

  const hourAngle = $derived(((h % 12) + m / 60) * 30);
  const minuteAngle = $derived((m + s / 60) * 6);
  const secondAngle = $derived(s * 6);
</script>

<svg viewBox="0 0 100 100" class:night aria-hidden="true">
  <circle class="face" cx="50" cy="50" r="48" />
  {#each Array(12) as _, i}
    <line
      class="tick"
      class:major={i % 3 === 0}
      x1="50"
      y1={i % 3 === 0 ? 8 : 10}
      x2="50"
      y2="15"
      transform="rotate({i * 30} 50 50)"
    />
  {/each}
  <line class="hand hour" x1="50" y1="50" x2="50" y2="27" transform="rotate({hourAngle} 50 50)" />
  <line class="hand minute" x1="50" y1="50" x2="50" y2="14" transform="rotate({minuteAngle} 50 50)" />
  <line class="hand second" x1="50" y1="58" x2="50" y2="12" transform="rotate({secondAngle} 50 50)" />
  <circle class="pin" cx="50" cy="50" r="2.5" />
</svg>

<style>
  svg {
    width: 100%;
    height: 100%;
    display: block;
  }
  .face {
    fill: #222b3b;
    stroke: var(--line);
    stroke-width: 1;
  }
  .night .face {
    fill: #10141d;
  }
  .tick {
    stroke: var(--ink-3);
    stroke-width: 1.5;
    stroke-linecap: round;
  }
  .tick.major {
    stroke: var(--ink-2);
    stroke-width: 2.5;
  }
  .hand {
    stroke: var(--ink);
    stroke-linecap: round;
  }
  .hour {
    stroke-width: 5;
  }
  .minute {
    stroke-width: 3.5;
  }
  .second {
    stroke: var(--hot);
    stroke-width: 1.5;
  }
  .pin {
    fill: var(--hot);
  }
</style>
