// ============================================================================================
//  The flight radar's settings. Change these, then build and upload again:
//      pio run -e ota -t upload        (from the devices/flightradar folder)
//  Colours are written as 0xRRGGBB, like on a web page: 0xFF0000 is red, 0x00FF00 green,
//  0x0000FF blue, 0xFFFFFF white, 0x000000 black. Try https://www.google.com/search?q=color+picker
// ============================================================================================
#pragma once

// --- The radar ---------------------------------------------------------------------------
#define START_RANGE_KM 20        // how far the radar sees when it starts: 5, 10, 20 or 40
#define SWEEP_SECONDS 4          // how long the green sweep line takes to go round once
#define SHOW_FLIGHT_NUMBERS true // the flight number next to each plane (true or false)
#define SHOW_TRAILS true         // a short line behind each plane, showing where it came from

#define RADAR_BACKGROUND 0x001A0A  // the radar's background: a very dark green
#define RADAR_RINGS 0x0F6B3A       // the distance rings and the cross
#define RADAR_SWEEP 0x3DFF8A       // the sweep line
#define HOME_COLOUR 0xFFFFFF       // our house, in the middle

// --- Plane colours, by how high they are ----------------------------------------------------
#define LOW_FEET 3000      // below this: low (just taking off, landing, or a small plane)
#define HIGH_FEET 20000    // above this: high (flying past, on the way somewhere far)
#define LOW_COLOUR 0xFF8C1A   // orange
#define MIDDLE_COLOUR 0xFFE14D  // yellow
#define HIGH_COLOUR 0x4DD2FF  // light blue
#define HELICOPTER_COLOUR 0xFF5CCB  // pink, whatever its height
#define CHOSEN_COLOUR 0xFFFFFF    // the plane you tapped

// --- Bedtime: the screen goes dark between these times (a tap wakes it for a minute) -------
#define SCREEN_OFF_HOUR 20  // 8 pm
#define SCREEN_ON_HOUR 7    // 7 am
#define BRIGHTNESS 200      // 0 (off) to 255 (brightest)
