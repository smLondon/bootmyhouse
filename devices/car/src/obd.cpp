// ============================================================================================
//  The car, through its OBD port
//
//  An ELM327-type adapter (a Veepeak OBDCheck BLE) sits in the car's diagnostic port and speaks
//  Bluetooth LE. This finds it (by name, or by the serial-port service these adapters offer),
//  connects, and talks to it the way any OBD app does: text commands ending in a carriage return
//  ("010C" = engine revs), answers in hex ending with a ">" prompt. It all runs in a task of its
//  own, so the screen never waits on the car.
//
//  What it reads, when the car has it (the car says which it supports, PIDs 00/20/40/60...):
//    every turn   speed (0D), revs (0C), and the engine's fuel rate (5E, or 9D) if it gives one
//    in turn      coolant (05), fuel level (2F), boost (manifold 0B less outside pressure 33),
//                 outside (46), oil (5C), intake (0F), load (04), the battery (the adapter's ATRV)
//    each 60 s    the engine light (0101), and the engine's standard fault codes: stored (03),
//                 pending (07) and permanent (0A)
//    in turn      every other control unit's own fault codes (UDS 19 02, one unit every few
//                 seconds), as a garage's tool reads them: the 4WD, ABS, gearbox, body... The
//                 engine's standard list only has what affects emissions, so a 4WD fault, say,
//                 is never in it. The units are found once (at a standstill, about half a minute:
//                 each CAN address asked "are you there?", UDS 3E), and kept in flash.
//    once         the VIN (0902), and the protocol (ATDPN)
//  It never clears codes or sends anything but readings and "are you there?".
//
//  A trip starts when the engine starts (revs over 300), and ends when it's been off for 3
//  minutes (stop-start at the lights is just a pause), or the car stops answering for 3 minutes.
//  It adds up the distance (speed over time), the time idling, the top speed, hard braking and
//  pulling away, the fuel (from the fuel rate, when there is one), the coolant's highest, the
//  battery's lowest and highest, and the speed and revs every 10 seconds for a graph. Every 30
//  seconds it's saved to flash (/trip.json), so when the power goes with the ignition, the trip's
//  safe: at the next start it's finished as it was. Finished trips wait in /q/ until the Pi says
//  it has them (src/main.cpp sends one with each ask). A fault code that turns up during a trip is
//  noted in it with when and how fast.
//
//  With the GPS (src/gps.cpp) the trip also has its route: at each speed sample, the step from the
//  last position, in 1/10000 degree (about 11 m north-south, 7 m east-west here), so two hours fit
//  in under 3 KB; the distance by GPS, where it started and ended, and the lowest and highest.
//
//  The clock: the time comes from the internet (the home Wi-Fi or a hotspot), and is lost with
//  the power. So the last time it knew is kept in flash (every 5 minutes), and a trip that never
//  knew the time says "after" that, for the Pi to place it.
//
//  Practice mode (/obd?sim=1 on the car display at home) makes up a drive instead, to see the
//  gauges; its trips are marked as practice and the Pi doesn't keep them.
// ============================================================================================

#include "obd.h"

#include "gps.h"

#include <LittleFS.h>
#include <NimBLEDevice.h>
#include <Preferences.h>
#include <WiFi.h>
#include <freertos/stream_buffer.h>
#include <time.h>

ObdNow obd;
TripNow trip;

namespace {

const unsigned long TRIP_END_MS = 180000;   // engine off (or no answer) this long: the trip's over
const unsigned long SAVE_EVERY_MS = 30000;  // the trip so far, to flash
const int SAMPLE_EVERY_S = 10;              // speed and revs for the graph
const int SAMPLES_MAX = 720;                // two hours at 10 s; then every 20 s, and so on
const int QUEUE_MAX = 12;                   // finished trips kept for the Pi (the flash holds ~15)
const float MIN_KM = 0.05;                  // shorter than this (and under 2 minutes): not a trip
const char *TRIP_FILE = "/trip.json";

SemaphoreHandle_t lock;  // around the strings and the trip's numbers, read by the other task
StreamBufferHandle_t rx;
NimBLEClient *client = nullptr;
NimBLERemoteCharacteristic *txChar = nullptr;
bool txWithResponse = false;
Preferences prefs;
uint32_t bootId = 0;
uint8_t sup[32];  // the PIDs the car supports (bit 7 of byte 0 = PID 01)
int protocolNo = 0;
enum FuelHow { F_NONE, F_RATE, F_RATE9D, F_AIRFLOW };
FuelHow fuelHow = F_NONE;
bool petrol = false;  // from PID 51 (fuel type), or the Pi (config.yaml); unknown counts as diesel (no airflow guess)
bool petrolSaid = false;  // the car itself said (PID 51)
volatile int fuelFromPi = -1;  // 1 petrol, 0 diesel, -1 not said
float baroKpa = 101;
float restVolts = NAN;
unsigned long restVoltsAt = 0;
time_t clockBefore = 0;          // the last time known before this power-on (from flash)
unsigned long clockSavedAt = 0;
volatile bool scanWanted = false;
int unitNext = 0, unitsRead = 0;  // reading the units in turn
bool engineListRead = false;
unsigned long modulesChangedAt = 1;

// The trip being added up (TripNow is its public face)
struct TripWork {
  time_t startAt;
  unsigned long startMs, lastMs, offSinceMs, savedAt, lastSampleMs, lastHarshMs;
  float km, fuelL, maxKmh, coolantMax, voltsMin, voltsMax, restVolts, fuelStart, fuelEnd, lastKmh;
  uint32_t idleMs;
  uint16_t brakes, accel;
  uint8_t kmh[SAMPLES_MAX], rpm[SAMPLES_MAX];  // rpm / 40
  int samples, every;
  bool haveFuel;
  time_t after;  // no clock at the start: the last time known before (0: none)
  struct Event { char code[10]; uint16_t module; uint32_t at; uint8_t kmh; } events[8];  // codes that turned up
  int eventCount;
  // The route (the GPS): each sample's step from the one before that had a position (NO_POS: none)
  int16_t dlat[SAMPLES_MAX], dlon[SAMPLES_MAX];
  bool havePos;
  int32_t baseLat, baseLon, lastLat, lastLon;  // 1/10000 degree: the first position, and the last sampled
  double startLat, startLon, endLat, endLon, prevLat, prevLon;  // prev: the last counted for the distance
  unsigned long prevFixAt;
  float gpsKm, gpsMaxKmh, altMin, altMax;
  uint16_t fixSamples;
} work;
const int16_t NO_POS = INT16_MIN;

volatile bool simOn = false;
unsigned long simStart = 0;

String cmdIn, cmdOut;
volatile bool cmdWaiting = false, cmdDone = false;

void setStatus(const char *s) {
  xSemaphoreTake(lock, portMAX_DELAY);
  strlcpy(obd.status, s, sizeof obd.status);
  xSemaphoreGive(lock);
}

bool supported(int pid) {
  if (pid <= 0 || pid > 255) return false;
  return sup[(pid - 1) / 8] & (0x80 >> ((pid - 1) % 8));
}

void forgetCar() {
  obd.carAwake = obd.engine = false;
  obd.kmh = obd.rpm = obd.coolant = obd.fuelPct = obd.boostBar = obd.ambient = obd.intake = obd.load = obd.oilTemp = NAN;
  obd.fuelRateLh = NAN;
}

// ---- Talking to the adapter -----------------------------------------------------------------

void onNotify(NimBLERemoteCharacteristic *, uint8_t *data, size_t len, bool) {
  xStreamBufferSend(rx, data, len, 0);
}

// A command and its answer (up to the ">" prompt), in capitals without spaces, lines split by '\r'.
// "" if no answer in time.
String ask(const String &cmd, unsigned long waitMs) {
  if (!client || !client->isConnected() || !txChar) return "";
  char b[64];
  while (xStreamBufferReceive(rx, b, sizeof b, 0) > 0) {
  }
  String c = cmd + "\r";
  if (!txChar->writeValue((const uint8_t *)c.c_str(), c.length(), txWithResponse)) return "";
  String out;
  unsigned long t0 = millis();
  while (millis() - t0 < waitMs) {
    size_t n = xStreamBufferReceive(rx, b, sizeof b, pdMS_TO_TICKS(20));
    for (size_t i = 0; i < n; i++) {
      char ch = b[i];
      if (ch == '>') {
        out.trim();
        return out;
      }
      if (ch == '\n') ch = '\r';
      if (ch == ' ' || ch == 0) continue;
      out += (char)toupper(ch);
    }
  }
  // No prompt in time: the adapter may still be busy with it (a long answer, a slow unit). A
  // character stops it ("STOPPED", then ">"); wait for that prompt, so the next command isn't sent
  // while it's busy (it would be cut short or lost, and the answers would get out of step). A
  // space, not a return: a lone return repeats the last command, and spaces in commands are ignored.
  txChar->writeValue((const uint8_t *)" ", 1, txWithResponse);
  t0 = millis();
  while (millis() - t0 < 1500) {
    size_t n = xStreamBufferReceive(rx, b, sizeof b, pdMS_TO_TICKS(20));
    if (memchr(b, '>', n)) break;
  }
  return "";
}

// A setting for the adapter ("ATSH7DF"...): true if it said OK.
bool setting(const char *cmd) { return ask(cmd, 1000).indexOf("OK") >= 0; }

bool failed(const String &r) {
  return !r.length() || r.indexOf("NODATA") >= 0 || r.indexOf("UNABLE") >= 0 || r.indexOf("ERROR") >= 0 ||
         r.indexOf("STOPPED") >= 0 || r == "?" || r.indexOf("BUSINIT") >= 0;
}

int hexByte(const String &s, int at) {
  if (at + 2 > (int)s.length()) return -1;
  char h[3] = {s[at], s[at + 1], 0};
  char *end;
  long v = strtol(h, &end, 16);
  return *end ? -1 : (int)v;
}

// The data bytes answering mode 01 PID `pid` (the first control unit to answer). How many.
int dataFor(const String &r, int pid, uint8_t *out, int max) {
  char head[5];
  snprintf(head, sizeof head, "41%02X", pid);
  int from = 0;
  while (from < (int)r.length()) {
    int end = r.indexOf('\r', from);
    if (end < 0) end = r.length();
    String line = r.substring(from, end);
    from = end + 1;
    if (line.length() > 2 && line[1] == ':') line = line.substring(2);  // a CAN frame's number
    int at = line.indexOf(head);
    if (at < 0) continue;
    int n = 0;
    for (int i = at + 4; i + 1 < (int)line.length() && n < max; i += 2) {
      int v = hexByte(line, i);
      if (v < 0) break;
      out[n++] = v;
    }
    return n;
  }
  return 0;
}

// A "which PIDs" bitmap (0100, 0120...), every answering unit's put together (the engine and the
// gearbox can answer in either order, and the car's signature mustn't change with it). How many.
int bitmapFor(const String &r, int pid, uint8_t *out) {
  char head[5];
  snprintf(head, sizeof head, "41%02X", pid);
  int got = 0, from = 0;
  memset(out, 0, 4);
  while (from < (int)r.length()) {
    int end = r.indexOf('\r', from);
    if (end < 0) end = r.length();
    String line = r.substring(from, end);
    from = end + 1;
    int at = line.indexOf(head);
    if (at < 0) continue;
    for (int i = 0; i < 4; i++) {
      int v = hexByte(line, at + 4 + 2 * i);
      if (v < 0) break;
      out[i] |= v;
      got = max(got, i + 1);
    }
  }
  return got;
}

// A long (multi-frame, CAN) answer as one run of hex: the byte count and frame numbers taken out.
// A long answer's frames, joined. `whole` (if asked): false if a frame went missing (the numbers
// 0:, 1:... skip one), fewer bytes came than the count said, or the adapter said it couldn't keep
// up. Joined anyway, a missing frame (7 bytes) puts everything after it a byte out of step, and
// the codes read from it are nonsense (P1509-41, C1509-41, B1509-41... from the same unit).
String joined(const String &r, bool &framed, bool *whole = nullptr) {
  String s;
  framed = false;
  int want = -1, got = 0, next = 0;
  bool ok = true;
  int from = 0;
  while (from < (int)r.length()) {
    int end = r.indexOf('\r', from);
    if (end < 0) end = r.length();
    String line = r.substring(from, end);
    from = end + 1;
    if (line.indexOf("ERROR") >= 0 || line.indexOf("BUFFER") >= 0 || line.startsWith("<")) ok = false;
    if (line.length() == 3 && !line.startsWith("4")) {  // "014": how many bytes follow
      want = strtol(line.c_str(), nullptr, 16);  // a new answer (after a "wait", say): count afresh
      got = next = 0;
      ok = true;
      continue;
    }
    if (line.length() > 2 && line[1] == ':') {
      framed = true;
      int idx = strtol(line.substring(0, 1).c_str(), nullptr, 16);
      if (idx != next) ok = false;
      next = (idx + 1) & 15;
      line = line.substring(2);
      got += line.length() / 2;
    }
    s += line;
  }
  if (framed && want >= 0 && got < want) ok = false;
  if (whole) *whole = ok;
  return s;
}

String codeFrom(int a, int b) {
  char c[6];
  snprintf(c, sizeof c, "%c%d%X%X%X", "PCBU"[a >> 6], (a >> 4) & 3, a & 15, b >> 4, b & 15);
  return String(c);
}

// ---- Fault codes -----------------------------------------------------------------------------

// One control unit's codes now (module 0: the engine's standard list), in place of what it had.
// A code new since every unit was read once, during a trip, goes in the trip with when.
void setFaults(uint16_t module, const String *codes, const uint8_t *kinds, int n) {
  xSemaphoreTake(lock, portMAX_DELAY);
  ObdNow::Fault keep[24];
  int k = 0;
  for (int i = 0; i < obd.codeCount; i++)
    if (obd.codes[i].module != module) keep[k++] = obd.codes[i];
  for (int i = 0; i < n && k < 24; i++) {
    int same = -1;
    for (int j = 0; j < k; j++)
      if (keep[j].module == module && codes[i] == keep[j].code) same = j;
    if (same >= 0) {
      keep[same].kind |= kinds[i];
      continue;
    }
    bool before = false;
    for (int j = 0; j < obd.codeCount; j++)
      if (obd.codes[j].module == module && codes[i] == obd.codes[j].code) before = true;
    if (!before && obd.faultsFull && trip.active && work.eventCount < 8) {
      TripWork::Event &e = work.events[work.eventCount++];
      strlcpy(e.code, codes[i].c_str(), sizeof e.code);
      e.module = module;
      e.at = (millis() - work.startMs) / 1000;
      e.kmh = isnan(obd.kmh) ? 0 : obd.kmh;
      Serial.printf("OBD: new fault %s (%03X) %u s into the trip\n", e.code, module, e.at);
    }
    strlcpy(keep[k].code, codes[i].c_str(), sizeof keep[k].code);
    keep[k].module = module;
    keep[k].kind = kinds[i];
    k++;
  }
  memcpy(obd.codes, keep, sizeof keep[0] * k);
  obd.codeCount = k;
  xSemaphoreGive(lock);
}

// The engine's standard list, one mode: 03 stored, 07 pending, 0A permanent. False: no answer.
bool readModeCodes(const char *mode, uint8_t kind, String *found, uint8_t *kinds, int &n, int max) {
  String r = ask(mode, 3000);
  if (failed(r)) return r.indexOf("NODATA") >= 0;  // NO DATA: none of that kind
  char head[3] = {'4', mode[1], 0};
  auto add = [&](int a, int b) {
    if (!(a || b) || n >= max) return;
    String c = codeFrom(a, b);
    for (int i = 0; i < n; i++)
      if (found[i] == c) return (void)(kinds[i] |= kind);
    found[n] = c;
    kinds[n++] = kind;
  };
  bool can = protocolNo >= 6;
  if (r.indexOf(':') >= 0) {  // one long answer over several CAN frames
    bool framed, whole;
    String s = joined(r, framed, &whole);
    if (!whole) {  // a frame went missing: nothing from it (false: as if no answer, so kept as was)
      Serial.printf("OBD: %s came with a frame missing: not read\n", mode);
      return false;
    }
    int at = s.indexOf(head);
    if (at < 0) return true;
    for (int i = at + 4; i + 3 < (int)s.length(); i += 4) {
      int a = hexByte(s, i), b = hexByte(s, i + 2);
      if (a < 0 || b < 0) break;
      add(a, b);
    }
    return true;
  }
  int from = 0;  // a line from each unit that answered (the engine, the gearbox...)
  while (from < (int)r.length()) {
    int end = r.indexOf('\r', from);
    if (end < 0) end = r.length();
    String line = r.substring(from, end);
    from = end + 1;
    if (!line.startsWith(head)) continue;
    for (int i = can ? 4 : 2; i + 3 < (int)line.length(); i += 4) {  // CAN: after the count
      int a = hexByte(line, i), b = hexByte(line, i + 2);
      if (a < 0 || b < 0) break;
      add(a, b);
    }
  }
  return true;
}

void readEngineCodes() {
  String found[16];
  uint8_t kinds[16];
  int n = 0;
  bool ok = readModeCodes("03", FAULT_STORED, found, kinds, n, 16);
  ok = readModeCodes("07", FAULT_PENDING, found, kinds, n, 16) && ok;
  readModeCodes("0A", FAULT_PERMANENT, found, kinds, n, 16);  // not on older cars
  if (ok) {
    setFaults(0, found, kinds, n);
    engineListRead = true;
  }
}

// The other control units (UDS over CAN, 11-bit addresses: a unit at 0x760 answers from 0x768).
bool canUnits() { return protocolNo == 6 || protocolNo == 8; }

void talkTo(uint16_t id, bool longAnswers) {
  char c[16];
  snprintf(c, sizeof c, "ATSH%03X", id);
  ask(c, 1000);
  snprintf(c, sizeof c, "ATCRA%03X", id + 8);  // only its answers
  ask(c, 1000);
  if (!longAnswers) return;
  snprintf(c, sizeof c, "ATFCSH%03X", id);  // a long answer's "go on" goes to it
  ask(c, 1000);
  ask("ATFCSM1", 1000);
}

void unitsBegin(const char *wait) {
  ask("ATAT0", 1000);
  ask(wait, 1000);  // how long to wait for an answer
  ask("ATFCSD300000", 1000);
}

// Back to asking the engine (7DF: every unit that does OBD), each setting checked. If one won't
// take (twice), the adapter's left talking to one unit and deaf to the engine: it's reset.
bool adapterStuck = false;
void unitsEnd() {
  for (const char *c : {"ATSH7DF", "ATCRA", "ATFCSM0", "ATST32", "ATAT1"})
    if (!setting(c) && !setting(c)) {
      Serial.printf("OBD: the adapter didn't take %s: resetting it\n", c);
      adapterStuck = true;
      return;
    }
}

// A unit's name, as it gives it (F197 its system name, else its part numbers). "" if none.
String unitName(uint16_t id) {
  for (const char *did : {"F197", "F187", "F188"}) {
    String r = ask(String("22") + did, 1500);
    bool framed;
    String s = joined(r, framed);
    int at = s.indexOf(String("62") + did);
    if (at < 0) continue;
    String name;
    for (int i = at + 6; i + 1 < (int)s.length() && name.length() < 19; i += 2) {
      int v = hexByte(s, i);
      if (v >= 32 && v < 127) name += (char)v;
    }
    name.trim();
    if (name.length() >= 2) return name;
  }
  return "";
}

String carKey() { return obd.vin[0] ? String(obd.vin) : String("sig:") + obd.sig; }  // which car the units are of

void saveUnits() {
  String ids, names;
  for (int i = 0; i < obd.moduleCount; i++) {
    char h[5];
    snprintf(h, sizeof h, "%03X", obd.modules[i]);
    ids += String(i ? "," : "") + h;
    names += String(i ? "|" : "") + obd.moduleNames[i];
  }
  prefs.putString("units", ids.length() ? ids : "none");
  prefs.putString("unitn", names);
  prefs.putString("unitvin", carKey());
}

void loadUnits() {
  obd.moduleCount = 0;
  if (prefs.getString("unitvin", "") != carKey()) return;  // another car: find them again
  String ids = prefs.getString("units", ""), names = prefs.getString("unitn", "");
  if (!ids.length()) return;
  xSemaphoreTake(lock, portMAX_DELAY);
  obd.moduleCount = 0;
  int from = 0, nfrom = 0;
  while (ids != "none" && from < (int)ids.length() && obd.moduleCount < 24) {
    int end = ids.indexOf(',', from);
    if (end < 0) end = ids.length();
    int nend = names.indexOf('|', nfrom);
    if (nend < 0) nend = names.length();
    int i = obd.moduleCount++;
    obd.modules[i] = strtol(ids.substring(from, end).c_str(), nullptr, 16);
    strlcpy(obd.moduleNames[i], names.substring(nfrom, nend).c_str(), sizeof obd.moduleNames[i]);
    from = end + 1;
    nfrom = min((int)names.length(), nend + 1);
  }
  xSemaphoreGive(lock);
  modulesChangedAt = millis() | 1;
}

bool unitsKnown() { return prefs.getString("unitvin", "") == carKey() && prefs.getString("units", "").length(); }

// Every 11-bit address a unit could be at (0x700-0x7F7; it answers from 8 up), asked "are you
// there?" (UDS 3E, tester present). About half a minute; only at a standstill.
void findUnits() {
  setStatus("Finding the car's control units");
  Serial.println("OBD: finding the car's control units");
  unitsBegin("ATST10");  // 64 ms each
  uint16_t found[24];
  int n = 0;
  for (uint16_t id = 0x700; id <= 0x7F7 && n < 24; id++) {
    if ((id & 0xF) >= 8 || id == 0x7D7) continue;  // 7D7 would answer from 7DF, everyone's address
    talkTo(id, false);
    String r = ask("3E00", 800);
    if (r.indexOf("7E00") >= 0 || r.indexOf("7F3E") >= 0) found[n++] = id;
  }
  ask("ATST64", 1000);  // 400 ms, for the names
  xSemaphoreTake(lock, portMAX_DELAY);
  obd.moduleCount = 0;
  xSemaphoreGive(lock);
  for (int i = 0; i < n; i++) {
    talkTo(found[i], true);
    String name = unitName(found[i]);
    xSemaphoreTake(lock, portMAX_DELAY);
    obd.modules[i] = found[i];
    strlcpy(obd.moduleNames[i], name.c_str(), sizeof obd.moduleNames[i]);
    obd.moduleCount = i + 1;
    xSemaphoreGive(lock);
    Serial.printf("OBD: control unit %03X %s\n", found[i], name.c_str());
  }
  unitsEnd();
  saveUnits();
  unitNext = unitsRead = 0;
  modulesChangedAt = millis() | 1;
  setStatus("Talking to the car");
}

// One unit's codes (UDS 19 02 FF: every code with its status). The unit's fault type stays on
// ("C1A00-64"), as a garage's tool shows it. Kept: failing now, pending, or confirmed.
void readUnit(uint16_t id) {
  unitsBegin("ATSTFF");  // about a second: some units say "wait" (7F 19 78) before answering
  talkTo(id, true);
  String r = ask("1902FF", 4000);
  unitsEnd();
  bool framed, whole;
  String s = joined(r, framed, &whole);
  if (!whole) {  // a frame went missing: keep what it had, and try again next time round
    Serial.printf("OBD: unit %03X's codes came with a frame missing: not read\n", id);
    return;
  }
  int at = s.indexOf("5902");
  if (at < 0) {
    if (s.indexOf("7F19") >= 0) setFaults(id, nullptr, nullptr, 0);  // it won't say: none to show
    return;  // no answer (asleep?): keep what it had
  }
  String codes[24];
  uint8_t kinds[24];
  int n = 0;
  for (int i = at + 6; i + 7 < (int)s.length() && n < 24; i += 8) {  // after 59 02 and its mask
    int a = hexByte(s, i), b = hexByte(s, i + 2), c = hexByte(s, i + 4), st = hexByte(s, i + 6);
    if (a < 0 || b < 0 || c < 0 || st < 0) break;
    if (!(st & 0x0D) || !(a || b || c)) continue;  // bit 0 failing now, 2 pending, 3 confirmed
    char x[4];
    snprintf(x, sizeof x, "-%02X", c);
    codes[n] = codeFrom(a, b) + x;
    kinds[n++] = (st & 8 ? FAULT_STORED : 0) | (st & 4 ? FAULT_PENDING : 0) | (st & 1 ? FAULT_NOW : 0);
  }
  setFaults(id, codes, kinds, n);
}

void noteClock() {
  time_t now = time(nullptr);
  if (now > 1700000000 && (!clockSavedAt || millis() - clockSavedAt > 300000)) {
    prefs.putUInt("clock", (uint32_t)now);
    clockSavedAt = millis() | 1;
  }
}

void readVin() {
  String r = ask("0902", 4000);
  if (failed(r)) return;
  bool framed;
  String s = joined(r, framed);
  String hex;
  if (framed || protocolNo >= 6) {
    int at = s.indexOf("4902");
    if (at < 0) return;
    hex = s.substring(at + 6);  // after 49 02 and the count
  } else {
    for (int at = s.indexOf("4902"); at >= 0; at = s.indexOf("4902", at + 1)) hex += s.substring(at + 6, at + 14);
  }
  String vin;
  for (int i = 0; i + 1 < (int)hex.length(); i += 2) {
    int v = hexByte(hex, i);
    if (isalnum(v)) vin += (char)v;
  }
  if (vin.length() >= 17) vin = vin.substring(vin.length() - 17);
  if (vin.length() == 17) {
    xSemaphoreTake(lock, portMAX_DELAY);
    strlcpy(obd.vin, vin.c_str(), sizeof obd.vin);
    xSemaphoreGive(lock);
  }
}

// ---- Finding and connecting to the adapter ----------------------------------------------------

bool looksLikeAdapter(NimBLEAdvertisedDevice &d) {
  String name = d.getName().c_str();
  name.toUpperCase();
  if (name.indexOf("OBD") >= 0 || name.indexOf("VEEPEAK") >= 0 || name.indexOf("VLINK") >= 0 || name.indexOf("ELM") >= 0 ||
      name.indexOf("V-LINK") >= 0)
    return true;
  for (uint16_t u : {0xFFF0, 0xFFE0, 0x18F0})
    if (d.isAdvertisingService(NimBLEUUID(u))) return true;
  return false;
}

// The adapter's serial port: a characteristic it notifies on (its answers) and one we write to.
bool findPort() {
  NimBLERemoteCharacteristic *note = nullptr, *write = nullptr;
  std::vector<NimBLERemoteService *> *svcs = client->getServices(true);
  for (uint16_t want : {0xFFF0, 0xFFE0, 0x18F0, 0}) {
    for (NimBLERemoteService *s : *svcs) {
      NimBLEUUID u = s->getUUID();
      if (want ? u != NimBLEUUID(want) : (u == NimBLEUUID((uint16_t)0x1800) || u == NimBLEUUID((uint16_t)0x1801) || u == NimBLEUUID((uint16_t)0x180A)))
        continue;
      note = write = nullptr;
      std::vector<NimBLERemoteCharacteristic *> *chars = s->getCharacteristics(true);
      for (NimBLERemoteCharacteristic *c : *chars) {
        if (!note && (c->canNotify() || c->canIndicate())) note = c;
        if (!write && (c->canWrite() || c->canWriteNoResponse())) write = c;
      }
      if (note && write) break;
    }
    if (note && write) break;
  }
  if (!note || !write) return false;
  if (!note->subscribe(note->canNotify(), onNotify)) return false;
  txChar = write;
  txWithResponse = !write->canWriteNoResponse();
  return true;
}

// Each device heard in a search is looked at as it's heard, and none is kept but the adapter: a house
// (or a street) full of Bluetooth things would otherwise fill the memory HTTPS needs.
struct AdapterFinder : public NimBLEAdvertisedDeviceCallbacks {
  String remembered;  // once known, only ours: another car's adapter (in traffic, a car park) is never used
  bool found = false;
  NimBLEAddress addr;
  char name[24] = "";
  void onResult(NimBLEAdvertisedDevice *d) override {
    if (found) return;
    if (remembered.length() ? String(d->getAddress().toString().c_str()) == remembered : looksLikeAdapter(*d)) {
      addr = d->getAddress();
      strlcpy(name, d->getName().c_str(), sizeof name);
      found = true;
    }
  }
} finder;

bool connectAdapter() {
  setStatus("Looking for the adapter");
  NimBLEScan *scan = NimBLEDevice::getScan();
  scan->setAdvertisedDeviceCallbacks(&finder, false);
  scan->setMaxResults(0);  // keep none
  scan->setActiveScan(true);
  scan->setInterval(97);
  scan->setWindow(37);
  finder.remembered = prefs.getString("addr", "");
  finder.found = false;
  scan->start(5, false);
  scan->clearResults();
  if (!finder.found) return false;
  setStatus("Connecting to the adapter");
  if (!client) {
    client = NimBLEDevice::createClient();
    client->setConnectTimeout(8);
  }
  if (!client->connect(finder.addr)) return false;
  if (!findPort()) {
    client->disconnect();
    return false;
  }
  prefs.putString("addr", finder.addr.toString().c_str());
  xSemaphoreTake(lock, portMAX_DELAY);
  strlcpy(obd.adapter, finder.name[0] ? finder.name : finder.addr.toString().c_str(), sizeof obd.adapter);
  xSemaphoreGive(lock);
  return true;
}

// The adapter's set-up, then the car: which PIDs it has, and how fuel can be told.
bool startElm() {
  setStatus("Setting up the adapter");
  ask("ATZ", 3000);
  delay(500);
  for (const char *c : {"ATE0", "ATL0", "ATS0", "ATH0", "ATAT1", "ATSP0"})
    if (!ask(c, 2000).length()) return false;
  return true;
}

void chooseFuel() {
  fuelHow = supported(0x5E) ? F_RATE : supported(0x9D) ? F_RATE9D : (petrol && supported(0x10)) ? F_AIRFLOW : F_NONE;
}

bool findCar() {
  setStatus("Waiting for the car");
  String r = ask("0100", 12000);  // the first time, it tries each protocol in turn ("SEARCHING...")
  uint8_t d[4];
  if (failed(r) || bitmapFor(r, 0x00, d) < 4) return false;
  memset(sup, 0, sizeof sup);
  memcpy(sup, d, 4);
  for (int g = 1; g < 8 && supported(g * 32); g++) {
    char cmd[5];
    snprintf(cmd, sizeof cmd, "01%02X", g * 32);
    String rr = ask(cmd, 2000);
    if (bitmapFor(rr, g * 32, d) == 4) memcpy(sup + 4 * g, d, 4);
  }
  String p = ask("ATDPN", 1000);
  protocolNo = p.length() ? (int)strtol(p.substring(p.length() - 1).c_str(), nullptr, 16) : 0;
  petrolSaid = false;
  if (supported(0x51)) {
    String f = ask("0151", 1500);
    if (dataFor(f, 0x51, d, 1) == 1) petrol = d[0] == 1, petrolSaid = true;
  }
  if (!petrolSaid && fuelFromPi >= 0) petrol = fuelFromPi == 1;
  chooseFuel();
  // The signature: the protocol and which readings it has (FNV-1a), the same each time in one car
  uint32_t h = 2166136261u ^ protocolNo;
  for (int i = 0; i < 32; i++) h = (h ^ sup[i]) * 16777619u;
  xSemaphoreTake(lock, portMAX_DELAY);
  snprintf(obd.sig, sizeof obd.sig, "%08X", (unsigned)h);
  snprintf(obd.protocol, sizeof obd.protocol, "%s", protocolNo >= 6 ? "CAN" : protocolNo ? "older (pre-CAN)" : "?");
  xSemaphoreGive(lock);
  if (!obd.vin[0]) readVin();
  return true;
}

// ---- Trips -----------------------------------------------------------------------------------

void jsonNum(Print &o, float v, int places) {
  if (isnan(v)) o.print("null");
  else o.print(v, places);
}

// The GPS part of a trip: "dlat"/"dlon" go with "kmh", sample by sample (null: no position then).
void writeRoute(Print &o) {
  o.printf(",\"gps\":{\"start\":[%.5f,%.5f],\"end\":[%.5f,%.5f],\"km\":%.3f,\"max_kmh\":", work.startLat, work.startLon, work.endLat,
           work.endLon, work.gpsKm);
  jsonNum(o, work.gpsMaxKmh, 0);
  o.print(",\"alt\":[");
  jsonNum(o, work.altMin, 0);
  o.print(",");
  jsonNum(o, work.altMax, 0);
  o.printf("],\"fixes\":%u,\"base\":[%ld,%ld],\"dlat\":[", work.fixSamples, (long)work.baseLat, (long)work.baseLon);
  for (int i = 0; i < work.samples; i++) work.dlat[i] == NO_POS ? o.print(i ? ",null" : "null") : o.printf(i ? ",%d" : "%d", work.dlat[i]);
  o.print("],\"dlon\":[");
  for (int i = 0; i < work.samples; i++) work.dlon[i] == NO_POS ? o.print(i ? ",null" : "null") : o.printf(i ? ",%d" : "%d", work.dlon[i]);
  o.print("]}");
}

// A trip as the Pi wants it (providers/trips.py tidy_trip).
void writeTrip(Print &o, const char *ended) {
  uint32_t n = prefs.getUInt("n", 0);
  uint64_t mac = ESP.getEfuseMac();
  char id[32];
  snprintf(id, sizeof id, "%06llX-%u", (unsigned long long)(mac & 0xFFFFFF), n);
  unsigned long now = millis();
  o.printf("{\"id\":\"%s\",\"sig\":\"%s\",\"vin\":\"%s\",\"start\":%ld,\"secs\":%lu,\"idle\":%lu,", id, obd.sig, obd.vin, (long)work.startAt,
           (now - work.startMs) / 1000, work.idleMs / 1000);
  o.print("\"km\":");
  o.print(work.km, 3);
  o.print(",\"max_kmh\":");
  o.print(work.maxKmh, 0);
  o.print(",\"fuel_l\":");
  jsonNum(o, work.haveFuel ? work.fuelL : NAN, 3);
  o.printf(",\"fuel_how\":\"%s\",\"fuel_pct\":[", fuelHow == F_RATE || fuelHow == F_RATE9D ? "rate" : fuelHow == F_AIRFLOW ? "airflow" : "");
  jsonNum(o, work.fuelStart, 1);
  o.print(",");
  jsonNum(o, work.fuelEnd, 1);
  o.print("],\"coolant_max\":");
  jsonNum(o, work.coolantMax, 0);
  o.print(",\"volts\":[");
  jsonNum(o, work.voltsMin, 2);
  o.print(",");
  jsonNum(o, work.voltsMax, 2);
  o.print("],\"rest_volts\":");
  jsonNum(o, work.restVolts, 2);
  o.printf(",\"brakes\":%u,\"accel\":%u,\"ended\":\"%s\",\"after\":%ld,\"codes\":[", work.brakes, work.accel, ended,
           work.startAt ? 0L : (long)work.after);
  for (int i = 0; i < obd.codeCount; i++)
    o.printf("%s{\"c\":\"%s\",\"m\":\"%03X\",\"k\":%u}", i ? "," : "", obd.codes[i].code, obd.codes[i].module, obd.codes[i].kind);
  o.print("],\"events\":[");
  for (int i = 0; i < work.eventCount; i++)
    o.printf("%s{\"c\":\"%s\",\"m\":\"%03X\",\"at\":%u,\"kmh\":%u}", i ? "," : "", work.events[i].code, work.events[i].module,
             work.events[i].at, work.events[i].kmh);
  o.printf("],\"every\":%d,\"kmh\":[", work.every);
  for (int i = 0; i < work.samples; i++) o.printf(i ? ",%u" : "%u", work.kmh[i]);
  o.print("],\"rpm\":[");
  for (int i = 0; i < work.samples; i++) o.printf(i ? ",%u" : "%u", work.rpm[i] * 40);
  o.print("]");
  if (work.havePos) writeRoute(o);
  o.printf(",\"sim\":%s,\"boot\":%u,\"end_ms\":%lu}", obd.sim ? "true" : "false", bootId, now);
}

void saveTrip() {
  xSemaphoreTake(lock, portMAX_DELAY);
  File f = LittleFS.open(TRIP_FILE, "w");
  if (f) {
    writeTrip(f, "power off");  // what it says if this is the last word (the power went)
    f.close();
  }
  xSemaphoreGive(lock);
  work.savedAt = millis();
}

// The finished trips, by number, oldest first.
int listQueue(uint32_t *nums, int max) {
  int n = 0;
  File dir = LittleFS.open("/q");
  if (!dir) return 0;
  for (File f = dir.openNextFile(); f; f = dir.openNextFile()) {
    String name = f.name();
    int slash = name.lastIndexOf('/');
    if (slash >= 0) name = name.substring(slash + 1);
    if (name.endsWith(".json") && n < max) nums[n++] = name.toInt();
  }
  std::sort(nums, nums + n);
  return n;
}

void queueFile(const char *from) {
  uint32_t nums[32];
  int n = listQueue(nums, 32);
  for (int i = 0; i + QUEUE_MAX <= n; i++) LittleFS.remove(String("/q/") + nums[i] + ".json");  // full: the oldest go
  uint32_t k = prefs.getUInt("n", 0);
  LittleFS.rename(from, String("/q/") + k + ".json");
  prefs.putUInt("n", k + 1);
}

void finishTrip(const char *why) {
  bool keep = work.km >= MIN_KM || millis() - work.startMs >= 120000;
  if (keep) {
    xSemaphoreTake(lock, portMAX_DELAY);
    File f = LittleFS.open(TRIP_FILE, "w");
    if (f) {
      writeTrip(f, why);
      f.close();
    }
    xSemaphoreGive(lock);
    queueFile(TRIP_FILE);
  } else {
    LittleFS.remove(TRIP_FILE);
  }
  trip.active = false;
  clockSavedAt = 0;
  noteClock();
  Serial.printf("OBD: trip over (%s), %.2f km%s\n", why, work.km, keep ? "" : ", too short to keep");
}

void startTrip() {
  memset(&work, 0, sizeof work);
  work.startMs = work.lastMs = work.savedAt = millis();
  time_t now = time(nullptr);
  work.startAt = now > 1700000000 ? now : 0;
  work.after = clockBefore;
  work.every = SAMPLE_EVERY_S;
  work.coolantMax = obd.coolant;
  work.voltsMin = work.voltsMax = obd.volts;
  work.restVolts = millis() - restVoltsAt < 600000 ? restVolts : NAN;
  work.fuelStart = work.fuelEnd = obd.fuelPct;
  work.haveFuel = fuelHow != F_NONE;
  work.lastKmh = isnan(obd.kmh) ? 0 : obd.kmh;
  work.gpsMaxKmh = work.altMin = work.altMax = NAN;
  trip = {true, work.startMs, 0, 0, work.haveFuel ? 0.0f : NAN};
  Serial.println("OBD: a trip's started");
}

// The GPS, at each turn: the start and end, the distance (steps of 10 m or more, so standing
// still doesn't add up its wander; a jump faster than 300 km/h is a bad fix), the height.
double metres(double la1, double lo1, double la2, double lo2) {
  const double R = 6371000, k = M_PI / 180;
  double a = sin((la2 - la1) * k / 2), b = sin((lo2 - lo1) * k / 2);
  double h = a * a + cos(la1 * k) * cos(la2 * k) * b * b;
  return 2 * R * asin(sqrt(min(1.0, h)));
}

void routeTick(const GpsNow &g) {
  if (!work.havePos) {
    work.havePos = true;
    work.startLat = work.prevLat = g.lat;
    work.startLon = work.prevLon = g.lon;
    work.prevFixAt = g.fixAt;
    work.baseLat = work.lastLat = lround(g.lat * 1e4);
    work.baseLon = work.lastLon = lround(g.lon * 1e4);
  }
  work.endLat = g.lat;
  work.endLon = g.lon;
  if (!isnan(g.kmh)) work.gpsMaxKmh = isnan(work.gpsMaxKmh) ? g.kmh : max(work.gpsMaxKmh, g.kmh);
  if (!isnan(g.alt) && (isnan(g.hdop) || g.hdop < 5)) {
    work.altMin = isnan(work.altMin) ? g.alt : min(work.altMin, g.alt);
    work.altMax = isnan(work.altMax) ? g.alt : max(work.altMax, g.alt);
  }
  if (g.fixAt == work.prevFixAt || (!isnan(g.hdop) && g.hdop >= 5)) return;
  double m = metres(work.prevLat, work.prevLon, g.lat, g.lon);
  float secs = (g.fixAt - work.prevFixAt) / 1000.0f;
  if (m < 10) return;
  if (m / max(secs, 1.0f) < 84) work.gpsKm += m / 1000;  // under 300 km/h: real
  work.prevLat = g.lat, work.prevLon = g.lon, work.prevFixAt = g.fixAt;
}

// The route's sample, with each speed sample.
void routeSample(const GpsNow &g) {
  int16_t la = NO_POS, lo = NO_POS;
  if (g.fix && work.havePos) {
    int32_t a = lround(g.lat * 1e4), b = lround(g.lon * 1e4);
    int32_t da = a - work.lastLat, db = b - work.lastLon;
    if (abs(da) < 32000 && abs(db) < 32000) {
      la = da, lo = db;
      work.lastLat = a, work.lastLon = b;
      work.fixSamples++;
    }
  }
  work.dlat[work.samples] = la;
  work.dlon[work.samples] = lo;
}

int16_t joinSteps(int16_t a, int16_t b) {
  if (a == NO_POS && b == NO_POS) return NO_POS;
  int32_t s = (a == NO_POS ? 0 : a) + (b == NO_POS ? 0 : b);
  return constrain(s, -32000, 32000);
}

// After each new speed reading: the distance, idling, top speed, harsh moments, fuel, samples.
void tripTick() {
  unsigned long now = millis();
  if (!trip.active) {
    if (obd.engine) startTrip();
    return;
  }
  float dt = (now - work.lastMs) / 1000.0f;
  work.lastMs = now;
  if (dt > 0 && dt < 10 && !isnan(obd.kmh)) {
    work.km += (obd.kmh + work.lastKmh) / 2 * dt / 3600;  // between the two readings
    float dv = (obd.kmh - work.lastKmh) / dt;           // km/h each second
    if (dt <= 3 && now - work.lastHarshMs > 5000) {
      if (dv > 11) work.accel++, work.lastHarshMs = now;   // about 0.3 g
      if (dv < -13) work.brakes++, work.lastHarshMs = now;  // about 0.37 g
    }
    if (obd.engine && obd.kmh < 2) work.idleMs += dt * 1000;
    if (!isnan(obd.fuelRateLh) && work.haveFuel) work.fuelL += obd.fuelRateLh * dt / 3600;
    work.lastKmh = obd.kmh;
    work.maxKmh = max(work.maxKmh, obd.kmh);
  }
  if (!isnan(obd.coolant)) work.coolantMax = isnan(work.coolantMax) ? obd.coolant : max(work.coolantMax, obd.coolant);
  if (!isnan(obd.volts)) {
    work.voltsMin = isnan(work.voltsMin) ? obd.volts : min(work.voltsMin, obd.volts);
    work.voltsMax = isnan(work.voltsMax) ? obd.volts : max(work.voltsMax, obd.volts);
  }
  if (!isnan(obd.fuelPct)) {
    if (isnan(work.fuelStart)) work.fuelStart = obd.fuelPct;
    work.fuelEnd = obd.fuelPct;
  }
  if (!work.startAt) {  // the clock's come right since it started (a hotspot joined): work back
    time_t t = time(nullptr);
    if (t > 1700000000) work.startAt = t - (now - work.startMs) / 1000;
  }
  GpsNow g;
  gpsCopy(g);
  if (obd.sim) g.fix = false;  // practice: no route
  if (g.fix) routeTick(g);
  if (now - work.lastSampleMs >= (unsigned long)work.every * 1000) {
    work.lastSampleMs = now;
    if (work.samples == SAMPLES_MAX) {  // full: every other one goes, and they come half as often
      for (int i = 0; i < SAMPLES_MAX / 2; i++) {
        work.kmh[i] = (work.kmh[2 * i] + work.kmh[2 * i + 1]) / 2;
        work.rpm[i] = (work.rpm[2 * i] + work.rpm[2 * i + 1]) / 2;
        work.dlat[i] = joinSteps(work.dlat[2 * i], work.dlat[2 * i + 1]);  // two steps make one
        work.dlon[i] = joinSteps(work.dlon[2 * i], work.dlon[2 * i + 1]);
      }
      work.samples = SAMPLES_MAX / 2;
      work.every *= 2;
    }
    work.kmh[work.samples] = isnan(obd.kmh) ? 0 : min(255.0f, obd.kmh);
    work.rpm[work.samples] = isnan(obd.rpm) ? 0 : min(255.0f, obd.rpm / 40);
    routeSample(g);
    work.samples++;
  }
  if (obd.engine) work.offSinceMs = 0;
  else if (!work.offSinceMs) work.offSinceMs = now;
  trip.secs = (now - work.startMs) / 1000;
  trip.km = work.km;
  trip.fuelL = work.haveFuel ? work.fuelL : NAN;
  if (work.offSinceMs && now - work.offSinceMs > TRIP_END_MS) finishTrip("engine off");
  else if (now - work.savedAt > SAVE_EVERY_MS) saveTrip();
}

// ---- Reading the car -------------------------------------------------------------------------

float u8(const uint8_t *d) { return d[0]; }
float u16(const uint8_t *d) { return d[0] * 256 + d[1]; }

// One PID: its value into obd. False if the car didn't answer.
bool readPid(int pid) {
  char cmd[5];
  snprintf(cmd, sizeof cmd, "01%02X", pid);
  String r = ask(cmd, 1500);
  uint8_t d[8];
  int n = dataFor(r, pid, d, 8);
  if (n < 1) return false;
  switch (pid) {
    case 0x04: obd.load = u8(d) * 100 / 255; break;
    case 0x05: obd.coolant = u8(d) - 40; break;
    case 0x0B: obd.boostBar = (u8(d) - baroKpa) / 100; break;
    case 0x0C: if (n >= 2) obd.rpm = u16(d) / 4; break;
    case 0x0D: obd.kmh = u8(d); break;
    case 0x0F: obd.intake = u8(d) - 40; break;
    case 0x10: if (n >= 2 && fuelHow == F_AIRFLOW) obd.fuelRateLh = u16(d) / 100 / 14.7 * 3600 / 745; break;
    case 0x2F: obd.fuelPct = u8(d) * 100 / 255; break;
    case 0x33: baroKpa = u8(d); break;
    case 0x46: obd.ambient = u8(d) - 40; break;
    case 0x5C: obd.oilTemp = u8(d) - 40; break;
    case 0x5E: if (n >= 2) obd.fuelRateLh = u16(d) / 20; break;
    case 0x9D: if (n >= 2) obd.fuelRateLh = u16(d) / 50 * 3600 / (petrol ? 745 : 832); break;  // g/s
    case 0x01: obd.mil = d[0] & 0x80; break;
  }
  return true;
}

// Practice mode: a made-up drive, five minutes round and round (town, lights with stop-start,
// a faster road), to see the gauges and the trip.
void simTick() {
  float t = fmodf((millis() - simStart) / 1000.0f, 300);
  float kmh, rpm;
  if (t < 5) kmh = 0, rpm = 820;
  else if (t < 25) kmh = (t - 5) * 2.4f, rpm = 1400 + fmodf(t * 300, 1100);
  else if (t < 90) kmh = 48 + 4 * sinf(t / 6), rpm = 1700 + 80 * sinf(t / 6);
  else if (t < 97) kmh = max(0.0f, 48 - (t - 90) * 7), rpm = 1100;
  else if (t < 130) kmh = 0, rpm = (t > 103 && t < 124) ? 0 : 800;  // stop-start at the lights
  else if (t < 160) kmh = (t - 130) * 3.4f, rpm = 1600 + fmodf(t * 260, 1500);
  else if (t < 260) kmh = 104 + 5 * sinf(t / 9), rpm = 2100 + 120 * sinf(t / 9);
  else kmh = max(0.0f, 104 - (t - 260) * 2.6f), rpm = 900 + kmh * 10;
  float warm = min(1.0f, (millis() - simStart) / 600000.0f);
  obd.kmh = roundf(kmh);
  obd.rpm = rpm;
  obd.coolant = 20 + 70 * warm;
  obd.fuelPct = 62 - (millis() - simStart) / 120000.0f;
  obd.volts = rpm > 0 ? 14.2f : 12.3f;
  obd.boostBar = rpm > 1500 ? min(1.3f, (rpm - 1500) / 1200) : 0;
  obd.ambient = 7;
  obd.load = rpm > 0 ? 25 + kmh / 3 : 0;
  obd.fuelRateLh = rpm > 0 ? 0.7f + kmh * 0.05f + obd.boostBar * 6 : 0;
  fuelHow = F_RATE;
  obd.linked = obd.carAwake = true;
  obd.seenAt = millis();
  static bool simFault = false;  // a made-up fault for half a minute of each round, to see it shown
  if ((t >= 200 && t < 230) != simFault) {
    simFault = !simFault;
    String c = "C1A00-64";
    uint8_t k = FAULT_NOW | FAULT_STORED;
    setFaults(0x7B0, &c, &k, simFault ? 1 : 0);
  }
  obd.faultsFull = true;
  static unsigned long engineAt = 0;
  if (rpm > 300) engineAt = millis();
  obd.engine = millis() - engineAt < 4000 || t < 1;
}

void obdTask(void *) {
  static const int SLOW[] = {0x05, 0x2F, 0x0B, 0x46, 0x5C, 0x0F, 0x04, -1 /* the battery */, 0x33};
  int slow = 0, misses = 0, noCar = 0;
  unsigned long codesAt = 0, lastTry = 0, engineAt = 0, unitAt = 0, lastLinked = 0;
  bool elmReady = false;
  NimBLEDevice::init("carscreen");
  memNote("bluetooth on");
  bool firstScan = true;
  for (;;) {
    noteClock();
    if (fuelFromPi >= 0 && !petrolSaid && !obd.sim && obd.carAwake && petrol != (fuelFromPi == 1)) {
      petrol = fuelFromPi == 1;  // the Pi knows the car's fuel (config.yaml) and the car didn't say
      chooseFuel();
      Serial.printf("OBD: the Pi says it's %s\n", petrol ? "petrol" : "diesel");
    }
    if (cmdWaiting) {  // a command from /obd (debugging at home)
      cmdOut = ask(cmdIn, 6000);
      cmdWaiting = false;
      cmdDone = true;
    }
    if (simOn) {
      if (!obd.sim) {
        obd.sim = true;
        simStart = millis();
        strlcpy(obd.vin, "SIMULATED0000000", sizeof obd.vin);
        strlcpy(obd.sig, "SIM", sizeof obd.sig);
        setStatus("Practice mode");
      }
      simTick();
      tripTick();
      delay(250);
      continue;
    }
    if (obd.sim) {  // practice over: its trip ends now, and the real car's looked for again
      obd.sim = false;
      if (trip.active) finishTrip("practice over");
      forgetCar();
      obd.linked = false;
      obd.vin[0] = obd.sig[0] = 0;
      fuelHow = F_NONE;
    }

    if (!client || !client->isConnected()) {
      if (obd.linked) Serial.println("OBD: lost the adapter"), lastLinked = millis();
      obd.linked = false;
      elmReady = false;
      forgetCar();
      if (trip.active) tripTick();  // a trip with no car still ends after 3 minutes
      // A short search every 20 s; after 10 minutes with no adapter in sight (parked, or not in the
      // car), every minute. None while the Wi-Fi's busy with the Pi or an update: the radio's shared.
      unsigned long gap = millis() - lastLinked > 600000UL ? 60000UL : 20000UL;
      if ((millis() - lastTry < gap && lastTry) || netBusy || updating) {
        delay(200);
        continue;
      }
      lastTry = millis();
      bool ok = connectAdapter();
      if (firstScan) memNote("first scan"), firstScan = false;
      if (!ok) {
        setStatus("No adapter in sight");
        continue;
      }
      Serial.printf("OBD: connected to %s\n", obd.adapter);
      lastLinked = millis();
    }
    if (adapterStuck) {  // left talking to one unit: start it afresh (ATZ) and find the car again
      adapterStuck = false;
      elmReady = false;
      forgetCar();
    }
    if (!elmReady) {
      elmReady = startElm();
      if (!elmReady) {
        setStatus("The adapter isn't answering");
        client->disconnect();
        continue;
      }
      obd.linked = true;
    }
    if (!obd.carAwake) {
      if (!findCar()) {
        setStatus("Car asleep (ignition off?)");
        // Every half a minute or so of no answer, the adapter's started afresh too, in case it's
        // the adapter that's stuck (it measures the battery itself, so that still comes)
        if (++noCar % 6 == 0) elmReady = false;
        if (trip.active) tripTick();
        String v = ask("ATRV", 1000);  // the battery, even with the car asleep
        if (v.length() && isdigit(v[0])) {
          obd.volts = v.toFloat();
          restVolts = obd.volts, restVoltsAt = millis();
        }
        delay(5000);
        continue;
      }
      obd.carAwake = true;
      misses = noCar = 0;
      obd.faultsFull = engineListRead = false;
      unitsRead = 0;
      codesAt = 0;
      loadUnits();
      setStatus("Talking to the car");
      Serial.printf("OBD: the car's answering (%s), VIN %s\n", obd.protocol, obd.vin);
    }

    // A turn: speed, revs (and the fuel rate), then one of the slower ones
    bool ok = readPid(0x0D);
    ok = readPid(0x0C) && ok;
    if (ok) {
      misses = 0;
      obd.answers++;
      obd.seenAt = millis();
      if (obd.rpm > 300) engineAt = millis();
      obd.engine = engineAt && millis() - engineAt < 4000;
      if (!obd.engine && !trip.active && !isnan(obd.volts)) restVolts = obd.volts, restVoltsAt = millis();
    } else if (++misses >= 4) {
      obd.misses++;
      forgetCar();
      elmReady = false;  // the adapter's started afresh (ATZ) before the car's looked for again
      Serial.println("OBD: the car's stopped answering");
      continue;
    }
    if (fuelHow == F_RATE) readPid(0x5E);
    else if (fuelHow == F_RATE9D) readPid(0x9D);
    else if (fuelHow == F_AIRFLOW) readPid(0x10);
    int pid = SLOW[slow];
    slow = (slow + 1) % (sizeof SLOW / sizeof SLOW[0]);
    if (pid < 0) {
      String v = ask("ATRV", 1000);
      if (v.length() && isdigit(v[0])) obd.volts = v.toFloat();
    } else if (supported(pid)) {
      readPid(pid);
    }
    if (millis() - codesAt > 60000 || !codesAt) {
      codesAt = millis();
      readPid(0x01);
      readEngineCodes();
    } else if (canUnits()) {
      bool still = isnan(obd.kmh) || obd.kmh < 1;
      if ((scanWanted || !unitsKnown()) && still) {
        scanWanted = false;
        findUnits();
        tripTick();
        continue;
      }
      // One unit every few seconds at a standstill, every 30 while moving (the gauges come first)
      if (obd.moduleCount && millis() - unitAt > (still ? 2500UL : 30000UL)) {
        unitAt = millis();
        if (unitNext >= obd.moduleCount) unitNext = 0;
        readUnit(obd.modules[unitNext++]);
        if (++unitsRead >= obd.moduleCount && engineListRead) obd.faultsFull = true;
      }
    }
    if (!canUnits() && engineListRead) obd.faultsFull = true;
    tripTick();
  }
}

}  // namespace

// ---- For the rest of the display -----------------------------------------------------------------

void obdSetup() {
  lock = xSemaphoreCreateMutex();
  rx = xStreamBufferCreate(1024, 1);
  prefs.begin("obd", false);
  bootId = esp_random();
  clockBefore = prefs.getUInt("clock", 0);
  memset(&obd, 0, sizeof obd);
  forgetCar();
  obd.volts = NAN;
  strlcpy(obd.status, "Starting", sizeof obd.status);
  if (!LittleFS.begin(true)) Serial.println("OBD: no flash for trips!");
  LittleFS.mkdir("/q");
  if (LittleFS.exists(TRIP_FILE)) {  // the power went during a trip: it ended then
    Serial.println("OBD: finishing the trip the power cut off");
    queueFile(TRIP_FILE);
  }
  xTaskCreatePinnedToCore(obdTask, "obd", 10240, nullptr, 1, nullptr, 0);
}

void obdSim(bool on) { simOn = on; }

void obdCopy(ObdNow &to) {
  xSemaphoreTake(lock, portMAX_DELAY);
  to = obd;
  xSemaphoreGive(lock);
}

void obdScan() { scanWanted = true; }

void obdSetFuel(bool isPetrol) { fuelFromPi = isPetrol ? 1 : 0; }

void obdForgetAdapter() { prefs.remove("addr"); }

String obdLiveJson() {
  String s;
  s.reserve(1500);
  char b[64];
  auto num = [&](const char *k, float v, int places) {
    s += "\"";
    s += k;
    s += "\":";
    if (isnan(v)) s += "null";
    else {
      dtostrf(v, 1, places, b);
      s += b;
    }
    s += ",";
  };
  xSemaphoreTake(lock, portMAX_DELAY);
  s = "{\"vin\":\"" + String(obd.vin) + "\",\"sig\":\"" + obd.sig + "\",\"engine\":" + (obd.engine ? "true" : "false") + ",\"sim\":" + (obd.sim ? "true" : "false") + ",";
  num("kmh", obd.kmh, 0);
  num("rpm", obd.rpm, 0);
  num("coolant", obd.coolant, 0);
  num("fuel_pct", obd.fuelPct, 1);
  num("volts", obd.volts, 2);
  num("ambient", obd.ambient, 0);
  num("boost_bar", obd.boostBar, 2);
  s += "\"mil\":" + String(obd.mil ? "true" : "false") + ",\"faults_full\":" + (obd.faultsFull ? "true" : "false") + ",\"codes\":[";
  for (int i = 0; i < obd.codeCount; i++) {
    snprintf(b, sizeof b, "%s{\"c\":\"%s\",\"m\":\"%03X\",\"k\":%u}", i ? "," : "", obd.codes[i].code, obd.codes[i].module, obd.codes[i].kind);
    s += b;
  }
  s += "]";
  // The units' names: now and then (they rarely change), not every 15 s over mobile data
  static unsigned long namesSent = 0, namesFor = 0;
  if (obd.moduleCount && (namesFor != modulesChangedAt || millis() - namesSent > 600000)) {
    namesSent = millis();
    namesFor = modulesChangedAt;
    s += ",\"units\":{";
    for (int i = 0; i < obd.moduleCount; i++) {
      String nm = obd.moduleNames[i];
      nm.replace("\\", "");
      nm.replace("\"", "'");
      snprintf(b, sizeof b, "%s\"%03X\":\"", i ? "," : "", obd.modules[i]);
      s += b + nm + "\"";
    }
    s += "}";
  }
  if (trip.active) {
    s += ",\"trip\":{";
    num("secs", trip.secs, 0);
    num("km", trip.km, 2);
    num("fuel_l", trip.fuelL, 2);
    s.remove(s.length() - 1);
    s += "}";
  }
  s += "}";
  xSemaphoreGive(lock);
  return s;
}

String obdStatusJson() {
  String pids;
  for (int p = 1; p < 256; p++)
    if (supported(p)) {
      char h[4];
      snprintf(h, sizeof h, "%02X", p);
      pids += String(pids.length() ? "," : "") + "\"" + h + "\"";
    }
  xSemaphoreTake(lock, portMAX_DELAY);
  String s = "{\"status\":\"" + String(obd.status) + "\",\"adapter\":\"" + obd.adapter + "\",\"protocol\":\"" + obd.protocol +
             "\",\"fuel\":\"" + (fuelHow == F_RATE ? "fuel rate (5E)" : fuelHow == F_RATE9D ? "fuel rate (9D)" : fuelHow == F_AIRFLOW ? "airflow" : "none") +
             "\",\"answers\":" + obd.answers + ",\"misses\":" + obd.misses + ",\"trips_waiting\":" + tripsQueued() + ",\"units\":" + obd.moduleCount + ",\"all_read\":" + (obd.faultsFull ? "true" : "false") +
             ",\"clock_before\":" + (uint32_t)clockBefore + ",\"pids\":[" + pids + "]" +
             // memory (bytes): free now, the least it's been since starting, and the biggest piece free
             // (HTTPS needs a big piece for its handshake, and Bluetooth and the screen share it)
             ",\"heap\":" + ESP.getFreeHeap() + ",\"heap_min\":" + ESP.getMinFreeHeap() + ",\"heap_block\":" + ESP.getMaxAllocHeap() + "}";
  xSemaphoreGive(lock);
  String live = obdLiveJson();
  return "{\"obd\":" + s + ",\"live\":" + live + "}";
}

String obdCommand(const String &cmd, unsigned long waitMs) {
  if (!obd.linked || obd.sim) return "(no adapter)";
  cmdIn = cmd;
  cmdDone = false;
  cmdWaiting = true;
  unsigned long t0 = millis();
  while (!cmdDone && millis() - t0 < waitMs) delay(20);
  return cmdDone ? cmdOut : String("(no answer)");
}

int faultsNow() {
  int n = 0;
  for (int i = 0; i < obd.codeCount; i++)
    if (obd.codes[i].kind & FAULT_NOW || (!obd.codes[i].module && obd.codes[i].kind & (FAULT_PENDING | FAULT_STORED))) n++;
  return n;
}

int faultNowAt(int k) {
  for (int i = 0; i < obd.codeCount; i++)
    if ((obd.codes[i].kind & FAULT_NOW || (!obd.codes[i].module && obd.codes[i].kind & (FAULT_PENDING | FAULT_STORED))) && k-- == 0) return i;
  return -1;
}

int tripsQueued() {
  uint32_t nums[32];
  return listQueue(nums, 32);
}

bool tripNext(String &path, String &json, String &id) {
  uint32_t nums[32];
  if (!listQueue(nums, 32)) return false;
  path = String("/q/") + nums[0] + ".json";
  File f = LittleFS.open(path, "r");
  if (!f) return false;
  json = f.readString();
  f.close();
  int at = json.indexOf("\"id\":\"");
  if (at < 0 || !json.endsWith("}")) {  // spoilt (cut off mid-write): drop it
    LittleFS.remove(path);
    return false;
  }
  id = json.substring(at + 6, json.indexOf('"', at + 6));
  // Ended in this power-on: say how long ago, for a trip that never knew the time.
  int b = json.indexOf("\"boot\":"), e = json.indexOf("\"end_ms\":");
  if (b > 0 && e > 0 && strtoul(json.substring(b + 7).c_str(), nullptr, 10) == bootId) {
    unsigned long endMs = strtoul(json.substring(e + 9).c_str(), nullptr, 10);
    json = json.substring(0, json.length() - 1) + ",\"ended_ago\":" + String((millis() - endMs) / 1000) + "}";
  }
  return true;
}

void tripDone(const String &path) { LittleFS.remove(path); }
