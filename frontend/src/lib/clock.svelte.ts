/** A single shared ticking clock. Read `clock.now` anywhere and it updates every second. */
class Clock {
  now = $state(new Date());

  constructor() {
    // Align ticks to the start of each second so every display changes together.
    const tick = () => {
      this.now = new Date();
      setTimeout(tick, 1000 - (Date.now() % 1000));
    };
    setTimeout(tick, 1000 - (Date.now() % 1000));
  }
}

export const clock = new Clock();

export const display = $state({ locale: 'en-GB', hour12: false });

export function formatTime(d: Date, opts: { tz?: string; seconds?: boolean } = {}) {
  return new Intl.DateTimeFormat(display.locale, {
    hour: '2-digit',
    minute: '2-digit',
    second: opts.seconds ? '2-digit' : undefined,
    hour12: display.hour12,
    timeZone: opts.tz,
  }).format(d);
}

/** Minutes since midnight in the local time zone. */
export function minutesOfDay(d: Date) {
  return d.getHours() * 60 + d.getMinutes();
}

/** "07:00-22:00" → true if d falls inside the window (handles windows past midnight). */
export function inWindow(d: Date, window: string) {
  const [a, b] = window.split('-').map((s) => {
    const [h, m] = s.trim().split(':').map(Number);
    return h * 60 + (m || 0);
  });
  const t = minutesOfDay(d);
  return a <= b ? t >= a && t < b : t >= a || t < b;
}

export function relativeAge(unixSeconds: number, now: Date) {
  const mins = Math.round((now.getTime() / 1000 - unixSeconds) / 60);
  if (mins < 1) return 'just now';
  if (mins < 60) return `${mins} min ago`;
  const h = Math.round(mins / 60);
  return h < 24 ? `${h}h ago` : `${Math.round(h / 24)}d ago`;
}
