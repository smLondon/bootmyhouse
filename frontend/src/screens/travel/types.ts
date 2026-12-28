export interface LineStatus {
  id: string;
  name: string;
  status: string; // TfL wording, e.g. "Minor Delays"
  level: 'good' | 'minor' | 'severe' | 'closed';
  reason: string | null;
}

export interface Departure {
  due: string; // "08:12"
  expected: string; // "On time" | "Delayed" | "Cancelled" | "08:26"
  destination: string;
  via: string | null;
  platform: string | null;
  operator: string | null;
  cancelled: boolean;
  reason: string | null;
  stops: string[];
}

export interface Trip {
  title: string;
  calendar: string | null;
  start: string; // ISO
  location: string;
  duration_s?: number;
  typical_s?: number | null;
  km?: number;
  via?: string | null;
  live?: boolean; // live traffic (trip within 3 h) vs predicted
  leave_by?: string; // ISO
}

export interface RoadNews {
  severity: string;
  closure: boolean;
  road: string;
  summary: string;
  update: string | null;
  on_route_to: string[];
}

/** Live arrivals at a local bus stop (TfL), by route: the next few, in minutes. */
export interface BusStop {
  letter: string; // "FZ": on the stop's flag
  name: string; // "Church Street"
  towards: string | null; // "Archway or Highgate"
  routes: { route: string; destination: string; at: number[] }[]; // at: when each is due (unix seconds)
}

export interface TravelData {
  tube: LineStatus[];
  buses?: BusStop[] | null; // null: TfL not answering; absent: no stops set
  rail: { station: string; lines: LineStatus[]; departures: Departure[] | null; messages: string[] } | null;
  trips: Trip[];
  road_news: RoadNews[];
}

/** TfL line colours, for the small swatch beside each line name. */
export const LINE_COLORS: Record<string, string> = {
  bakerloo: '#B36305',
  central: '#E32017',
  circle: '#FFD300',
  district: '#00782A',
  'hammersmith-city': '#F3A9BB',
  jubilee: '#A0A5A9',
  metropolitan: '#9B0056',
  northern: '#000000',
  piccadilly: '#003688',
  victoria: '#0098D4',
  'waterloo-city': '#95CDBA',
  elizabeth: '#6950A1',
  thameslink: '#E9438D',
  'great-northern': '#4A1D5D',
};
