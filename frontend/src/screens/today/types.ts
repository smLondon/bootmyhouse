export interface TodayMember {
  id: string;
  name: string;
  role: string | null;
  photo: string | null;
}

export interface TodayEvent {
  id: string; // E1, E2...
  title: string; // without the people's names ("Karate")
  full_title: string;
  people: string[]; // member ids
  location: string | null;
  calendar: string;
  all_day: boolean;
  start: string; // ISO date (all day) or datetime
  end: string;
  next_day: boolean; // the next morning, only for packing
  journey?: { duration_s: number; km: number; live: boolean; leave_by: string };
}

export interface Deadline {
  id: string; // D1...
  title: string;
  detail: string | null;
  from: string | null;
  category: string | null;
  due: string | null; // YYYY-MM-DD
  people: string[];
}

/** A parcel from the email digest. Times are local HH:MM. */
export interface Delivery {
  id: string;
  shop: string;
  courier: string | null;
  status: 'ordered' | 'dispatched' | 'out_for_delivery' | 'missed' | 'ready_to_collect';
  date: string | null; // YYYY-MM-DD
  from_time: string | null;
  to_time: string | null;
  collect_from: string | null;
}

export interface TodayData {
  day: string; // YYYY-MM-DD being planned
  is_tomorrow: boolean;
  members: TodayMember[];
  events: TodayEvent[];
  deadlines: Deadline[];
  today: { ref: string; text: string }[];
  dont_forget: { text: string; people: string[]; refs: string[] }[];
  clashes: { kind: 'overlap' | 'tight_journey' | 'missing_arrangement'; text: string | null; refs: string[] }[];
  deliveries?: Delivery[]; // missing in data cached before parcels were added
  source: 'gemini' | 'ollama' | 'facts';
  calendar_ok: boolean;
}
