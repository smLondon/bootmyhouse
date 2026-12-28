<script lang="ts">
  import { onMount } from 'svelte';
  import { interrupts } from '../../lib/store.svelte';
  import type { ScreenProps } from '..';

  // Shown as an interrupt for the athaan's 3 minutes, at each prayer's start (backend/providers/
  // speaker.py, show_athaan); `options.prayer` is its name. The family's picture (public/athaan.jpg,
  // 1344 x 756) has an empty box at the bottom for the prayer's name: the name is put there.
  // A tap closes it and the dashboard carries on.
  let { options }: ScreenProps = $props();

  const IMG_W = 1344;
  const IMG_H = 756;
  // The empty box at the bottom of the picture, in the picture's own pixels.
  const BOX = { left: 392, top: 729, width: 560, height: 27 };

  // The picture as big as fits, without cropping (worked out here: the TVs' Chromium 68 has no
  // aspect-ratio or min()/max() in CSS). Measured by hand, on start and when the window changes:
  // not bind:clientWidth, which needs ResizeObserver, and the kitchen's Fire tablet hasn't got it
  // (the first test, 22 Dec 2026, stayed on Home there).
  let area: HTMLElement;
  let scale = $state(0);
  function measure() {
    if (area) scale = Math.min(area.offsetWidth / IMG_W, area.offsetHeight / IMG_H) || 0;
  }
  onMount(() => {
    measure();
    const later = setTimeout(measure, 300); // after the fade-in has settled
    window.addEventListener('resize', measure);
    return () => {
      clearTimeout(later);
      window.removeEventListener('resize', measure);
    };
  });
</script>

<button type="button" class="athaan" bind:this={area} onclick={() => (interrupts.current = null)}>
  {#if scale}
    <div class="picture" style:width="{IMG_W * scale}px" style:height="{IMG_H * scale}px">
      <img src="/athaan.jpg" alt="Athaan: the call to prayer" />
      <div
        class="prayer"
        style:left="{BOX.left * scale}px"
        style:top="{BOX.top * scale}px"
        style:width="{BOX.width * scale}px"
        style:height="{BOX.height * scale}px"
        style:font-size="{BOX.height * scale * 0.8}px"
      >
        {options.prayer ?? ''}
      </div>
    </div>
  {/if}
</button>

<style>
  /* Plain flexbox and sizes in px (no gap, no inset, no aspect-ratio): the TVs run Chromium 68 and 79. */
  .athaan {
    display: flex;
    align-items: center;
    justify-content: center;
    width: 100%;
    height: 100%;
    padding: 0;
    border: 0;
    border-radius: var(--radius);
    overflow: hidden;
    cursor: pointer;
    /* the picture's own top and bottom colours, round it when the screen's a different shape */
    background: linear-gradient(#0a1e36, #10213a);
  }
  .picture {
    position: relative;
    flex: none;
  }
  img {
    display: block;
    width: 100%;
    height: 100%;
  }
  .prayer {
    position: absolute;
    display: flex;
    align-items: center;
    justify-content: center;
    overflow: hidden;
    white-space: nowrap;
    font-family: Georgia, 'Times New Roman', 'DejaVu Serif', serif;
    font-weight: 700;
    letter-spacing: 0.14em;
    text-transform: uppercase;
    color: #e9c98b;
    text-shadow: 0 0 0.4em rgba(233, 201, 139, 0.45);
  }
</style>
