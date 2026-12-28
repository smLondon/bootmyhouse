// ============================================================================================
//  The flight radar
//
//  Every few seconds it asks the dashboard Pi which planes are flying near home. The Pi gets
//  them from adsb.lol, a free feed made by people all over the world who listen to the radio
//  messages planes send out (where they are, how high, how fast). The radar draws each plane
//  as an arrow pointing the way it's flying, with our house in the middle. Between the Pi's
//  updates it moves the arrows along by itself, using each plane's speed and direction.
//
//  Tap a plane to see where it's going. Tap + or - to see further or closer.
//  The fun settings are in include/my_settings.h.
//
//  The parts of this file:
//    1. Settings and colours        5. Drawing the radar
//    2. The planes                  6. The side panel
//    3. Wi-Fi and the clock         7. Touch
//    4. Asking the Pi for planes    8. setup() and loop(): where it all starts
// ============================================================================================

#include <Arduino.h>
#include <ArduinoJson.h>
#include <ArduinoOTA.h>
#include <HTTPClient.h>
#include <SPI.h>
#include <TFT_eSPI.h>
#include <WiFi.h>
#include <XPT2046_Touchscreen.h>
#include <math.h>
#include <time.h>

#include "my_settings.h"
#include "secrets.h"

// ---- 1. Settings and colours ---------------------------------------------------------------

// The screen is 320 wide and 240 tall. The radar is the square on the left, the panel the strip on the right.
const int SCREEN_W = 320, SCREEN_H = 240;
const int RADAR_SIZE = 240;                 // the radar square: 240 x 240
const int CX = RADAR_SIZE / 2, CY = RADAR_SIZE / 2;  // the middle of the radar: our house
const int RADIUS = 114;                     // the radar circle's size, in pixels
const int PANEL_X = RADAR_SIZE;             // the side panel starts here...
const int PANEL_W = SCREEN_W - RADAR_SIZE;  // ...and is 80 pixels wide

const int RANGES[] = {5, 10, 20, 40};  // the distances + and - step through, in km
const int NUM_RANGES = 4;

const unsigned long ASK_EVERY_MS = 8000;  // ask the Pi for planes every 8 seconds
const unsigned long WAKE_FOR_MS = 60000;  // a tap at bedtime lights the screen for a minute

// The touch panel is on its own pins. The numbers turn its readings into screen positions
// (the same as the bedside display's).
#define XPT_CLK 25
#define XPT_MISO 39
#define XPT_MOSI 32
#define XPT_CS 33
#define XPT_IRQ 36
const int TOUCH_X_MIN = 200, TOUCH_X_MAX = 3700, TOUCH_Y_MIN = 240, TOUCH_Y_MAX = 3800;

// The screen wants colours as 16-bit numbers (5 bits red, 6 green, 5 blue): this turns
// 0xRRGGBB from my_settings.h into that.
constexpr uint16_t colour(uint32_t rgb) {
  return ((rgb >> 8) & 0xF800) | ((rgb >> 5) & 0x07E0) | ((rgb & 0xFF) >> 3);
}

TFT_eSPI tft;
TFT_eSprite radar(&tft);  // the radar is drawn here first, then put on the screen in one go (no flicker)
SPIClass touchSpi(VSPI);
XPT2046_Touchscreen touch(XPT_CS, XPT_IRQ);

// ---- 2. The planes ---------------------------------------------------------------------------

enum Kind { JET, HEAVY, LIGHT, HELI };

struct Plane {
  char id[8];        // the plane's own radio code, which never changes
  char flight[10];   // the flight number, like BAW276
  float x, y;        // where it was, in km from home: x east (minus = west), y north (minus = south)
  int track;         // which way it's flying: 0 north, 90 east, 180 south, 270 west
  int feet;          // how high
  int kmh;           // how fast
  int climb;         // feet a minute: plus going up, minus coming down
  Kind kind;
  char model[32];    // like "Boeing 787 8"
  char owner[28];    // like "British Airways"
  char from[22];
  char to[22];
};

const int MAX_PLANES = 40;
Plane planes[MAX_PLANES];
int planeCount = 0;
unsigned long planesAt = 0;    // when we got them (millis)
bool gotPlanes = false;
char chosen[8] = "";           // the id of the plane that was tapped ("" = none)
unsigned long chosenAt = 0;

int rangeIndex = 2;            // which of RANGES we're showing (set from START_RANGE_KM in setup)
unsigned long lastAsk = 0;
bool piOk = false;

// Where a plane is now: where the Pi saw it, moved on by its speed for the seconds since.
void whereNow(const Plane &p, float &x, float &y) {
  float hours = (millis() - planesAt) / 3600000.0f;
  float km = p.kmh * hours;
  float angle = p.track * DEG_TO_RAD;
  x = p.x + km * sinf(angle);
  y = p.y + km * cosf(angle);
}

// km from home -> a spot on the screen. North is up, so y is flipped (the screen counts down).
void toScreen(float x, float y, int &sx, int &sy) {
  float pixelsPerKm = (float)RADIUS / RANGES[rangeIndex];
  sx = CX + (int)roundf(x * pixelsPerKm);
  sy = CY - (int)roundf(y * pixelsPerKm);
}

// ---- 3. Wi-Fi and the clock -----------------------------------------------------------------

bool screenOn = true;
unsigned long wokenAt = 0;

bool bedtime() {
  struct tm now;
  if (!getLocalTime(&now, 10)) return false;  // no clock yet: stay on
  int h = now.tm_hour;
  return SCREEN_OFF_HOUR > SCREEN_ON_HOUR ? (h >= SCREEN_OFF_HOUR || h < SCREEN_ON_HOUR)
                                          : (h >= SCREEN_OFF_HOUR && h < SCREEN_ON_HOUR);
}

void setBacklight(bool on) {
  if (on == screenOn) return;
  screenOn = on;
  analogWrite(TFT_BL, on ? BRIGHTNESS : 0);
}

// ---- 4. Asking the Pi for planes --------------------------------------------------------------

Kind kindFrom(const char *k) {
  if (!strcmp(k, "heavy")) return HEAVY;
  if (!strcmp(k, "light")) return LIGHT;
  if (!strcmp(k, "heli")) return HELI;
  return JET;
}

void copyText(char *to, size_t size, JsonVariantConst v) {
  const char *s = v.is<const char *>() ? v.as<const char *>() : "";
  strlcpy(to, s ? s : "", size);
}

void askPi() {
  HTTPClient http;
  http.begin(String(DASHBOARD_URL) + "/api/flights");
  http.addHeader("Authorization", String("Bearer ") + KIDSROOM_TOKEN);
  http.setTimeout(5000);
  int code = http.GET();
  if (code != 200) {
    Serial.printf("The Pi said %d\n", code);
    piOk = false;
    http.end();
    return;
  }
  JsonDocument doc;
  DeserializationError err = deserializeJson(doc, http.getStream());
  http.end();
  if (err) {
    Serial.printf("Couldn't read the planes: %s\n", err.c_str());
    piOk = false;
    return;
  }
  planeCount = 0;
  for (JsonObjectConst p : doc["planes"].as<JsonArrayConst>()) {
    if (planeCount >= MAX_PLANES) break;
    Plane &q = planes[planeCount++];
    copyText(q.id, sizeof q.id, p["id"]);
    copyText(q.flight, sizeof q.flight, p["cs"]);
    q.x = p["x"] | 0.0f;
    q.y = p["y"] | 0.0f;
    q.track = p["trk"] | 0;
    q.feet = p["ft"] | 0;
    q.kmh = p["kmh"] | 0;
    q.climb = p["up"] | 0;
    q.kind = kindFrom(p["kind"] | "jet");
    copyText(q.model, sizeof q.model, p["model"]);
    copyText(q.owner, sizeof q.owner, p["owner"]);
    copyText(q.from, sizeof q.from, p["from"]);
    copyText(q.to, sizeof q.to, p["to"]);
  }
  planesAt = millis();
  gotPlanes = true;
  piOk = true;
}

Plane *findPlane(const char *id) {
  for (int i = 0; i < planeCount; i++)
    if (!strcmp(planes[i].id, id)) return &planes[i];
  return nullptr;
}

// ---- 5. Drawing the radar -----------------------------------------------------------------

uint16_t planeColour(const Plane &p) {
  if (!strcmp(p.id, chosen)) return colour(CHOSEN_COLOUR);
  if (p.kind == HELI) return colour(HELICOPTER_COLOUR);
  if (p.feet < LOW_FEET) return colour(LOW_COLOUR);
  if (p.feet > HIGH_FEET) return colour(HIGH_COLOUR);
  return colour(MIDDLE_COLOUR);
}

// A point 'length' pixels from (x, y), in the direction 'degrees' (0 = up the screen).
void pointAt(int x, int y, float degrees, float length, int &px, int &py) {
  float a = degrees * DEG_TO_RAD;
  px = x + (int)roundf(length * sinf(a));
  py = y - (int)roundf(length * cosf(a));
}

void drawPlane(const Plane &p) {
  float x, y;
  whereNow(p, x, y);
  if (sqrtf(x * x + y * y) > RANGES[rangeIndex]) return;  // off the edge of the radar
  int sx, sy;
  toScreen(x, y, sx, sy);
  uint16_t c = planeColour(p);

  if (SHOW_TRAILS) {  // a line behind it: where it was a minute ago
    int tx, ty;
    float minuteKm = p.kmh / 60.0f;
    float pixelsPerKm = (float)RADIUS / RANGES[rangeIndex];
    pointAt(sx, sy, p.track + 180, min(minuteKm * pixelsPerKm, 30.0f), tx, ty);
    radar.drawLine(sx, sy, tx, ty, colour(RADAR_RINGS));
  }

  if (p.kind == HELI) {  // a helicopter: a circle with a cross for the blades
    radar.drawCircle(sx, sy, 5, c);
    radar.drawLine(sx - 7, sy, sx + 7, sy, c);
    radar.drawLine(sx, sy - 7, sx, sy + 7, c);
  } else {  // a plane: an arrow (a pointy triangle) pointing the way it's flying
    float size = p.kind == HEAVY ? 9 : p.kind == LIGHT ? 5 : 7;
    int nx, ny, lx, ly, rx, ry;
    pointAt(sx, sy, p.track, size, nx, ny);              // the nose
    pointAt(sx, sy, p.track + 140, size * 0.8f, lx, ly);  // the left wing tip
    pointAt(sx, sy, p.track - 140, size * 0.8f, rx, ry);  // the right wing tip
    radar.fillTriangle(nx, ny, lx, ly, rx, ry, c);
  }

  if (!strcmp(p.id, chosen)) radar.drawCircle(sx, sy, 12, c);  // a ring round the chosen one

  if (SHOW_FLIGHT_NUMBERS && p.flight[0]) {
    radar.setTextColor(c);
    radar.setTextDatum(TL_DATUM);
    int lx = sx + 8 + 6 * strlen(p.flight) > RADAR_SIZE ? sx - 8 - 6 * (int)strlen(p.flight) : sx + 8;
    radar.drawString(p.flight, lx, sy + 4, 1);
  }
}

void drawDetails(const Plane &p) {
  // A card at the bottom of the radar, or at the top if the plane's in the bottom half.
  float x, y;
  whereNow(p, x, y);
  int sx, sy;
  toScreen(x, y, sx, sy);
  int top = sy > CY ? 4 : RADAR_SIZE - 88;
  radar.fillRoundRect(4, top, RADAR_SIZE - 8, 84, 8, TFT_BLACK);
  radar.drawRoundRect(4, top, RADAR_SIZE - 8, 84, 8, planeColour(p));
  radar.setTextDatum(TL_DATUM);

  char line[48];
  radar.setTextColor(TFT_WHITE);
  snprintf(line, sizeof line, "%s  %s", p.flight, p.owner);
  radar.drawString(line, 12, top + 6, 2);

  radar.setTextColor(colour(MIDDLE_COLOUR));
  if (p.from[0] || p.to[0])
    snprintf(line, sizeof line, "%s > %s", p.from[0] ? p.from : "?", p.to[0] ? p.to : "?");
  else
    snprintf(line, sizeof line, "Where to? Not known");
  radar.drawString(line, 12, top + 24, 2);

  radar.setTextColor(TFT_LIGHTGREY);
  radar.drawString(p.model[0] ? p.model : (p.kind == HELI ? "A helicopter" : "A plane"), 12, top + 42, 2);

  const char *way = p.climb > 300 ? " up" : p.climb < -300 ? " down" : "";  // going up or coming down
  float km = sqrtf(x * x + y * y);
  snprintf(line, sizeof line, "%d ft%s  %d km/h  %.1f km", p.feet, way, p.kmh, km);
  radar.setTextColor(TFT_WHITE);
  radar.drawString(line, 12, top + 60, 2);
}

void drawRadar() {
  radar.fillSprite(colour(RADAR_BACKGROUND));
  uint16_t rings = colour(RADAR_RINGS);

  // Three rings: a third, two thirds and all the way out, with their distances (along the
  // line to the right, just under it).
  int range = RANGES[rangeIndex];
  radar.setTextColor(rings);
  radar.setTextDatum(TR_DATUM);
  for (int i = 1; i <= 3; i++) {
    int r = RADIUS * i / 3;
    radar.drawCircle(CX, CY, r, rings);
    char km[8];
    snprintf(km, sizeof km, "%g", range * i / 3.0f > 3 ? roundf(range * i / 3.0f) : roundf(range * i * 10 / 3.0f) / 10);
    radar.drawString(km, CX + r - 2, CY + 3, 1);
  }
  radar.drawLine(CX - RADIUS, CY, CX + RADIUS, CY, rings);  // the cross
  radar.drawLine(CX, CY - RADIUS, CX, CY + RADIUS, rings);
  radar.setTextDatum(TC_DATUM);
  radar.setTextColor(colour(RADAR_SWEEP));
  radar.drawString("N", CX, 0, 2);  // north, at the top

  // The sweep: a bright line going round, with a fading tail behind it.
  float sweep = fmodf(millis() / (SWEEP_SECONDS * 1000.0f) * 360.0f, 360.0f);
  uint32_t s = RADAR_SWEEP, b = RADAR_BACKGROUND;
  for (int i = 12; i >= 0; i--) {  // the tail: older lines, dimmer
    float mix = 1.0f - i / 13.0f;  // 1 = sweep colour, 0 = background
    uint8_t r = ((b >> 16) & 0xFF) + (((s >> 16) & 0xFF) - (int)((b >> 16) & 0xFF)) * mix * 0.5f;
    uint8_t g = ((b >> 8) & 0xFF) + (((s >> 8) & 0xFF) - (int)((b >> 8) & 0xFF)) * mix * 0.5f;
    uint8_t bl = (b & 0xFF) + ((s & 0xFF) - (int)(b & 0xFF)) * mix * 0.5f;
    int ex, ey;
    pointAt(CX, CY, sweep - i * 2.5f, RADIUS, ex, ey);
    radar.drawLine(CX, CY, ex, ey, colour((r << 16) | (g << 8) | bl));
  }
  int ex, ey;
  pointAt(CX, CY, sweep, RADIUS, ex, ey);
  radar.drawLine(CX, CY, ex, ey, colour(RADAR_SWEEP));

  // Our house in the middle: a square with a roof.
  uint16_t home = colour(HOME_COLOUR);
  radar.fillRect(CX - 3, CY - 1, 7, 5, home);
  radar.fillTriangle(CX - 5, CY - 1, CX + 5, CY - 1, CX, CY - 6, home);

  for (int i = 0; i < planeCount; i++) drawPlane(planes[i]);

  Plane *p = chosen[0] ? findPlane(chosen) : nullptr;
  if (p) drawDetails(*p);

  if (!gotPlanes) {
    radar.setTextDatum(MC_DATUM);
    radar.setTextColor(TFT_WHITE);
    radar.drawString(WiFi.status() == WL_CONNECTED ? "Looking for planes..." : "Joining the Wi-Fi...", CX, CY + 40, 2);
  }
  radar.pushSprite(0, 0);
}

// ---- 6. The side panel --------------------------------------------------------------------

// The + and - buttons: where they are, so a tap can find them.
const int BTN_X = PANEL_X + 6, BTN_W = PANEL_W - 12, BTN_H = 34;
const int PLUS_Y = 150, MINUS_Y = 194;

void drawButton(int y, const char *label, bool enabled) {
  tft.fillRoundRect(BTN_X, y, BTN_W, BTN_H, 6, enabled ? colour(RADAR_RINGS) : TFT_DARKGREY);
  tft.setTextColor(TFT_WHITE);
  tft.setTextDatum(MC_DATUM);
  tft.drawString(label, BTN_X + BTN_W / 2, y + BTN_H / 2 + 1, 4);
}

void drawPanel() {
  // The panel only changes once a second or when something happens, so it's drawn straight
  // onto the screen (no sprite): just the parts that change, over their own background.
  static char lastClock[6] = "";
  static int lastCount = -1, lastRange = -1;
  static bool lastOk = false;

  struct tm now;
  char clock[6] = "--:--";
  if (getLocalTime(&now, 10)) strftime(clock, sizeof clock, "%H:%M", &now);
  if (strcmp(clock, lastClock)) {
    strcpy(lastClock, clock);
    tft.fillRect(PANEL_X, 0, PANEL_W, 34, TFT_BLACK);
    tft.setTextColor(TFT_WHITE);
    tft.setTextDatum(TC_DATUM);
    tft.drawString(clock, PANEL_X + PANEL_W / 2, 6, 4);
  }

  // How many planes are on the radar now.
  int range = RANGES[rangeIndex], count = 0;
  for (int i = 0; i < planeCount; i++) {
    float x, y;
    whereNow(planes[i], x, y);
    if (sqrtf(x * x + y * y) <= range) count++;
  }
  if (count != lastCount || piOk != lastOk) {
    lastCount = count;
    lastOk = piOk;
    tft.fillRect(PANEL_X, 40, PANEL_W, 66, TFT_BLACK);
    tft.setTextDatum(TC_DATUM);
    tft.setTextColor(piOk ? colour(MIDDLE_COLOUR) : TFT_RED);
    tft.drawString(gotPlanes ? String(count) : String("-"), PANEL_X + PANEL_W / 2, 44, 4);
    tft.setTextColor(TFT_LIGHTGREY);
    tft.drawString(count == 1 ? "plane" : "planes", PANEL_X + PANEL_W / 2, 74, 2);
    if (!piOk && gotPlanes) tft.drawString("(old)", PANEL_X + PANEL_W / 2, 90, 1);
  }

  if (range != lastRange) {
    lastRange = range;
    tft.fillRect(PANEL_X, 110, PANEL_W, 36, TFT_BLACK);
    tft.setTextColor(TFT_WHITE);
    tft.setTextDatum(TC_DATUM);
    tft.drawString(String(range) + " km", PANEL_X + PANEL_W / 2, 118, 2);
    drawButton(PLUS_Y, "+", rangeIndex < NUM_RANGES - 1);   // + sees further
    drawButton(MINUS_Y, "-", rangeIndex > 0);                // - sees closer
  }
}

// ---- 7. Touch --------------------------------------------------------------------------------

void tapped(int x, int y) {
  if (x >= PANEL_X) {  // the panel: + or -
    if (y >= PLUS_Y && y < PLUS_Y + BTN_H && rangeIndex < NUM_RANGES - 1) rangeIndex++;
    if (y >= MINUS_Y && y < MINUS_Y + BTN_H && rangeIndex > 0) rangeIndex--;
    return;
  }
  // The radar: the nearest plane to the tap, if it's close enough; otherwise close the card.
  int best = -1, bestDist = 20 * 20;  // within 20 pixels
  for (int i = 0; i < planeCount; i++) {
    float px, py;
    whereNow(planes[i], px, py);
    int sx, sy;
    toScreen(px, py, sx, sy);
    int d = (sx - x) * (sx - x) + (sy - y) * (sy - y);
    if (d < bestDist) {
      bestDist = d;
      best = i;
    }
  }
  if (best >= 0 && strcmp(planes[best].id, chosen)) {
    strlcpy(chosen, planes[best].id, sizeof chosen);
    chosenAt = millis();
  } else {
    chosen[0] = 0;
  }
}

void checkTouch() {
  static bool wasDown = false;
  bool down = touch.tirqTouched() && touch.touched();
  if (down && !wasDown) {  // only when the finger first goes down, not while it stays there
    TS_Point p = touch.getPoint();
    int x = constrain(map(p.x, TOUCH_X_MIN, TOUCH_X_MAX, 0, SCREEN_W - 1), 0, SCREEN_W - 1);
    int y = constrain(map(p.y, TOUCH_Y_MIN, TOUCH_Y_MAX, 0, SCREEN_H - 1), 0, SCREEN_H - 1);
    if (!screenOn) {  // asleep: the tap just wakes it
      wokenAt = millis();
      setBacklight(true);
    } else {
      tapped(x, y);
    }
  }
  wasDown = down;
}

// ---- 8. setup() and loop(): where it all starts -------------------------------------------

void setup() {
  Serial.begin(115200);
  Serial.println("Flight radar starting");

  tft.init();
  tft.setRotation(1);  // sideways (landscape), USB on the right
  tft.fillScreen(TFT_BLACK);
  pinMode(TFT_BL, OUTPUT);
  analogWrite(TFT_BL, BRIGHTNESS);

  radar.setColorDepth(8);  // 8-bit colour: the radar picture fits in the ESP32's memory
  if (!radar.createSprite(RADAR_SIZE, RADAR_SIZE)) Serial.println("Not enough memory for the radar!");

  touchSpi.begin(XPT_CLK, XPT_MISO, XPT_MOSI, XPT_CS);
  touch.begin(touchSpi);
  touch.setRotation(1);

  for (int i = 0; i < NUM_RANGES; i++)
    if (RANGES[i] == START_RANGE_KM) rangeIndex = i;

  WiFi.mode(WIFI_STA);
  WiFi.setHostname("flightradar");
  WiFi.begin(WIFI_SSID, WIFI_PASSWORD);
  configTzTime("GMT0BST,M3.5.0/1,M10.5.0", "pool.ntp.org", "time.google.com");  // UK time, with summer time

  ArduinoOTA.setHostname("flightradar");
  ArduinoOTA.setPassword(OTA_PASSWORD);
  ArduinoOTA.onStart([]() {
    tft.fillScreen(TFT_BLACK);
    tft.setTextColor(TFT_WHITE);
    tft.setTextDatum(MC_DATUM);
    tft.drawString("Updating...", SCREEN_W / 2, SCREEN_H / 2, 4);
  });
  ArduinoOTA.begin();
}

void loop() {
  ArduinoOTA.handle();
  checkTouch();

  // Bedtime: dark, and not asking the Pi (so it stops fetching planes too).
  bool awake = !bedtime() || (wokenAt && millis() - wokenAt < WAKE_FOR_MS);
  setBacklight(awake);
  if (!awake) {
    delay(50);
    return;
  }

  if (WiFi.status() == WL_CONNECTED && (millis() - lastAsk > ASK_EVERY_MS || lastAsk == 0)) {
    lastAsk = millis();
    askPi();
  }
  if (chosen[0] && (millis() - chosenAt > 30000 || !findPlane(chosen))) chosen[0] = 0;  // the card closes after 30 s

  drawRadar();
  drawPanel();
  delay(20);  // about 30 pictures a second
}
