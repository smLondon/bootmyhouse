export interface WeatherData {
  units: { temp: string; wind: string };
  current: { temp: number; feels_like: number; code: number; is_day: boolean; wind: number; humidity: number };
  today: { sunrise: string; sunset: string; uv: number };
  hourly: { time: string; temp: number; pop: number; code: number; is_day: boolean }[];
  daily: { date: string; code: number; high: number; low: number; pop: number }[];
}
