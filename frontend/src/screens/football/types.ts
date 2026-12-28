export interface Team {
  name: string;
  tla: string | null;
  crest: string | null;
}

export interface Match {
  id: number;
  comp: string;
  utc: string;
  status: string;
  minute: number | null;
  home: Team;
  away: Team;
  score: { home: number | null; away: number | null };
}

export interface FootballData {
  competitions: Record<string, { name: string; emblem: string | null }>;
  favourites: string[];
  live: Match[];
  results: Match[];
  fixtures: Match[];
  table: {
    comp: string;
    rows: { pos: number; team: Team; played: number; gd: number; points: number }[];
  } | null;
}
