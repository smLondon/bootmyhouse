<script lang="ts">
  import {
    Cloud,
    CloudDrizzle,
    CloudFog,
    CloudHail,
    CloudLightning,
    CloudMoon,
    CloudRain,
    CloudSnow,
    CloudSun,
    Cloudy,
    Moon,
    Sun,
  } from '@lucide/svelte';
  import { iconKind } from './codes';

  let { code, isDay = true, size = '3rem' }: { code: number; isDay?: boolean; size?: string } = $props();

  const kind = $derived(iconKind(code));

  // Colour carries the "feel" (sun = warm, rain = blue); the shape carries the meaning.
  const spec = $derived.by(() => {
    switch (kind) {
      case 'clear':
        return isDay ? { Icon: Sun, color: 'var(--warm)' } : { Icon: Moon, color: '#d6dcff' };
      case 'partly':
        return isDay ? { Icon: CloudSun, color: 'var(--warm)' } : { Icon: CloudMoon, color: '#d6dcff' };
      case 'overcast':
        return { Icon: Cloudy, color: 'var(--ink-2)' };
      case 'fog':
        return { Icon: CloudFog, color: 'var(--ink-3)' };
      case 'drizzle':
        return { Icon: CloudDrizzle, color: 'var(--cool)' };
      case 'rain':
        return { Icon: CloudRain, color: 'var(--rain)' };
      case 'snow':
        return { Icon: CloudSnow, color: '#e8f4ff' };
      case 'thunder':
        return { Icon: CloudLightning, color: 'var(--warm)' };
      case 'hail':
        return { Icon: CloudHail, color: 'var(--cool)' };
      default:
        return { Icon: Cloud, color: 'var(--ink-2)' };
    }
  });
</script>

<span class="icon" style:width={size} style:height={size} style:color={spec.color}>
  <spec.Icon size="100%" strokeWidth={1.5} />
</span>

<style>
  .icon {
    display: inline-flex;
    flex: none;
  }
  .icon :global(svg) {
    width: 100%;
    height: 100%;
  }
</style>
