/*
 * The house, from the estate agent's floor plan, in metres.
 * x runs left to right across the house as seen from the street, y from the back
 * (the garden) to the front (the street). Each room is a polygon on its floor.
 *
 * Which devices are in which room is set here too (`devices`), by their names
 * in config.yaml / the apps.
 */

export type Pt = [number, number];

export interface Room {
  id: string;
  label: string;
  floor: 0 | 1;
  poly: Pt[];
  kind?: 'garden' | 'hall' | 'bath';
  /** Where its card goes, if not the middle. */
  anchor?: Pt;
  /** A long narrow room: its lines side by side. */
  row?: boolean;
}

const rect = (x0: number, y0: number, x1: number, y1: number): Pt[] => [
  [x0, y0],
  [x1, y0],
  [x1, y1],
  [x0, y1],
];

export const WIDTH = 5.52; // across the house

export const rooms: Room[] = [
  // Ground floor
  { id: 'garden', label: 'Garden', floor: 0, kind: 'garden', poly: [[0, -2.3], [WIDTH, -2.3], [WIDTH, 0], [1.76, 0], [1.76, 5.05], [0, 5.05]], anchor: [0.88, 2.5] } /* in the side return */,
  { id: 'dining', label: 'Dining Room', floor: 0, poly: rect(1.76, 0, WIDTH, 5.05) },
  { id: 'kitchen', label: 'Kitchen', floor: 0, poly: rect(0, 5.05, 3.4, 8.76) },
  {
    id: 'hall',
    label: 'Hall',
    floor: 0,
    kind: 'hall',
    poly: [[3.4, 5.05], [WIDTH, 5.05], [WIDTH, 13.4], [4.09, 13.4], [4.09, 8.76], [3.4, 8.76]],
    anchor: [4.8, 9.2], // along the strip by the front door
    row: true,
  },
  { id: 'living', label: 'Living Room', floor: 0, poly: [[0, 8.76], [4.09, 8.76], [4.09, 12.3], [3.0, 13.4], [0, 13.4]] },
  // First floor
  { id: 'girls', label: "Girl's Room", floor: 1, poly: rect(1.81, 0, WIDTH, 3.0) },
  { id: 'bath', label: 'Bathroom', floor: 1, kind: 'bath', poly: rect(1.81, 3.0, 3.62, 5.05) },
  { id: 'landing', label: 'Landing', floor: 1, kind: 'hall', poly: rect(3.62, 3.0, WIDTH, 8.76) },
  { id: 'office', label: 'Office', floor: 1, poly: rect(0, 5.05, 3.62, 8.76) },
  { id: 'master', label: 'Master Bedroom', floor: 1, poly: rect(0, 8.76, WIDTH, 12.4) },
];

/** Devices by room: names as the providers report them. */
export const devices = {
  lights: { 'Living Room': 'living', Kitchen: 'kitchen', 'Dining Room': 'dining', Office: 'office', 'Master Bedroom': 'master' } as Record<string, string>,
  sensors: { 'Dining Room': 'dining', "Girl's Room": 'girls', Bathroom: 'bath', Office: 'office' } as Record<string, string>, // Zigbee temperature
  appliances: { Dishwasher: 'kitchen', 'Washing machine': 'kitchen' } as Record<string, string>,
  tv: { lg: 'dining', chromecast: 'office' } as Record<string, string>, // by kind
  consoles: { 'PS5-269': 'office' } as Record<string, string>, // PlayStation, by its name
  thermostat: 'hall', // the Hive thermostat
  cameras: { Hall: 'hall' } as Record<string, string>, // Blink
  doorbell: 'hall', // the Ring doorbell, at the front door
};

// --- the drawing: a bird's-eye view, the street on the left and the garden on the right ---
// (the plan turned a quarter, so the hall side is at the bottom; a rotation, so nothing's mirrored)

/** Plan point to the drawing's x, y. */
export function project(x: number, y: number): Pt {
  return [-y, x];
}

export function centroid(poly: Pt[]): Pt {
  let a = 0;
  let cx = 0;
  let cy = 0;
  for (let i = 0; i < poly.length; i++) {
    const [x0, y0] = poly[i];
    const [x1, y1] = poly[(i + 1) % poly.length];
    const f = x0 * y1 - x1 * y0;
    a += f;
    cx += (x0 + x1) * f;
    cy += (y0 + y1) * f;
  }
  return [cx / (3 * a), cy / (3 * a)];
}
