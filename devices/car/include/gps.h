// A GPS module (a G28U7FTTL: u-blox 7, TTL serial) on the display's CN1 socket, read by src/gps.cpp
// in a small task of its own. Its TX goes to GPIO 27 (RX_PIN there); 3.3 V and GND from the same
// socket. Nothing is sent to it. What it gives goes into each trip (src/obd.cpp): the route, the
// distance by GPS, where it started and ended, the height; and the clock, when there's no internet.
#pragma once
#include <Arduino.h>

struct GpsNow {
  bool seen;             // its sentences are arriving (it's wired and talking)
  bool fix;              // a position, under 3 s old
  double lat, lon;       // degrees (the last fix, if fix is false)
  float kmh, alt, hdop;  // NAN: not known; hdop: how good the fix is (1 very good, over 5 poor)
  uint8_t sats;          // satellites in use
  uint32_t baud;         // the speed it's talking at (found by trying)
  unsigned long fixAt;   // millis() of that position (0: never)
  uint32_t good, bad;    // sentences read, and spoilt ones
  bool clockSet;         // the clock came from it this power-on
};

void gpsSetup();          // starts the task
void gpsCopy(GpsNow &to); // how things are now
String gpsJson();         // the same, for /gps (checking at home)
