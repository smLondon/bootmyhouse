export interface RotationEntry {
  screen: string;
  seconds?: number;
  hours?: string; // "07:00-22:00"
  title?: string; // footer label; defaults to the screen's title
  on_tap?: boolean; // not in the rotation: shown only when its name in the footer is tapped
  options?: Record<string, unknown>;
}

export interface DashboardConfig {
  location: { name?: string; timezone?: string };
  display: { locale?: string; hour12?: boolean; transition_ms?: number };
  rotation: RotationEntry[];
  night: NightConfig | null;
}

export interface NightConfig {
  dim?: string; // "21:30-23:00": lower brightness
  dim_brightness?: number; // 0-1
  dark?: string; // "23:00-06:00": screen off
  wake_before_fajr?: number; // minutes; 0 = stay dark
  wake_on_touch?: number; // seconds the screen stays on after a tap or key at night
}

export interface ProviderEntry<T = unknown> {
  id: string;
  data: T | null;
  updated_at: number | null; // unix seconds
  error: string | null;
}

export interface Interrupt {
  screen: string;
  seconds?: number;
  options?: Record<string, unknown>;
}
