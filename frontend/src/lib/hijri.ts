/**
 * Hijri (Umm al-Qura) date, formatted the same on every device.
 *
 * Browsers work out Islamic calendar dates correctly, but some (Chrome on
 * Android, the Fire tablet's Silk) ship trimmed locale data and label them
 * with Western month names and eras ("30 April 1448 BC"). So only the
 * numbers come from the browser, and the month names come from here.
 */

const MONTHS = [
  'Muharram',
  'Safar',
  'Rabi’ al-Awwal',
  'Rabi’ al-Thani',
  'Jumada al-Ula',
  'Jumada al-Akhirah',
  'Rajab',
  'Sha’ban',
  'Ramadan',
  'Shawwal',
  'Dhu al-Qa’dah',
  'Dhu al-Hijjah',
];

const numeric = (() => {
  try {
    return new Intl.DateTimeFormat('en-u-ca-islamic-umalqura-nu-latn', {
      day: 'numeric',
      month: 'numeric',
      year: 'numeric',
    });
  } catch {
    return null;
  }
})();

// Without formatToParts (Safari 10, iOS 10): one formatter per field, so each gives a single number.
const single: Partial<Record<'day' | 'month' | 'year', Intl.DateTimeFormat>> = {};
function singleField(type: 'day' | 'month' | 'year', d: Date): number {
  const fmt = (single[type] ??= new Intl.DateTimeFormat('en-u-ca-islamic-umalqura-nu-latn', { [type]: 'numeric' }));
  return Number(fmt.format(d).match(/\d+/)?.[0]);
}

export function hijriParts(d: Date): { day: number; month: number; year: number } | null {
  if (!numeric) return null;
  let get: (type: 'day' | 'month' | 'year') => number;
  if (typeof numeric.formatToParts === 'function') {
    const parts = numeric.formatToParts(d);
    get = (type) => Number(parts.find((p) => p.type === type)?.value);
  } else {
    get = (type) => singleField(type, d);
  }
  const day = get('day');
  const month = get('month');
  const year = get('year');
  // A browser with no Islamic calendar at all silently gives Gregorian numbers.
  if (!(day >= 1 && day <= 30 && month >= 1 && month <= 12 && year > 1300 && year < 1700)) return null;
  return { day, month, year };
}

/** "30 Rabi’ al-Thani 1448 AH", or null if this browser can't work it out. */
export function formatHijri(d: Date, withYear = true): string | null {
  const h = hijriParts(d);
  if (!h) return null;
  return `${h.day} ${MONTHS[h.month - 1]}${withYear ? ` ${h.year} AH` : ''}`;
}

/**
 * Ramadan by the Umm al-Qura calendar: { day } while it's Ramadan (its first day is 1), otherwise
 * { days } until 1 Ramadan and the date it falls on. The start in the UK depends on the moon being
 * seen, so it can be a day either way. Null if this browser can't work out Hijri dates.
 */
export function ramadan(now: Date): { day: number } | { days: number; starts: Date } | null {
  const today = hijriParts(now);
  if (!today) return null;
  if (today.month === 9) return { day: today.day };
  const d = new Date(now.getFullYear(), now.getMonth(), now.getDate(), 12); // midday: clear of clock changes
  for (let days = 1; days <= 400; days++) {
    d.setDate(d.getDate() + 1);
    const h = hijriParts(d);
    if (h && h.month === 9) return { days, starts: new Date(d) };
  }
  return null;
}
