/*
 * Screen registry. To add a screen:
 *   1. Create src/screens/<name>/<Name>Screen.svelte. It receives `data`
 *      (the provider's payload, or null) and `options` (from config.yaml).
 *   2. Register it below. Set `provider` if it needs backend data.
 *   3. Add it to `rotation:` in config.yaml (and enable its provider there).
 */
import type { Component } from 'svelte';
import AircraftScreen from './aircraft/AircraftScreen.svelte';
import AthaanScreen from './athaan/AthaanScreen.svelte';
import AlarmScreen from './alarm/AlarmScreen.svelte';
import BirthdaysScreen from './birthdays/BirthdaysScreen.svelte';
import CalendarScreen from './calendar/CalendarScreen.svelte';
import CarScreen from './car/CarScreen.svelte';
import DoorbellScreen from './doorbell/DoorbellScreen.svelte';
import FamilyScreen from './family/FamilyScreen.svelte';
import FootballScreen from './football/FootballScreen.svelte';
import GoalScreen from './goal/GoalScreen.svelte';
import HomeScreen from './home/HomeScreen.svelte';
import HouseScreen from './house/HouseScreen.svelte';
import MusicScreen from './music/MusicScreen.svelte';
import InboxScreen from './inbox/InboxScreen.svelte';
import LoftScreen from './loft/LoftScreen.svelte';
import NewsScreen from './news/NewsScreen.svelte';
import PhotosScreen from './photos/PhotosScreen.svelte';
import PrayerScreen from './prayer/PrayerScreen.svelte';
import ShoppingScreen from './shopping/ShoppingScreen.svelte';
import TodayScreen from './today/TodayScreen.svelte';
import TravelScreen from './travel/TravelScreen.svelte';
import WeatherScreen from './weather/WeatherScreen.svelte';
import WorldClockScreen from './worldclock/WorldClockScreen.svelte';

export interface ScreenProps<T = any> {
  data: T | null;
  options: Record<string, any>;
}

export interface ScreenDef {
  title: string;
  component: Component<ScreenProps>;
  /**
   * Backend provider id whose data this screen renders. Omit for frontend-only
   * screens. With several ids, `data` is `{ [id]: data | null }` and the screen
   * is shown when any of them has data.
   */
  provider?: string | string[];
  /** Return false to skip the screen in rotation (e.g. no photos yet). */
  hasContent?: (data: any) => boolean;
  /** Used by touch (the kitchen tablet): a tap on it keeps it up for another minute. */
  interactive?: boolean;
}

export const screens: Record<string, ScreenDef> = {
  calendar: { title: 'Calendar', component: CalendarScreen, provider: 'calendar' },
  aircraft: {
    title: 'Aircraft overhead',
    component: AircraftScreen,
    provider: 'flights',
    hasContent: (d) => (d.planes ?? []).some((p: { km: number }) => p.km <= 10), // skipped when the sky's empty
  },
  prayer: { title: 'Prayer times', component: PrayerScreen, provider: 'prayer' },
  weather: { title: 'Weather', component: WeatherScreen, provider: 'weather' },
  news: { title: 'News', component: NewsScreen, provider: 'news' },
  football: {
    title: 'Football',
    component: FootballScreen,
    provider: 'football',
    // Only around match days: a game on, played in the last 2 days, or one in the next 5.
    hasContent: (d) => {
      const now = Date.now();
      const at = (m: any) => Date.parse(m.utc);
      return (
        (d.live ?? []).length > 0 ||
        (d.results ?? []).some((m: any) => now - at(m) < 2 * 86400e3) ||
        (d.fixtures ?? []).some((m: any) => at(m) - now < 5 * 86400e3)
      );
    },
  },
  photos: {
    title: 'Photos',
    component: PhotosScreen,
    provider: 'photos',
    hasContent: (d) => d.photos.length > 0,
  },
  worldclock: { title: 'World clock', component: WorldClockScreen },
  travel: { title: 'Travel', component: TravelScreen, provider: 'travel' },
  inbox: {
    title: 'To do',
    component: InboxScreen,
    provider: 'inbox',
    hasContent: (d) => d.items.length > 0,
  },
  home: { title: 'Home', component: HomeScreen, provider: ['hive', 'ring', 'octopus', 'heating', 'zigbee'] },
  house: {
    title: 'House',
    component: HouseScreen,
    provider: ['lights', 'tv', 'zigbee', 'hive', 'ring', 'blink', 'security', 'presence', 'ble', 'weather', 'heating', 'spotify', 'playstation', 'rain'],
  },
  music: {
    title: 'Music',
    component: MusicScreen,
    provider: 'spotify',
    hasContent: (d) => !!d.stats && (d.stats.top_tracks.length > 0 || d.stats.podcasts.length > 0 || d.stats.people.some((p: any) => p.top)),
  },
  family: { title: 'Family', component: FamilyScreen, provider: 'family' },
  today: { title: 'Today', component: TodayScreen, provider: 'today' },
  birthdays: {
    title: 'Birthdays',
    component: BirthdaysScreen,
    provider: 'birthdays',
    hasContent: (d) => d.members.some((m: { born: string | null; calendar_date: string | null }) => m.born || m.calendar_date),
  },
  shopping: {
    title: 'Shopping',
    component: ShoppingScreen,
    provider: 'shopping',
    hasContent: (d) => d.lists.some((l: { count: number }) => l.count > 0), // skipped while the list is empty
  },
  car: {
    title: 'The car',
    component: CarScreen,
    provider: 'trips',
    // Once there's been a trip (or it's being driven now)
    hasContent: (d) => !!d && (d.recent?.length > 0 || !!d.live),
  },
  loft: { title: 'Loft', component: LoftScreen, provider: 'loft', interactive: true },
  // Not in the rotation: shown as an interrupt when someone rings the doorbell.
  doorbell: { title: 'Doorbell', component: DoorbellScreen, provider: 'ring' },
  // Not in the rotation either: shown as an interrupt when Arsenal score (backend/providers/goals.py).
  goal: { title: 'Goal!', component: GoalScreen },
  // Nor this: the athaan's card for its 3 minutes at each prayer's start (backend/providers/speaker.py).
  athaan: { title: 'Athaan', component: AthaanScreen },
  // Nor this: the house alarm in away mode, flashing, until it's disarmed (backend/providers/security.py).
  alarm: { title: 'Alarm', component: AlarmScreen },
};
