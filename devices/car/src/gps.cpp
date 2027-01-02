// ============================================================================================
//  The GPS (include/gps.h)
//
//  The module sends lines of text (NMEA: $GPRMC, $GPGGA...) once a second at 9600 baud, usually;
//  if nothing readable arrives in 5 seconds the next speed is tried (9600, 38400, 115200, 4800),
//  in case it's been set to another. TinyGPSPlus reads them. A task of its own reads the port, so
//  nothing's lost while the screen or the Pi keep the main loop busy.
//
//  The clock: with no internet yet (no hotspot), the time comes from the satellites instead, once
//  there's a fix: trips then always know when they were.
// ============================================================================================

#include "gps.h"

#include <HardwareSerial.h>
#include <TinyGPSPlus.h>
#include <sys/time.h>
#include <time.h>

namespace {

const int RX_PIN = 27;  // the module's TX (CN1)
const uint32_t BAUDS[] = {9600, 38400, 115200, 4800};
const unsigned long TRY_MS = 5000;   // nothing readable this long: the next speed
const unsigned long FRESH_MS = 3000; // a position older than this isn't a fix any more

TinyGPSPlus parser;
HardwareSerial &port = Serial2;
portMUX_TYPE mux = portMUX_INITIALIZER_UNLOCKED;
GpsNow shared = {};
bool clockSet = false;

// Days since 1970 for a date (Howard Hinnant's days_from_civil): the time in UTC, whatever TZ says.
long daysFromCivil(int y, unsigned m, unsigned d) {
  y -= m <= 2;
  const int era = (y >= 0 ? y : y - 399) / 400;
  const unsigned yoe = (unsigned)(y - era * 400);
  const unsigned doy = (153 * (m > 2 ? m - 3 : m + 9) + 2) / 5 + d - 1;
  const unsigned doe = yoe * 365 + yoe / 4 - yoe / 100 + doy;
  return era * 146097L + (long)doe - 719468L;
}

void maybeSetClock() {
  if (time(nullptr) > 1700000000) return;  // the internet's already set it
  if (!parser.location.isValid() || parser.location.age() > 2000) return;  // a real fix: the date's the satellites'
  if (!parser.date.isValid() || !parser.time.isValid() || parser.time.age() > 1500) return;
  int y = parser.date.year();
  if (y < 2026 || y > 2099) return;
  time_t t = (time_t)daysFromCivil(y, parser.date.month(), parser.date.day()) * 86400 + parser.time.hour() * 3600 +
             parser.time.minute() * 60 + parser.time.second();
  struct timeval tv = {t + (time_t)(parser.time.age() / 1000), 0};
  settimeofday(&tv, nullptr);
  clockSet = true;
  Serial.printf("GPS: the clock's set from the satellites (%ld)\n", (long)t);
}

void gpsTask(void *) {
  int b = 0;
  port.setRxBufferSize(1024);
  port.begin(BAUDS[b], SERIAL_8N1, RX_PIN, -1);
  unsigned long switchedAt = millis(), goodAt = 0;
  uint32_t goodBefore = 0;
  for (;;) {
    while (port.available()) parser.encode(port.read());
    unsigned long now = millis();
    uint32_t good = parser.passedChecksum();
    if (good != goodBefore) goodBefore = good, goodAt = now;
    if (now - goodAt > TRY_MS && now - switchedAt > TRY_MS) {  // nothing readable: another speed
      b = (b + 1) % (sizeof BAUDS / sizeof BAUDS[0]);
      port.updateBaudRate(BAUDS[b]);
      switchedAt = now;
    }
    maybeSetClock();

    GpsNow g = {};
    g.seen = goodAt && now - goodAt < TRY_MS;
    g.baud = BAUDS[b];
    g.good = good;
    g.bad = parser.failedChecksum();
    g.clockSet = clockSet;
    g.sats = parser.satellites.isValid() ? parser.satellites.value() : 0;
    g.hdop = parser.hdop.isValid() ? parser.hdop.hdop() : NAN;
    g.kmh = g.alt = NAN;
    if (parser.location.isValid()) {
      g.lat = parser.location.lat();
      g.lon = parser.location.lng();
      g.fixAt = now - parser.location.age();
      g.fix = parser.location.age() < FRESH_MS;
      if (g.fix && parser.speed.isValid() && parser.speed.age() < FRESH_MS) g.kmh = parser.speed.kmph();
      if (g.fix && parser.altitude.isValid() && parser.altitude.age() < FRESH_MS) g.alt = parser.altitude.meters();
    }
    portENTER_CRITICAL(&mux);
    shared = g;
    portEXIT_CRITICAL(&mux);
    delay(100);  // ~100 bytes arrive meanwhile; the port holds 1 KB
  }
}

}  // namespace

void gpsSetup() { xTaskCreatePinnedToCore(gpsTask, "gps", 3072, nullptr, 1, nullptr, 1); }

void gpsCopy(GpsNow &to) {
  portENTER_CRITICAL(&mux);
  to = shared;
  portEXIT_CRITICAL(&mux);
}

String gpsJson() {
  GpsNow g;
  gpsCopy(g);
  char b[320];
  auto num = [](float v, int places) { return isnan(v) ? String("null") : String(v, places); };
  snprintf(b, sizeof b,
           "{\"seen\":%s,\"fix\":%s,\"sats\":%u,\"hdop\":%s,\"lat\":%.6f,\"lon\":%.6f,\"kmh\":%s,\"alt\":%s,\"fix_ago_s\":%ld,"
           "\"baud\":%u,\"good\":%u,\"bad\":%u,\"clock_from_gps\":%s}",
           g.seen ? "true" : "false", g.fix ? "true" : "false", g.sats, num(g.hdop, 1).c_str(), g.lat, g.lon, num(g.kmh, 1).c_str(),
           num(g.alt, 0).c_str(), g.fixAt ? (long)((millis() - g.fixAt) / 1000) : -1L, g.baud, g.good, g.bad, g.clockSet ? "true" : "false");
  return b;
}
