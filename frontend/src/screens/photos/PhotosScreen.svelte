<script lang="ts" module>
  // Survives between visits, so each visit carries on where the last one stopped.
  let cursor = 0;
</script>

<script lang="ts">
  import { onDestroy } from 'svelte';
  import { fade } from 'svelte/transition';
  import type { ScreenProps } from '..';
  import { display } from '../../lib/clock.svelte';

  interface Photo {
    url: string;
    name: string;
    taken: string | null;
  }

  let { data, options }: ScreenProps<{ photos: Photo[] }> = $props();
  const photos = $derived(data?.photos ?? []);
  const perPhoto: number = $derived(options.per_photo ?? 10);

  let index = $state(cursor);
  const photo = $derived(photos.length ? photos[index % photos.length] : null);

  $effect(() => {
    const timer = setInterval(() => index++, perPhoto * 1000);
    return () => clearInterval(timer);
  });
  onDestroy(() => {
    cursor = index + 1;
  });

  function caption(p: Photo) {
    if (!p.taken) return null;
    const t = new Date(p.taken);
    const when = new Intl.DateTimeFormat(display.locale, { month: 'long', year: 'numeric' }).format(t);
    const years = new Date().getFullYear() - t.getFullYear();
    return years >= 1 ? `${when} · ${years} year${years > 1 ? 's' : ''} ago` : when;
  }
</script>

<div class="frame">
  {#if photo}
    {#key photo.url}
      <div class="slide" transition:fade={{ duration: 1200 }}>
        <!-- Blurred copy fills the edges when the photo's shape doesn't match the screen. -->
        <img class="bg" src={photo.url} alt="" />
        <img class="fg" src={photo.url} alt="" style:animation-duration="{perPhoto + 2}s" />
        {#if caption(photo)}<div class="caption">{caption(photo)}</div>{/if}
      </div>
    {/key}
  {/if}
</div>

<style>
  .frame {
    position: relative;
    height: 100%;
    border-radius: var(--radius);
    overflow: hidden;
    background: #000;
  }
  .slide {
    position: absolute;
    top: 0; /* not inset: 0 (Chromium 87+; the TVs run 68 and 79) */
    right: 0;
    bottom: 0;
    left: 0;
  }
  img {
    position: absolute;
    top: 0; /* not inset: 0 (Chromium 87+; the TVs run 68 and 79) */
    right: 0;
    bottom: 0;
    left: 0;
    width: 100%;
    height: 100%;
  }
  .bg {
    object-fit: cover;
    filter: blur(40px) brightness(0.45) saturate(1.2);
    transform: scale(1.15);
  }
  .fg {
    object-fit: contain;
    animation-name: drift;
    animation-timing-function: linear;
    animation-fill-mode: both;
  }
  /* Slow "Ken Burns" zoom so the photo feels alive. */
  @keyframes drift {
    from {
      transform: scale(1);
    }
    to {
      transform: scale(1.04);
    }
  }
  .caption {
    position: absolute;
    left: 2rem;
    bottom: 1.6rem;
    font-size: 1.6rem;
    font-weight: 500;
    color: #fff;
    text-shadow: 0 1px 8px rgba(0, 0, 0, 0.8);
    background: rgba(0, 0, 0, 0.35);
    padding: 0.4rem 1rem;
    border-radius: 0.6rem;
  }
</style>
