export interface PrayerTime {
  id: 'fajr' | 'sunrise' | 'dhuhr' | 'asr' | 'maghrib' | 'isha';
  name: string;
  start: string; // "HH:MM", mosque local time
  jamaat: string | null;
  alt: { label: string; time: string } | null; // e.g. Hanafi Asr
}

export interface PrayerDay {
  date: string; // YYYY-MM-DD
  prayers: PrayerTime[];
}

export interface PrayerData {
  source: string;
  days: PrayerDay[];
  jumuah: string[];
  verses?: Verse[];
}

export interface PrayerEvent {
  prayer: PrayerTime;
  kind: 'start' | 'jamaat';
  at: Date;
}

export const ARABIC: Record<PrayerTime['id'], string> = {
  fajr: 'الفجر',
  sunrise: 'الشروق',
  dhuhr: 'الظهر',
  asr: 'العصر',
  maghrib: 'المغرب',
  isha: 'العشاء',
};

export function isoDate(d: Date) {
  const pad = (n: number) => String(n).padStart(2, '0');
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`;
}

export function at(date: string, hhmm: string) {
  const [y, m, d] = date.split('-').map(Number);
  const [h, mi] = hhmm.split(':').map(Number);
  return new Date(y, m - 1, d, h, mi);
}

/** The day's prayers, with Dhuhr shown as Jumu'ah on Fridays. */
export function prayersFor(day: PrayerDay, jumuah: string[]): PrayerTime[] {
  const friday = at(day.date, '12:00').getDay() === 5;
  if (!friday || !jumuah.length) return day.prayers;
  return day.prayers.map((p) => (p.id === 'dhuhr' ? { ...p, name: "Jumu'ah", jamaat: jumuah[0] } : p));
}

export function today(data: PrayerData, now: Date) {
  return data.days.find((d) => d.date === isoDate(now)) ?? null;
}

export function tomorrow(data: PrayerData, now: Date) {
  const t = new Date(now);
  t.setDate(t.getDate() + 1);
  return data.days.find((d) => d.date === isoDate(t)) ?? null;
}

/** Next prayer start or jamaat after `now`, looking into tomorrow if needed. */
export function nextEvent(data: PrayerData, now: Date): PrayerEvent | null {
  for (const day of [today(data, now), tomorrow(data, now)]) {
    if (!day) continue;
    for (const p of prayersFor(day, data.jumuah)) {
      const start = at(day.date, p.start);
      if (start > now) return { prayer: p, kind: 'start', at: start };
      if (p.jamaat) {
        const j = at(day.date, p.jamaat);
        if (j > now) return { prayer: p, kind: 'jamaat', at: j };
      }
    }
  }
  return null;
}

/** The prayer whose time we're currently in (sunrise ends Fajr), or null. */
export function currentId(day: PrayerDay, now: Date): PrayerTime['id'] | null {
  let current: PrayerTime['id'] | null = null;
  for (const p of day.prayers) {
    if (at(day.date, p.start) <= now) current = p.id;
  }
  return current === 'sunrise' ? null : current;
}

export function countdown(target: Date, now: Date) {
  const mins = Math.ceil((target.getTime() - now.getTime()) / 60_000);
  if (mins < 60) return `${mins} min`;
  const h = Math.floor(mins / 60);
  const m = mins % 60;
  return m ? `${h}h ${m}m` : `${h}h`;
}

export function eventLabel(e: PrayerEvent) {
  if (e.prayer.id === 'sunrise') return 'Sunrise';
  return e.kind === 'jamaat' ? `${e.prayer.name} jamaat` : `${e.prayer.name} begins`;
}

export interface Verse {
  ref: string; // "94:5–6"
  surah: string; // "Ash-Sharh"
  surah_ar: string;
  arabic: string;
  english: string;
  translation: string; // "Saheeh International"
}

// Verses come round in a shuffled order, each once before any repeats. Kept
// at module level so it carries on across visits to the screen.
let order: number[] = [];
let shown = 0;

/** The verse for this visit (`mode: 'visit'`), or one per day (`'daily'`). */
export function pickVerse(verses: Verse[], mode: string, now: Date): Verse | null {
  const n = verses.length;
  if (!n) return null;
  if (mode === 'daily') {
    const day = Math.floor((now.getTime() - now.getTimezoneOffset() * 60_000) / 86_400_000);
    return verses[(day * 37) % n]; // 37 steps through the list so neighbouring days differ
  }
  if (order.length !== n || shown >= n) {
    order = [...Array(n).keys()].sort(() => Math.random() - 0.5);
    shown = 0;
  }
  return verses[order[shown++]];
}
