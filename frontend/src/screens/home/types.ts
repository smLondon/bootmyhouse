export interface HeatingZone {
  id: string;
  name: string;
  current: number | null;
  target: number | null;
  mode: 'SCHEDULE' | 'MANUAL' | 'OFF' | 'BOOST' | null;
  boost_minutes: number | null;
  heating: boolean; // boiler firing for this zone
  online: boolean;
}

export interface HiveData {
  zones: HeatingZone[];
  hot_water: { mode: string | null; on: boolean; boost_minutes: number | null } | null;
}

/** The heating assistant (backend/providers/heating.py); the status line is written there. */
export interface HeatingData {
  mode: 'off' | 'watch' | 'auto';
  phase: 'normal' | 'setback' | 'preheat';
  status: string;
}

/** Zigbee sensors and plugs (backend/providers/zigbee.py). */
export interface Room {
  name: string;
  temperature: number | null;
  humidity: number | null;
  battery: number | null;
  at: number | null; // unix seconds, last reading
  stale: boolean; // no reading for a few hours (or ever)
}

export interface Cycle {
  start: number;
  end: number;
  minutes: number;
  kwh: number | null;
  pence: number | null;
}

export interface Appliance {
  name: string;
  state: 'idle' | 'running' | 'finished';
  since: number | null;
  power: number | null;
  kwh: number | null; // so far, while running
  last: Cycle | null;
  supplies: { tablets: number | null; low: boolean; due: ('salt' | 'rinse_aid')[] } | null; // a dishwasher's
}

export interface ZigbeeData {
  connected: boolean;
  rooms: Room[];
  appliances: Appliance[];
}

export interface RingImage {
  url: string;
  at: number; // unix seconds, when saved
  kind: 'ding' | 'motion' | 'snapshot';
}

export interface Doorbell {
  id: number;
  name: string;
  battery: number | null;
  image: RingImage | null;
  events: { kind: 'ding' | 'motion'; at: number; answered: boolean }[];
}

export interface RingData {
  doorbells: Doorbell[];
}

export interface EnergyDay {
  date: string; // YYYY-MM-DD, local
  kwh: number;
  cost: number | null; // pence inc. VAT and standing charge; null when the tariff can't be priced
  complete: boolean; // all the day's readings are in
}

export interface Fuel {
  fuel: 'electricity' | 'gas';
  tariff: string | null;
  unit_rate: number | null; // pence per kWh now
  standing_charge: number | null; // pence per day
  days: EnergyDay[];
}

export interface OctopusData {
  fuels: Fuel[];
}
