export interface FamilyEvent {
  title: string;
  start: string; // ISO date (all-day) or datetime
  end: string;
  all_day: boolean;
}

export interface Member {
  id: string;
  name: string;
  role: string | null;
  photo: string | null;
  events: FamilyEvent[];
  notes: string[];
}

export interface FamilyData {
  days: number;
  calendar_ok: boolean;
  members: Member[];
}

// One colour per person, in the order they're listed in config.yaml.
export const MEMBER_COLORS = ['#6aa8ff', '#4fd18b', '#ffb547', '#ff7a59', '#c58af9', '#5cc8ff', '#f2d16b', '#ff8fc4'];
