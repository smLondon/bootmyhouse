// ============================================================================================
//  The car display
//
//  A CYD in the car, on a phone's hotspot, showing what's happening at home: the DOS dashboard's
//  stream (as on the office TV: the door, comings and goings, goals, travel...) as it happens,
//  with its ASCII art under a few rare lines, and the alarm. It starts with a 486's boot screen.
//
//  Every 15 seconds it asks the Pi (backend/core/car.py) for the newest 30 lines. At home it
//  asks it directly; anywhere else over the internet, through Tailscale Funnel (an ESP32 can't
//  run Tailscale, and a hotspot doesn't carry the phone's). The Pi only answers while the car
//  display is switched on on its admin page; otherwise it says "not found", and this says so.
//
//  It looks like a DOS screen, in the IBM PC's DOS font: the lines with the newest at the bottom,
//  over a C:\> prompt. A new line is typed out at the prompt, letter by letter, then "enter"
//  moves it up with the rest. Nothing needs touching while driving. Something at the door makes
//  the top strip flash red for a minute; the alarm fills the screen. A passenger can tap the top
//  half for older lines and the bottom half to come back (it comes back by itself after 30 s).
//  Holding the top strip for 2 seconds shows how it's connected (the network, the signal, the
//  Pi's answers, the mobile data it's used); a tap closes it.
//
//  With the OBD adapter in the car (src/obd.cpp), while the engine runs it's the car's gauges
//  instead, as a 1980s digital dashboard, with the house's newest line along the bottom; a tap
//  shows the house's stream for 30 s. Each trip goes to the Pi with the usual ask.
//
//  The parts of this file:
//    1. Settings and colours        4. Drawing
//    2. Wi-Fi and the clock         5. Touch
//    3. Asking the Pi               6. setup() and loop()
// ============================================================================================

#include <Arduino.h>
#include <ArduinoJson.h>
#include <ArduinoOTA.h>
#include <HTTPClient.h>
#include <Preferences.h>
#include <SPI.h>
#include <TFT_eSPI.h>
#include <WebServer.h>
#include <WiFi.h>
#include <WiFiClientSecure.h>
#include <XPT2046_Touchscreen.h>
#include <esp_system.h>
#include <time.h>

#include "ca_certs.h"
#include "ibm_vga_16.h"  // the IBM PC's DOS font (VGA 8x16)
#include "ibm_xga_20.h"  // its bigger brother (XGA 12x20), for messages and the alarm
#include "obd.h"         // the car itself, through its OBD port (src/obd.cpp)
#include "gps.h"         // the GPS on the CN1 socket (src/gps.cpp): the route of each trip
#include "secrets.h"

// ---- 1. Settings and colours ---------------------------------------------------------------

const int SCREEN_W = 320, SCREEN_H = 240;
const int BAR_H = 28;                  // the strip along the top: clock, armed or not, signal
const int ROW_H = 16;                  // a line of DOS letters
const int ROWS = (SCREEN_H - BAR_H - 2) / ROW_H;  // 13 on the screen
const int COLS = (SCREEN_W - 8) / 8;   // 39 letters to a line
#define PROMPT "C:\\>"
const unsigned long TYPE_MS = 45;      // a letter about this often (a little uneven, like typing)
const unsigned long ENTER_MS = 600;    // a typed line waits this long before "enter"
const int TYPE_MAX = 5;                // more new lines than this at once: the older ones just appear

// The letters: the IBM PC's DOS fonts. SMALL is VGA 8 x 16 at its own size; BIG is XGA 12 x 20
// (the newest line, messages); CLOCK is VGA with every pixel doubled (16 x 32). TINY is the
// screen's own 6 x 8 letters, for the falling code.
const int TINY = 1, SMALL = 2, BIG = 4, CLOCK = 5;

const unsigned long ASK_EVERY_MS = 15000;
const unsigned long FLASH_FOR_MS = 60000;  // the door: the top flashes for a minute
const unsigned long OLD_AFTER_MS = 60000;  // no answer for a minute: the signal shows amber
const unsigned long PAGE_BACK_MS = 30000;  // an older page goes back to the newest after this
const unsigned long RESTART_AFTER_MS = 10 * 60000;  // on a Wi-Fi but no answer at all for 10 min: start again

// Brightness: full by day; dimmer in the dark so it doesn't dazzle (0 to 255).
const int DAY_BRIGHTNESS = 255, NIGHT_BRIGHTNESS = 70;
const int NIGHT_FROM_HOUR = 17, NIGHT_TO_HOUR = 7;

#define XPT_CLK 25
#define XPT_MISO 39
#define XPT_MOSI 32
#define XPT_CS 33
#define XPT_IRQ 36
const int TOUCH_X_MIN = 200, TOUCH_X_MAX = 3700, TOUCH_Y_MIN = 240, TOUCH_Y_MAX = 3800;

constexpr uint16_t colour(uint32_t rgb) {
  return ((rgb >> 8) & 0xF800) | ((rgb >> 5) & 0x07E0) | ((rgb & 0xFF) >> 3);
}
// Green on black, like the film The Matrix. Red is kept for the door and the alarm, so they still
// stand out. The pictures have 16 colours each (memory: Bluetooth, Wi-Fi and HTTPS need the rest),
// so every colour drawn in one is in its palette below (another comes out as the nearest there).
const uint16_t BG = colour(0x000000), BAR_BG = colour(0x002400);
const uint16_t INK = colour(0x24FF55), MUTED = colour(0x00B600), FAINT = colour(0x004900);
const uint16_t GOOD = colour(0x00FF00), WARN = colour(0xFFB600), BAD = colour(0xFF2400);
const uint16_t DOT_PEOPLE = colour(0x92FF55), DOT_HOUSE = colour(0x00DB00), DOT_OTHER = colour(0x009200), ALERT = colour(0xFF6D55);
const uint16_t ARMED_OFF = colour(0x00DBAA);  // the top strip's "Disarmed"/"Home" pill
// The car's gauges (an 80s digital dash: amber, with unlit segments showing faintly)
const uint16_t AMBER = colour(0xFFB600), AMBER_DIM = colour(0x492400), LABEL = colour(0xB66D00);
const uint16_t DIGIT_OFF = colour(0x2E1700);  // the speed's unlit segments: fainter than the bars', so the lit ones stand out
const uint16_t GREEN_DIM = colour(0x004900), RED_DIM = colour(0x490000), COLD = colour(0x24B6FF);

// A picture with a palette of 16: drawn with the usual colours, kept as 4 bits a pixel (a quarter of
// the full colour picture's memory). Each colour is turned into its place in the palette as it's drawn.
class PaletteSprite : public TFT_eSprite {
 public:
  PaletteSprite(TFT_eSPI *tft, const uint16_t *pal, uint8_t n) : TFT_eSprite(tft), pal(pal), n(n) {}
  bool make(int w, int h) {
    setColorDepth(4);
    if (!createSprite(w, h)) return false;
    uint16_t full[16] = {0};
    for (int i = 0; i < n && i < 16; i++) full[i] = pal[i];
    createPalette(full, 16);
    return true;
  }
  uint8_t index(uint32_t c) const {  // its place in the palette (a number under 16 is one already: 0 is black)
    if (c < 16) return c;
    for (uint8_t i = 0; i < n; i++)
      if (pal[i] == c) return i;
    int best = 0;
    long bestD = 1L << 30;
    for (uint8_t i = 0; i < n; i++) {  // not in it: the nearest
      long dr = ((c >> 11) & 31) - ((pal[i] >> 11) & 31), dg = ((c >> 5) & 63) / 2 - ((pal[i] >> 5) & 63) / 2, db = (c & 31) - (pal[i] & 31);
      long d = dr * dr + dg * dg + db * db;
      if (d < bestD) bestD = d, best = i;
    }
    return best;
  }
  void drawPixel(int32_t x, int32_t y, uint32_t c) override { TFT_eSprite::drawPixel(x, y, index(c)); }
  void drawChar(int32_t x, int32_t y, uint16_t ch, uint32_t c, uint32_t bg, uint8_t size) override {
    TFT_eSprite::drawChar(x, y, ch, index(c), index(bg), size);
  }
  int16_t drawChar(uint16_t ch, int32_t x, int32_t y, uint8_t font) override {
    uint32_t fg = textcolor, bg = textbgcolor;  // set through setTextColor, with the usual colours
    textcolor = index(fg), textbgcolor = index(bg);
    int16_t w = TFT_eSprite::drawChar(ch, x, y, font);
    textcolor = fg, textbgcolor = bg;
    return w;
  }
  int16_t drawChar(uint16_t ch, int32_t x, int32_t y) override { return drawChar(ch, x, y, textfont); }
  void drawLine(int32_t xs, int32_t ys, int32_t xe, int32_t ye, uint32_t c) override { TFT_eSprite::drawLine(xs, ys, xe, ye, index(c)); }
  void drawFastVLine(int32_t x, int32_t y, int32_t h, uint32_t c) override { TFT_eSprite::drawFastVLine(x, y, h, index(c)); }
  void drawFastHLine(int32_t x, int32_t y, int32_t w, uint32_t c) override { TFT_eSprite::drawFastHLine(x, y, w, index(c)); }
  void fillRect(int32_t x, int32_t y, int32_t w, int32_t h, uint32_t c) override { TFT_eSprite::fillRect(x, y, w, h, index(c)); }
  // Not the library's own: with a viewport taller than the picture (drawing a half, drawBody()) its
  // quick fill sizes by the viewport and runs past the picture's memory. This one's clipped.
  void fillSprite(uint32_t c) { TFT_eSprite::fillRect(0, 0, width(), height(), index(c)); }

 private:
  const uint16_t *pal;
  uint8_t n;
};

// Black first: 0 is black either way.
const uint16_t CANVAS_PALETTE[16] = {BG, INK, MUTED, FAINT, GOOD, AMBER, BAD, DOT_PEOPLE,
                                     DOT_HOUSE, DOT_OTHER, AMBER_DIM, LABEL, DIGIT_OFF, RED_DIM, COLD, ALERT};
const uint16_t BAR_PALETTE[] = {BG, BAR_BG, INK, MUTED, GOOD, WARN, BAD, ARMED_OFF};

// The dot beside each line: green, in a few shades by kind; red for the door and the alarm.
uint16_t catColour(const char *c) {
  if (!strcmp(c, "security")) return BAD;
  if (!strcmp(c, "people")) return DOT_PEOPLE;
  if (!strcmp(c, "lights") || !strcmp(c, "heating")) return DOT_HOUSE;
  return DOT_OTHER;
}

TFT_eSPI tft;
PaletteSprite canvas(&tft, CANVAS_PALETTE, 16);  // everything under the top strip is drawn here, then shown in one go
PaletteSprite bar(&tft, BAR_PALETTE, sizeof BAR_PALETTE / sizeof BAR_PALETTE[0]);  // the top strip, the same way
WebServer web(80);         // a screenshot, at home: http://carscreen.local/screen.bmp?key=OTA_PASSWORD
SPIClass touchSpi(VSPI);
XPT2046_Touchscreen touch(XPT_CS, XPT_IRQ);

// ---- What the Pi sent -----------------------------------------------------------------------

struct Line {
  char w[12];    // when: "14:02", or "Mon 21:10"
  char c[12];    // the kind: security, people, lights...
  char x[116];   // what happened
  uint8_t alert; // 1: the door, the alarm or a critical warning (red); 2: a warning (amber)
  char r[12];    // its ASCII art: a picture ("bell", "goal"...) or a word in big letters ("SUNDAY")
};
const int MAX_LINES = 30;
Line lines[MAX_LINES];
int lineCount = 0;
char version[16] = "";     // the Pi's name for what we have: it says "same" if nothing's new
char house[16] = "";       // Armed, Night mode, Disarmed
char alarmText[96] = "";       // the alarm, when it's going off
bool gotLines = false;

enum State { S_JOINING, S_ASKING, S_OK, S_OFF, S_NO_ANSWER };
State state = S_JOINING;
unsigned long answeredAt = 0;  // the Pi's last answer (millis)
int pending = 0;               // the newest lines not typed yet (the oldest of them is being typed)
int typed = 0;                 // letters of it typed so far
unsigned long typedAt = 0, typedDoneAt = 0, blinkAt = 0;
bool cursorOn = true;
unsigned long flashUntil = 0;
int scrollRows = 0;            // a passenger looking back: rows up from the bottom
unsigned long scrolledAt = 0;
// For the info screen (hold the top strip)
bool infoOpen = false;
unsigned long infoAt = 0;
const unsigned long INFO_FOR_MS = 30000;
const unsigned long HOLD_MS = 2000;
unsigned long asks = 0, fails = 0;   // since it started
int lastCode = 0;                    // the Pi's last answer: 200, 404, or the HTTP library's (negative) error
uint32_t dataBytes = 0;              // about how much mobile data (or Wi-Fi) it's used since it started
bool redraw = true;

// ---- 2. Wi-Fi and the clock -----------------------------------------------------------------

bool atHome() { return WiFi.status() == WL_CONNECTED && WiFi.SSID() == HOME_WIFI_SSID; }

bool dark() {
  struct tm now;
  if (!getLocalTime(&now, 5)) return false;
  return now.tm_hour >= NIGHT_FROM_HOUR || now.tm_hour < NIGHT_TO_HOUR;
}

// The networks it knows: home first, then the two phones' hotspots. Each time it isn't on one, it
// scans and tries every one it can see, strongest first. (The Wi-Fi library's own chooser only
// ever tried the strongest, so with home in range and refusing it, or with no internet, it never
// got to a hotspot.) One that refuses it, or that it joins but the Pi doesn't answer on for 45
// seconds (three asks), is skipped for 10 minutes. Names match whatever the capitals or the apostrophe:
// iPhones use a typographer's one (’), easy to type as '.
struct Known {
  const char *label, *ssid, *password;
  int rssi;                  // in the last scan; 0: not seen
  unsigned long skipUntil;
  char why[24];              // the last time it didn't work, and why ("password? 23:41")
  bool beenOn;               // it's let us on since we started (so its password's right)
  String scanName;           // as the last scan saw it: its exact name, strongest access point, channel
  uint8_t bssid[6];
  int channel;
};
Known known[] = {{"home", HOME_WIFI_SSID, HOME_WIFI_PASSWORD, 0, 0, "", false},
                 {"Android", HOTSPOT1_SSID, HOTSPOT1_PASSWORD, 0, 0, "", false},
                 {"iPhone", HOTSPOT2_SSID, HOTSPOT2_PASSWORD, 0, 0, "", false}};

// Each try is followed through the Wi-Fi events, which only count once it's started: WiFi.status()
// keeps the last network's "failed" until the next one answers, so a refusal from (blocked) home
// read as every hotspot refusing too (23 Dec 2026).
volatile bool trying = false, gotIp = false;
volatile uint8_t lastReason = 0, refusals = 0;

volatile int droppedReason = -1, droppedNet = -1;  // the network let go of us (noted in loop(): see addDrop)
extern int joined;

void onWifiEvent(arduino_event_id_t event, arduino_event_info_t info) {
  if (!trying && event == ARDUINO_EVENT_WIFI_STA_DISCONNECTED && joined >= 0 && droppedReason < 0 &&
      info.wifi_sta_disconnected.reason != WIFI_REASON_ASSOC_LEAVE) {  // ASSOC_LEAVE: our own goodbye
    droppedNet = joined;
    droppedReason = info.wifi_sta_disconnected.reason;
  }
  if (!trying) return;
  if (event == ARDUINO_EVENT_WIFI_STA_GOT_IP) gotIp = true;
  if (event == ARDUINO_EVENT_WIFI_STA_DISCONNECTED && info.wifi_sta_disconnected.reason != WIFI_REASON_ASSOC_LEAVE) {
    lastReason = info.wifi_sta_disconnected.reason;
    refusals++;
  }
}

// Why a network wouldn't have it, in a few words (the Wi-Fi driver's reason codes)
// (A network that's let us on before can't have the wrong password: a failed handshake there is it
// being blocked, as the home mesh does to a blocked device.)
String whyNot(uint8_t reason, bool joinedNoIp, bool beenOn) {
  if (joinedNoIp) return "no IP";
  switch (reason) {
    case 0: return "no reply";
    case WIFI_REASON_4WAY_HANDSHAKE_TIMEOUT:
    case WIFI_REASON_AUTH_FAIL:
    case WIFI_REASON_HANDSHAKE_TIMEOUT:
    case WIFI_REASON_MIC_FAILURE: return beenOn ? "blocked?" : "password?";
    case WIFI_REASON_NO_AP_FOUND: return "gone";
    case WIFI_REASON_AUTH_EXPIRE:
    case WIFI_REASON_AUTH_LEAVE:
    case WIFI_REASON_ASSOC_EXPIRE:
    case WIFI_REASON_ASSOC_TOOMANY:
    case WIFI_REASON_NOT_AUTHED:
    case WIFI_REASON_NOT_ASSOCED:
    case WIFI_REASON_ASSOC_FAIL: return "refused " + String(reason);
    default: return "failed " + String(reason);
  }
}
const int KNOWN = sizeof known / sizeof known[0];
const unsigned long SKIP_MS = 10 * 60000, NO_PI_MS = 45000, JOIN_MS = 12000, HOME_LOOK_MS = 5 * 60000;
int joined = -1;                 // which one it's on
unsigned long joinedAt = 0;

String sameName(String s) {
  s.replace("\xE2\x80\x99", "'");
  s.replace("\xE2\x80\x98", "'");
  s.toLowerCase();
  return s;
}

void noteWifi(const String &what, int i) {
  struct tm now;
  char hhmm[6] = "";
  if (getLocalTime(&now, 5)) strftime(hhmm, sizeof hhmm, "%H:%M", &now);
  snprintf(known[i].why, sizeof known[i].why, "%s %s", what.c_str(), hhmm);
  Serial.printf("Wi-Fi: %s %s\n", known[i].label, known[i].why);
}

// ---- The Wi-Fi drop record (1 Jan 2027) -----------------------------------------------------------
// The last few times the connection went: the network let go of us (with the driver's reason: 200
// is its beacon lost, the signal gone), the Pi didn't answer for 45 s while on it, an ask failed with
// the Wi-Fi still up (the phone's mobile data, most likely), and each start (with why: a restart, a
// crash, a power dip). Kept in flash, so a restart doesn't lose them, and sent to the Pi with the
// next ask (data/car_wifi.jsonl there), which says how many it took; those are then forgotten.
enum DropKind : uint8_t { D_DROP = 1, D_NO_PI, D_ASK_FAILED, D_START };
struct Drop {
  uint32_t t;   // when (0: the clock wasn't set yet)
  uint32_t up;  // seconds since starting
  int16_t r;    // the reason: Wi-Fi driver's, HTTP's (negative: no connection...), or esp_reset_reason()
  int8_t rssi;  // the signal just before (dBm; 0: unknown)
  uint8_t kind, net;
};
const int DROPS_MAX = 12;
Drop drops[DROPS_MAX];
int dropCount = 0, dropsSent = 0;
int8_t lastRssi = 0;
Preferences dropPrefs;

void saveDrops() { dropPrefs.putBytes("d", drops, dropCount * sizeof(Drop)); }

void loadDrops() {
  dropPrefs.begin("wifilog", false);
  size_t n = dropPrefs.getBytesLength("d");
  dropCount = min((int)(n / sizeof(Drop)), DROPS_MAX);
  if (dropCount) dropPrefs.getBytes("d", drops, dropCount * sizeof(Drop));
}

void addDrop(uint8_t kind, int r, int net) {
  if (dropCount == DROPS_MAX) {  // full: the oldest goes
    memmove(drops, drops + 1, (DROPS_MAX - 1) * sizeof(Drop));
    dropCount--;
    dropsSent = max(0, dropsSent - 1);
  }
  time_t now = time(nullptr);
  drops[dropCount++] = {now > 1700000000 ? (uint32_t)now : 0, millis() / 1000, (int16_t)r, lastRssi, kind, (uint8_t)(net < 0 ? 255 : net)};
  saveDrops();
  Serial.printf("Wi-Fi record: kind %d, reason %d, network %d, %d dBm\n", kind, r, net, lastRssi);
}

// The Pi took the first n: they're forgotten
void dropsTaken(int n) {
  n = min(n, dropCount);
  if (n <= 0) return;
  memmove(drops, drops + n, (dropCount - n) * sizeof(Drop));
  dropCount -= n;
  saveDrops();
}

String dropsJson() {
  const char *kinds[] = {"", "dropped", "no Pi", "ask failed", "start"};
  String s = "[";
  for (int i = 0; i < dropCount; i++) {
    const char *net = drops[i].net < KNOWN ? known[drops[i].net].label : "";
    s += String(i ? "," : "") + "{\"t\":" + drops[i].t + ",\"up\":" + drops[i].up + ",\"k\":\"" + kinds[drops[i].kind] +
         "\",\"net\":\"" + net + "\",\"r\":" + drops[i].r + ",\"rssi\":" + drops[i].rssi + "}";
  }
  return s + "]";
}

// Scans, noting each known network's signal and where to find it. False if the scan failed.
bool scanKnown() {
  int n = WiFi.scanNetworks();
  if (n < 0) return false;
  for (int k = 0; k < KNOWN; k++) known[k].rssi = 0;
  for (int i = 0; i < n; i++) {
    String name = WiFi.SSID(i);
    for (int k = 0; k < KNOWN; k++) {
      if (!strlen(known[k].ssid) || sameName(name) != sameName(known[k].ssid)) continue;
      if (!known[k].rssi || WiFi.RSSI(i) > known[k].rssi) {  // the strongest of its access points (the mesh has several)
        known[k].rssi = WiFi.RSSI(i);
        known[k].scanName = name;
        memcpy(known[k].bssid, WiFi.BSSID(i), 6);
        known[k].channel = WiFi.channel(i);
      }
    }
  }
  WiFi.scanDelete();
  redraw = true;  // the "Seen" lines
  return true;
}

// Tries one network (as the last scan found it). On failure it's skipped for 10 minutes.
bool tryJoin(int k) {
  WiFi.disconnect();
  delay(200);  // the last try's goodbye (its events) out of the way first
  lastReason = refusals = 0;
  gotIp = false;
  trying = true;
  WiFi.begin(known[k].scanName.c_str(), known[k].password, known[k].channel, known[k].bssid);
  unsigned long start = millis();
  // The driver tries a second time by itself after a first refusal: wait for an address, two refusals, or 12 s
  while (!gotIp && refusals < 2 && millis() - start < JOIN_MS) delay(20);
  bool linked = WiFi.isConnected() || WiFi.status() == WL_IDLE_STATUS;  // on it, but no address (DHCP)
  trying = false;
  if (gotIp) {
    joined = k;
    joinedAt = millis();
    known[k].why[0] = 0;
    known[k].beenOn = true;
    Serial.printf("Joined %s (%d dBm)\n", WiFi.SSID().c_str(), WiFi.RSSI());
    state = S_ASKING;
    redraw = true;
    return true;
  }
  WiFi.disconnect();
  known[k].skipUntil = millis() + SKIP_MS;
  noteWifi(whyNot(lastReason, !lastReason && linked, known[k].beenOn), k);
  return false;
}

void keepWifi() {
  static unsigned long lastTry = 0, lastHomeLook = 0;
  if (WiFi.status() == WL_CONNECTED) {
    // On a network but the Pi hasn't answered for 45 s, three asks (blocked, or no internet): try another
    if (joined >= 0 && millis() - joinedAt > NO_PI_MS && (answeredAt < joinedAt || millis() - answeredAt > NO_PI_MS)) {
      known[joined].skipUntil = millis() + SKIP_MS;
      noteWifi("no Pi", joined);
      addDrop(D_NO_PI, 0, joined);
      WiFi.disconnect();
      joined = -1;
      return;
    }
    // On a hotspot: every 5 minutes, look for home, and go back to it if it's there (and not being
    // skipped). If home won't have it, it's skipped, and the next pass rejoins a hotspot.
    if (joined > 0 && strlen(known[0].ssid) && millis() - lastHomeLook > HOME_LOOK_MS) {
      lastHomeLook = millis();
      if (scanKnown() && known[0].rssi && millis() >= known[0].skipUntil) {
        Serial.println("Home's in range: going back to it");
        if (!tryJoin(0)) joined = -1;
      }
    }
    return;
  }
  joined = -1;
  if (state != S_JOINING) {
    state = S_JOINING;
    redraw = true;
  }
  if (millis() - lastTry < 4000 && lastTry) return;
  lastTry = millis();
  if (!scanKnown()) return;

  // Those seen and not being skipped, strongest first; if every one seen is being skipped, all of them
  int order[KNOWN], count = 0;
  for (int pass = 0; pass < 2 && !count; pass++)
    for (int k = 0; k < KNOWN; k++)
      if (known[k].rssi && (pass || millis() >= known[k].skipUntil)) order[count++] = k;
  for (int a = 0; a < count; a++)
    for (int b = a + 1; b < count; b++)
      if (known[order[b]].rssi > known[order[a]].rssi) std::swap(order[a], order[b]);
  for (int o = 0; o < count; o++)
    if (tryJoin(order[o])) return;
}

// What the last scan found, and the last time each didn't work: "Android -61 password? 23:41".
String seenText(int k) {
  return String(known[k].label) + " " + (known[k].rssi ? String(known[k].rssi) : String("not seen")) + (known[k].why[0] ? String(" ") + known[k].why : String(""));
}

// ---- 3. Asking the Pi -----------------------------------------------------------------------

WiFiClient plainClient;
WiFiClientSecure secureClient;
HTTPClient http;

// A line as it's matched against last time: a spell of movement's "(to 14:20)" grows as it
// goes on, and isn't a new line.
String lineKey(const Line &l) {
  String x(l.x);
  int to = x.lastIndexOf(" (to ");
  if (to > 0 && x.endsWith(")")) x = x.substring(0, to);
  return String(l.w) + "|" + x;
}

// The lines before the one that was the newest are new: they're typed out. If that one's gone
// (tidied away), nothing is: they just appear.
void noteNew(const Line &oldTop, bool hadOld) {
  if (!hadOld) return;  // just started: nothing counts as new
  String key = lineKey(oldTop);
  int n = 0;
  while (n < lineCount && lineKey(lines[n]) != key) n++;
  if (n == lineCount) {
    pending = typed = 0;
    return;
  }
  if (n == 0) return;
  for (int i = 0; i < n; i++)
    if (lines[i].alert == 1) flashUntil = millis() + FLASH_FOR_MS;
  int was = pending;
  pending = min(min(pending + n, TYPE_MAX), lineCount);
  if (pending < was + n) typed = 0;  // more than TYPE_MAX came: start the oldest typed one afresh
  scrollRows = 0;
}

// With the usual ask, while it can see the car: how things are now, and the oldest finished trip
// (the Pi answers "got" with its id once it's kept it; providers/trips.py). Asked as a POST then.
String tripPath, tripId;
// What the Pi says about the car (providers/trips.py for_display): its fuel (older cars don't say),
// km per 1% of fuel (for the range), and when fuel's low, the cheapest forecourt near home.
float kmPerPct = NAN;
char fillTip[48] = "";

void carExtras(JsonDocument &doc) {
  if (doc["fuel"].is<const char *>()) obdSetFuel(doc["fuel"] == "petrol");
  kmPerPct = doc["km_pct"].is<float>() ? doc["km_pct"].as<float>() : NAN;
  strlcpy(fillTip, doc["fill"] | "", sizeof fillTip);
}

String carBody() {
  bool live = obd.linked && obd.carAwake;
  String trip, path, id;
  bool haveTrip = tripNext(path, trip, id);
  dropsSent = dropCount;
  if (!live && !haveTrip && !dropsSent) return "";
  tripPath = haveTrip ? path : "";
  tripId = haveTrip ? id : "";
  // Added piece by piece into one string, sized first: a trip with its route is ~10 KB, and
  // memory's short while HTTPS and Bluetooth are both going
  String liveJson = live ? obdLiveJson() : String(), wifi = dropsSent ? dropsJson() : String();
  String body;
  body.reserve(trip.length() + liveJson.length() + wifi.length() + 40);
  body = "{";
  if (live) body += "\"live\":", body += liveJson;
  if (haveTrip) body += live ? ",\"trip\":" : "\"trip\":", body += trip;
  trip = String();
  if (dropsSent) body += live || haveTrip ? ",\"wifi\":" : "\"wifi\":", body += wifi;
  body += "}";
  return body;
}

volatile bool netBusy = false, updating = false;  // for the Bluetooth search (src/obd.cpp): the radio's shared
unsigned long awayTestUntil = 0;  // /obd?away=N: ask the Pi the car's way (HTTPS through the Funnel) for N seconds, as a test

void askPi() {
  bool home = atHome() && (long)(millis() - awayTestUntil) >= 0;
  String url = String(home ? HOME_URL : AWAY_URL) + "?v=" + version;
  String body = carBody();
  netBusy = true;  // no Bluetooth search till it's done
  struct Done { ~Done() { netBusy = false; } } done;
  if (home)
    http.begin(plainClient, url);
  else
    http.begin(secureClient, url);
  http.setReuse(true);  // keep the connection: over mobile data a new HTTPS handshake each time costs more than the answer
  http.setTimeout(8000);
  http.setConnectTimeout(8000);
  http.addHeader("Authorization", String("Bearer ") + CAR_TOKEN);
  bool fresh = !(home ? (WiFiClient &)plainClient : (WiFiClient &)secureClient).connected();
  int code;
  if (body.length()) {
    http.addHeader("Content-Type", "application/json");
    code = http.POST(body);
    dataBytes += body.length();
  } else {
    code = http.GET();
  }
  State was = state;
  asks++;
  lastCode = code;
  // About what it costs: the request and the answer's headers, the answer, and a new connection's handshake
  // (TLS with the certificates: about 5 KB; a plain one at home: a few packets).
  dataBytes += 600 + max(http.getSize(), 0) + (fresh ? (home ? 200 : 5000) : 0);
  static bool askedOk = true;  // only the first failure after a success goes in the record
  if (WiFi.status() == WL_CONNECTED) lastRssi = WiFi.RSSI();
  if (code == 200 || code == 404) askedOk = true;
  else if (askedOk) askedOk = false, addDrop(D_ASK_FAILED, code, joined);
  if (code == 200) {
    JsonDocument doc;
    DeserializationError err = deserializeJson(doc, http.getStream());
    if (err) {
      Serial.printf("Couldn't read the answer: %s\n", err.c_str());
      state = S_NO_ANSWER;
      fails++;
    } else if (doc["off"]) {  // switched off, but at home it still takes the car's trips
      dropsTaken(min((int)(doc["wifi_got"] | 0), dropsSent));
      carExtras(doc);
      if (tripPath.length() && tripId == (doc["got"] | "")) tripDone(tripPath);
      state = S_OFF;
      gotLines = false;
      lineCount = 0;
      version[0] = 0;
      answeredAt = millis();
    } else {
      carExtras(doc);
      if (tripPath.length() && tripId == (doc["got"] | "")) tripDone(tripPath);
      dropsTaken(min((int)(doc["wifi_got"] | 0), dropsSent));
      state = S_OK;
      answeredAt = millis();
      if (!doc["same"]) {
        Line oldTop = lineCount ? lines[0] : Line{};
        bool hadOld = gotLines && lineCount;
        strlcpy(version, doc["v"] | "", sizeof version);
        strlcpy(house, doc["house"] | "", sizeof house);
        strlcpy(alarmText, doc["alarm"] | "", sizeof alarmText);
        lineCount = 0;
        for (JsonObjectConst e : doc["events"].as<JsonArrayConst>()) {
          if (lineCount >= MAX_LINES) break;
          Line &l = lines[lineCount++];
          strlcpy(l.w, e["w"] | "", sizeof l.w);
          strlcpy(l.c, e["c"] | "", sizeof l.c);
          strlcpy(l.x, e["x"] | "", sizeof l.x);
          l.alert = e["a"] | 0;
          strlcpy(l.r, e["r"] | "", sizeof l.r);
        }
        noteNew(oldTop, hadOld);
        gotLines = true;
        redraw = true;
      }
    }
  } else if (code == 404) {
    state = S_OFF;  // switched off on the admin page (or the key's wrong: the Pi says the same)
    gotLines = false;
    lineCount = 0;
    version[0] = 0;
    answeredAt = millis();
  } else {
    Serial.printf("The Pi said %d (%s)\n", code, http.errorToString(code).c_str());
    state = S_NO_ANSWER;
    fails++;
  }
  http.end();
  if (state == S_NO_ANSWER) (home ? (WiFiClient &)plainClient : (WiFiClient &)secureClient).stop();  // start afresh next time
  if (state != was) redraw = true;
}

// ---- 4. Drawing -------------------------------------------------------------------------------

// Choose the letters, then draw or measure with them.
void useFont(TFT_eSPI &g, int font) {
  if (font == TINY) {
    g.setTextFont(1);
    g.setTextSize(1);
  } else if (font == BIG) {
    g.setFreeFont(&IBM_XGA_20);
    g.setTextSize(1);
  } else {
    g.setFreeFont(&IBM_VGA_16);
    g.setTextSize(font == CLOCK ? 2 : 1);
  }
}
void text(TFT_eSPI &g, const String &s, int x, int y, int font) {
  useFont(g, font);
  g.drawString(s, x, y);
  if (font == BIG) g.drawString(s, x + 1, y);  // twice, a pixel apart: bold, like the VGA letters' thick strokes
}
int width(TFT_eSPI &g, const String &s, int font) {
  useFont(g, font);
  return g.textWidth(s);
}

// Fit text into a width, cutting it with ".." if it doesn't: the one-line rows.
String fit(const char *words, int maxW, int font) {
  String s(words);
  if (width(canvas, s, font) <= maxW) return s;
  while (s.length() > 1 && width(canvas, s + "..", font) > maxW) s.remove(s.length() - 1);
  return s + "..";
}

// Up to two lines of big text, broken between words: the newest line.
void drawWrapped(const char *words, int x, int y, int maxW, int font, int lineH) {
  String rest(words), line;
  for (int n = 0; n < 2 && rest.length(); n++) {
    int cut = rest.length();
    while (cut > 0 && width(canvas, rest.substring(0, cut), font) > maxW) {
      int sp = rest.lastIndexOf(' ', cut - 1);
      cut = sp > 0 ? sp : cut - 1;
    }
    if (cut <= 0) cut = 1;
    line = rest.substring(0, cut);
    rest = rest.substring(cut);
    rest.trim();
    if (n == 1 && rest.length()) line = fit((line + " " + rest).c_str(), maxW, font);
    text(canvas, line, x, y + n * lineH, font);
  }
}

void drawMessage(const char *big, const char *small1, const char *small2) {
  canvas.fillSprite(BG);
  canvas.setTextDatum(MC_DATUM);
  canvas.setTextColor(INK);
  text(canvas, big, SCREEN_W / 2, 70, BIG);
  canvas.setTextColor(MUTED);
  if (small1) text(canvas, small1, SCREEN_W / 2, 110, SMALL);
  if (small2) text(canvas, small2, SCREEN_W / 2, 130, SMALL);
}

// ---- The logbook, as on a DOS screen ----------------------------------------------------------
// Oldest at the top, newest at the bottom, over a C:\> prompt with a blinking cursor. A new line
// is typed out at the prompt a letter at a time, then "enter" moves it up with the rest. Every
// letter is 8 pixels wide, so a line is 39 letters; longer ones wrap between words, as DOS did.

struct Row {
  String s;       // the letters
  uint8_t dim;    // how many at the start are the time (drawn dim)
  uint8_t alert;  // 1: red, 2: amber (as Line)
  bool prompt;    // the C:\> line
  int8_t art;     // a row of a line's ASCII art: the line's number (-1: an ordinary row)
  uint8_t artPart;  // which of the art's rows
};
const int MAX_ROWS = MAX_LINES * 6 + 4;
Row rows[MAX_ROWS];
int rowCount = 0;

// One line of the logbook (or the prompt) into rows of COLS letters, broken between words.
void addRows(const String &all, int dim, uint8_t alert, bool prompt) {
  String rest = all;
  bool first = true;
  do {
    String part;
    if ((int)rest.length() <= COLS) {
      part = rest;
      rest = "";
    } else {
      int cut = rest.lastIndexOf(' ', COLS);
      if (cut <= 0) cut = COLS;  // one long word: break it
      part = rest.substring(0, cut);
      rest = rest.substring(cut);
      rest.trim();
    }
    if (rowCount < MAX_ROWS) rows[rowCount++] = {part, (uint8_t)(first ? dim : 0), alert, prompt && first, -1, 0};
    first = false;
  } while (rest.length());
}

String lineText(const Line &l) { return l.w[0] ? String(l.w) + " " + l.x : String(l.x); }
String typedLine() { return pending > 0 ? lineText(lines[pending - 1]) : String(); }

// ---- ASCII art, under a few rare lines (as on the DOS dashboard) ------------------------------
// The Pi says which (backend/core/stream.py art()): a picture, or a word in big letters. Drawn in
// blocks rather than letters ('#' a block of ART_PX pixels): crisper on this screen than block
// characters, which the DOS font here doesn't have anyway.
const int ART_PX = 4;
struct Picture { const char *name; uint8_t h; const char *const *rows; };
const char *const PIC_BELL[] = {".....#.....", "....###....", "...#####...", "..#######..", "..#######..", "..#######..", "..#######..", ".#########.", "###########", "...........", ".....#....."};
const char *const PIC_WICKET[] = {"..##.....##..", ".......##....", ".............", ".#....#....#.", ".#....#....#.", ".#....#....#.", ".#....#....#.", ".#....#....#.", ".#....#....#.", "#############"};
const char *const PIC_CAKE[] = {"...#..#..#...", "...#..#..#...", "..#########..", "..#.......#..", "..#########..", ".###########.", ".#.#.#.#.#.#.", ".#.........#.", ".###########."};
const char *const PIC_BIN[] = {"#########", ".#######.", ".#.....#.", ".#.....#.", ".#.###.#.", ".#.....#.", ".#.....#.", ".#######.", "..#...#.."};
const char *const PIC_RAIN[] = {".....#####.....", "...#########...", "..###########..", ".#############.", ".#############.", "...............", "..#...#...#....", ".#...#...#...#.", "#...#...#...#..", "...#...#...#..."};
const char *const PIC_MOON[] = {"....####.....", "..###........", ".###.....#...", ".##.....###..", ".##......#...", ".##..........", ".###.........", "..###........", "....####....."};
const char *const PIC_BALL[] = {".###.", "#.#.#", "##.##", "#.#.#", ".###."};
const Picture PICTURES[] = {{"bell", 11, PIC_BELL}, {"wicket", 10, PIC_WICKET}, {"cake", 9, PIC_CAKE},
                            {"bin", 9, PIC_BIN}, {"rain", 10, PIC_RAIN}, {"moon", 9, PIC_MOON}};
// Big letters: a 5 x 5 font
struct Glyph { char c; const char *rows[5]; };
const Glyph GLYPHS[] = {
    {'A', {".###.", "#...#", "#####", "#...#", "#...#"}}, {'D', {"####.", "#...#", "#...#", "#...#", "####."}},
    {'E', {"#####", "#....", "####.", "#....", "#####"}}, {'F', {"#####", "#....", "####.", "#....", "#...."}},
    {'G', {".####", "#....", "#..##", "#...#", ".###."}}, {'H', {"#...#", "#...#", "#####", "#...#", "#...#"}},
    {'I', {"#####", "..#..", "..#..", "..#..", "#####"}}, {'L', {"#....", "#....", "#....", "#....", "#####"}},
    {'M', {"#...#", "##.##", "#.#.#", "#...#", "#...#"}}, {'N', {"#...#", "##..#", "#.#.#", "#..##", "#...#"}},
    {'O', {".###.", "#...#", "#...#", "#...#", ".###."}}, {'R', {"####.", "#...#", "####.", "#..#.", "#...#"}},
    {'S', {".####", "#....", ".###.", "....#", "####."}}, {'T', {"#####", "..#..", "..#..", "..#..", "..#.."}},
    {'U', {"#...#", "#...#", "#...#", "#...#", ".###."}}, {'W', {"#...#", "#...#", "#.#.#", "##.##", "#...#"}},
    {'Y', {"#...#", ".#.#.", "..#..", "..#..", "..#.."}}, {'!', {"..#..", "..#..", "..#..", ".....", "..#.."}}};

const Picture *picture(const char *name) {
  for (const Picture &p : PICTURES)
    if (!strcmp(p.name, name)) return &p;
  return nullptr;
}
void drawBlocks(const char *const *rows, int h, int x, int y, uint16_t c) {
  for (int r = 0; r < h; r++)
    for (int i = 0; rows[r][i]; i++)
      if (rows[r][i] == '#') canvas.fillRect(x + i * ART_PX, y + r * ART_PX, ART_PX, ART_PX, c);
}
// Its height in rows of letters: a picture 3, big letters 2
int artRows(const char *r) { return picture(r) ? 3 : 2; }
void drawArt(const char *r, int x, int y, uint16_t c) {
  const Picture *p = picture(r);
  if (p) {
    drawBlocks(p->rows, p->h, x, y + (3 * ROW_H - p->h * ART_PX) / 2, c);
    return;
  }
  bool goal = !strcmp(r, "goal");
  const char *word = goal ? "GOAL!" : r;
  y += (2 * ROW_H - 5 * ART_PX) / 2;
  for (int i = 0; word[i]; i++, x += 6 * ART_PX)
    for (const Glyph &g : GLYPHS)
      if (g.c == word[i]) drawBlocks(g.rows, 5, x, y, c);
  if (goal) drawBlocks(PIC_BALL, 5, x + ART_PX, y, c);
}

void drawLog() {
  canvas.fillSprite(BG);
  rowCount = 0;
  for (int i = lineCount - 1; i >= pending; i--) {  // the lines already "entered", oldest first
    addRows(lineText(lines[i]), strlen(lines[i].w), lines[i].alert, false);
    if (lines[i].r[0])
      for (int k = 0; k < artRows(lines[i].r) && rowCount < MAX_ROWS; k++) rows[rowCount++] = {"", 0, 0, false, (int8_t)i, (uint8_t)k};
  }
  String p = String(PROMPT) + typedLine().substring(0, typed) + (cursorOn ? "_" : " ");
  addRows(p, strlen(PROMPT), 0, true);

  int last = rowCount - 1 - scrollRows;  // the bottom row on screen
  int first = max(0, last - ROWS + 1);
  int y = 2 + (ROWS - (last - first + 1)) * ROW_H;  // few rows: they still sit at the bottom
  canvas.setTextDatum(TL_DATUM);
  for (int r = first; r <= last; r++, y += ROW_H) {
    const Row &row = rows[r];
    int x = 4;
    if (row.art >= 0) {  // a line's art: drawn once, from its first row (or from above the top, cut off)
      if (row.artPart == 0 || r == first) {
        const Line &l = lines[row.art];
        drawArt(l.r, 4 + (l.w[0] ? 8 * (strlen(l.w) + 1) : 0), y - row.artPart * ROW_H, l.alert == 1 ? BAD : l.alert == 2 ? WARN : GOOD);
      }
      continue;
    }
    if (row.dim) {
      canvas.setTextColor(row.prompt ? GOOD : MUTED);
      text(canvas, row.s.substring(0, row.dim), x, y, SMALL);
      x += 8 * row.dim;
    }
    canvas.setTextColor(row.alert == 1 ? BAD : row.alert == 2 ? WARN : INK);
    text(canvas, row.s.substring(row.dim), x, y, SMALL);
  }
  if (scrollRows) {  // a passenger looking further back
    canvas.setTextDatum(BR_DATUM);
    canvas.setTextColor(FAINT);
    text(canvas, "older", SCREEN_W - 4, SCREEN_H - BAR_H - 2, TINY);
  }
}

// Called often: a letter, an "enter", or the cursor's blink. True if the picture's changed.
bool typeTick() {
  unsigned long now = millis();
  if (pending > 0) {
    int len = typedLine().length();
    if (typed < len) {
      if (now - typedAt < TYPE_MS + (unsigned long)random(0, 40)) return false;
      typedAt = now;
      typed++;
      cursorOn = true;
      return true;
    }
    if (!typedDoneAt) {
      typedDoneAt = now;
      return false;
    }
    if (now - typedDoneAt < ENTER_MS) return false;
    pending--;  // "enter": up it goes, and a fresh prompt
    typed = 0;
    typedDoneAt = 0;
    return true;
  }
  if (now - blinkAt < 500) return false;
  blinkAt = now;
  cursorOn = !cursorOn;
  return true;
}

void drawAlarm() {
  bool on = (millis() / 400) % 2 == 0;
  canvas.fillSprite(on ? BAD : TFT_BLACK);
  canvas.setTextDatum(MC_DATUM);
  canvas.setTextColor(on ? TFT_BLACK : BAD);
  text(canvas, "ALARM", SCREEN_W / 2, 60, BIG);
  canvas.setTextColor(on ? TFT_BLACK : INK);
  drawWrapped(alarmText, 10, 100, SCREEN_W - 20, SMALL, 20);
  canvas.setTextDatum(MC_DATUM);
  text(canvas, "Disarm on the phone page", SCREEN_W / 2, 170, SMALL);
}


// ---- The car's gauges (while it's being driven) ------------------------------------------------
// A 1980s digital dashboard: a bar-graph rev counter across the top, the speed in big segment
// digits, the temperature, fuel, boost and battery beside it, the trip under it, and the house's
// newest line along the bottom. Unlit segments show faintly, as on the real thing. A tap shows
// the house's stream instead, for 30 seconds.
ObdNow shown;  // the car's values for this frame (drawBody()): both halves show the same moment
unsigned long houseUntil = 0;  // a tap on the gauges: the house's stream until then

bool driving() { return obd.linked && (obd.engine || trip.active); }
bool gaugesShown() { return driving() && !infoOpen && !alarmText[0] && millis() >= houseUntil; }

// A segment: a bar with pointed ends, from (x, y) along its length; t thick.
void segment(int x, int y, int len, int t, bool across, uint16_t c) {
  int h = t / 2;
  if (across) {
    canvas.fillRect(x + h, y - h, len - 2 * h, 2 * h + 1, c);
    canvas.fillTriangle(x, y, x + h, y - h, x + h, y + h, c);
    canvas.fillTriangle(x + len, y, x + len - h, y - h, x + len - h, y + h, c);
  } else {
    canvas.fillRect(x - h, y + h, 2 * h + 1, len - 2 * h, c);
    canvas.fillTriangle(x, y, x - h, y + h, x + h, y + h, c);
    canvas.fillTriangle(x, y + len, x - h, y + len - h, x + h, y + len - h, c);
  }
}

// A digit (0-9; -1 for none: every segment faint), w x ht, t thick.
void digit(int x, int y, int w, int ht, int t, int d) {
  static const uint8_t SEGS[10] = {0x3F, 0x06, 0x5B, 0x4F, 0x66, 0x6D, 0x7D, 0x07, 0x7F, 0x6F};  // bit 0 = a ... bit 6 = g
  uint8_t on = d >= 0 && d <= 9 ? SEGS[d] : 0;
  int h = t / 2, g = 2, mid = y + ht / 2;
  int left = x + h, right = x + w - h - 1, top = y + h, bottom = y + ht - h - 1;
  auto c = [&](int bit) { return (on >> bit) & 1 ? AMBER : DIGIT_OFF; };
  segment(left + g, top, right - left - 2 * g, t, true, c(0));          // a
  segment(right, top + g, mid - top - 2 * g, t, false, c(1));           // b
  segment(right, mid + g, bottom - mid - 2 * g, t, false, c(2));        // c
  segment(left + g, bottom, right - left - 2 * g, t, true, c(3));       // d
  segment(left, mid + g, bottom - mid - 2 * g, t, false, c(4));         // e
  segment(left, top + g, mid - top - 2 * g, t, false, c(5));            // f
  segment(left + g, mid, right - left - 2 * g, t, true, c(6));          // g
}

// A row of little blocks, lit up to `frac` (0 to 1).
void blocks(int x, int y, int n, float frac, uint16_t on, uint16_t off) {
  int lit = isnan(frac) ? 0 : (int)lroundf(constrain(frac, 0.0f, 1.0f) * n);
  for (int i = 0; i < n; i++) canvas.fillRect(x + i * 11, y, 9, 4, i < lit ? on : off);
}

String fmt(float v, int places, const char *unit) {
  if (isnan(v)) return "--";
  return String(v, places) + unit;
}

void drawGauges() {
  canvas.fillSprite(BG);
  canvas.setTextDatum(TL_DATUM);

  // Revs: 25 bars to 5000, rising like a ramp; green, then amber from 3000, red from 4000
  const int X0 = 8, PITCH = 11, SW = 9, BASE = 24;
  float rpm = isnan(shown.rpm) ? 0 : shown.rpm;
  for (int i = 0; i < 25; i++) {
    int h = 6 + i * 14 / 24;
    bool lit = rpm >= (i + 0.5f) * 200;
    uint16_t on = i < 15 ? GOOD : i < 20 ? AMBER : BAD, off = i < 15 ? GREEN_DIM : i < 20 ? AMBER_DIM : RED_DIM;
    canvas.fillRect(X0 + i * PITCH, BASE - h, SW, h, lit ? on : off);
  }
  canvas.setTextColor(LABEL);
  for (int k = 0; k <= 5; k++) text(canvas, String(k), X0 + k * 5 * PITCH - (k ? 3 : 0), BASE + 3, TINY);
  canvas.setTextDatum(MR_DATUM);
  text(canvas, "RPM", SCREEN_W - 6, BASE - 6, SMALL);

  // The speed, in miles an hour
  int mph = isnan(shown.kmh) ? -1 : (int)lroundf(shown.kmh / 1.609344f);
  const int DY = 40, DW = 50, DH = 90, DT = 10, DP = 58;
  digit(6, DY, DW, DH, DT, mph >= 100 ? mph / 100 % 10 : -1);
  digit(6 + DP, DY, DW, DH, DT, mph >= 10 ? mph / 10 % 10 : -1);
  digit(6 + 2 * DP, DY, DW, DH, DT, mph >= 0 ? mph % 10 : -1);
  canvas.setTextDatum(TR_DATUM);
  canvas.setTextColor(AMBER);
  text(canvas, "MPH", 6 + 2 * DP + DW, DY + DH + 4, SMALL);

  // Beside it: temperature, fuel, boost, battery
  int x = 190, y = 38;
  auto readout = [&](const char *label, const String &value, uint16_t c) {
    canvas.setTextDatum(TL_DATUM);
    canvas.setTextColor(LABEL);
    text(canvas, label, x, y, SMALL);
    canvas.setTextDatum(TR_DATUM);
    canvas.setTextColor(c);
    text(canvas, value, SCREEN_W - 6, y, SMALL);
  };
  float cool = shown.coolant;
  readout("TEMP", fmt(cool, 0, "C"), isnan(cool) ? LABEL : cool < 60 ? COLD : cool >= 105 ? BAD : GOOD);
  blocks(x, y + 18, 11, (cool - 40) / 80, isnan(cool) ? AMBER_DIM : cool >= 105 ? BAD : cool < 60 ? COLD : GOOD, GREEN_DIM);
  y += 26;
  float fuel = shown.fuelPct;
  String fuelText = fmt(fuel, 0, "%");
  if (!isnan(fuel) && !isnan(kmPerPct)) fuelText += " " + String((int)roundf(fuel * kmPerPct / 1.609344f)) + "mi";  // the range, at this car's own mpg
  readout("FUEL", fuelText, isnan(fuel) ? LABEL : fuel < 12 ? BAD : fuel < 25 ? AMBER : GOOD);
  blocks(x, y + 18, 11, fuel / 100, fuel < 12 ? BAD : fuel < 25 ? AMBER : GOOD, GREEN_DIM);
  y += 26;
  readout("BOOST", fmt(shown.boostBar, 1, " bar"), isnan(shown.boostBar) ? LABEL : AMBER);
  y += 22;
  float v = shown.volts;
  bool lowV = shown.engine ? v < 13.0f || v > 15.0f : v < 12.2f;
  readout("BATT", fmt(v, 1, "V"), isnan(v) ? LABEL : lowV ? (v < 11.8f ? BAD : AMBER) : GOOD);

  // The trip (or a fault code, every other 4 seconds; or the engine stopped at the lights)
  canvas.setTextDatum(TL_DATUM);
  y = 150;
  int nowFaults = faultsNow();  // failing now (a stored one from long ago is only on the phone)
  bool fault = (shown.mil || nowFaults) && (millis() / 4000) % 2;
  if (fault) {
    canvas.setTextColor(AMBER);
    int i = faultNowAt((millis() / 8000) % max(1, nowFaults));  // more than one: each in turn
    String what = String(shown.mil ? "ENGINE LIGHT" : "FAULT");
    if (i >= 0) {
      what += String(" ") + shown.codes[i].code;
      char unit[8];
      snprintf(unit, sizeof unit, " (%03X)", shown.codes[i].module);  // which control unit
      if (shown.codes[i].module) what += unit;
    }
    if (nowFaults > 1) what += " +" + String(nowFaults - 1);
    text(canvas, what, 6, y, SMALL);
  } else if (trip.active) {
    float mi = trip.km / 1.609344f;
    char t[48];
    snprintf(t, sizeof t, "%s%.1f mi  %u:%02u", shown.sim ? "PRACTICE " : "TRIP ", mi, (unsigned)(trip.secs / 3600), (unsigned)(trip.secs / 60 % 60));
    String line(t);
    if (!isnan(trip.fuelL) && trip.fuelL > 0.05f) line += "  " + String(mi / (trip.fuelL / 4.54609f), 0) + " mpg";
    else if (trip.secs > 60) line += "  " + String(mi / (trip.secs / 3600.0f), 0) + " avg";
    canvas.setTextColor(GOOD);
    text(canvas, line, 6, y, SMALL);
    if (!shown.engine) {
      canvas.setTextDatum(TR_DATUM);
      canvas.setTextColor(AMBER);
      text(canvas, "STOP", SCREEN_W - 6, y, SMALL);
    }
  }

  // The house's newest line, two rows at most (fuel low: every other 6 s, where's cheapest near home)
  canvas.drawFastHLine(4, 172, SCREEN_W - 8, FAINT);
  canvas.setTextDatum(TL_DATUM);
  y = 176;
  if (fillTip[0] && (!lineCount || (millis() / 6000) % 2)) {
    canvas.setTextColor(AMBER);
    text(canvas, "LOW FUEL - CHEAPEST NEAR HOME:", 4, y, SMALL);
    text(canvas, fillTip, 4, y + ROW_H, SMALL);
  } else if (lineCount) {
    const Line &l = lines[0];
    bool flashing = millis() < flashUntil && (millis() / 500) % 2;
    String all = lineText(l);
    int timeLen = strlen(l.w);
    for (int r = 0; r < 2 && all.length(); r++) {
      String part = all;
      if ((int)all.length() > COLS) {
        int cut = all.lastIndexOf(' ', COLS);
        if (r == 1) part = all.substring(0, COLS - 2) + "..";
        else part = all.substring(0, cut > 0 ? cut : COLS);
      }
      all = all.substring(min((int)all.length(), (int)part.length()));
      all.trim();
      int xx = 4;
      if (r == 0 && timeLen) {
        canvas.setTextColor(MUTED);
        text(canvas, part.substring(0, timeLen), xx, y, SMALL);
        xx += 8 * (timeLen + 1);
        part = part.substring(timeLen + 1);
      }
      canvas.setTextColor(l.alert == 1 ? (flashing ? BAD : ALERT) : l.alert == 2 ? WARN : INK);
      text(canvas, part, xx, y, SMALL);
      y += ROW_H;
    }
  } else {
    canvas.setTextColor(MUTED);
    text(canvas, state == S_OFF ? "House: switched off on the admin page" : WiFi.status() != WL_CONNECTED ? "No Wi-Fi: house news when it's back" : "Asking home...", 4, y, SMALL);
  }
}

// What the gauges show, roughly: a new picture only when it changes.
String gaugeState() {
  char k[160];
  snprintf(k, sizeof k, "%.0f|%.0f|%.0f|%.0f|%.1f|%.1f|%d|%d|%u|%.1f|%d|%d|%lu|%s|%d", obd.kmh / 1.609344f, obd.rpm / 100, obd.coolant, obd.fuelPct,
           obd.boostBar, obd.volts, obd.mil, faultsNow() * 100 + (int)((millis() / 8000) % 8), (unsigned)(trip.secs / 60), trip.km / 1.609344f, obd.engine, trip.active,
           (millis() / 4000) % 2 * (obd.mil || faultsNow()), lineCount ? lines[0].x : "", millis() < flashUntil && (millis() / 500) % 2);
  return String(k) + "|" + String(kmPerPct) + "|" + fillTip + "|" + (fillTip[0] ? (millis() / 6000) % 2 : 0);
}

// ---- The info screen (hold the top strip for 2 seconds) ----------------------------------------

String ago(unsigned long ms) {
  unsigned long s = ms / 1000;
  if (s < 90) return String(s) + " s";
  if (s < 5400) return String(s / 60) + " min";
  return String(s / 3600) + " h " + String(s / 60 % 60) + " min";
}

const char *restartReason() {
  switch (esp_reset_reason()) {
    case ESP_RST_POWERON: return "power on";
    case ESP_RST_SW: return "a restart";
    case ESP_RST_PANIC: return "a crash";
    case ESP_RST_BROWNOUT: return "a power dip";
    case ESP_RST_INT_WDT:
    case ESP_RST_TASK_WDT:
    case ESP_RST_WDT: return "a hang";
    default: return "?";
  }
}

void drawInfo() {
  canvas.fillSprite(BG);
  canvas.setTextDatum(TL_DATUM);
  int y = 2;
  auto row = [&](const char *label, const String &value, uint16_t c) {
    canvas.setTextColor(MUTED);
    text(canvas, label, 4, y, SMALL);
    canvas.setTextColor(c);
    text(canvas, fit(value.c_str(), SCREEN_W - 92, SMALL), 88, y, SMALL);
    y += ROW_H;
  };
  canvas.setTextColor(GOOD);
  text(canvas, PROMPT "INFO", 4, y, SMALL);
  y += ROW_H;
  bool on = WiFi.status() == WL_CONNECTED;
  int rssi = on ? WiFi.RSSI() : 0;
  row("Network", on ? WiFi.SSID() : String("none (looking)"), on ? INK : BAD);
  row("Signal", on ? String(rssi) + " dBm" + (rssi > -60 ? " (good)" : rssi > -72 ? " (OK)" : " (weak)") : String("-"),
      !on ? MUTED : rssi > -72 ? INK : WARN);
  row("IP", on ? WiFi.localIP().toString() : String("-"), INK);
  for (int k = 0; k < KNOWN; k++)
    if (strlen(known[k].ssid)) row(k ? "" : "Seen", seenText(k), known[k].why[0] ? WARN : INK);
  String pi = answeredAt ? "answered " + ago(millis() - answeredAt) + " ago" : String("no answer yet");
  row("Pi", pi, answeredAt && millis() - answeredAt < OLD_AFTER_MS ? INK : WARN);
  String code = lastCode == 200 ? "200 OK" : lastCode == 404 ? "404 (off?)" : lastCode ? String(lastCode) + " " + http.errorToString(lastCode) : String("-");
  row("Last", code + ", " + String(fails) + "/" + String(asks) + " failed", lastCode == 200 && fails * 10 < asks + 1 ? INK : lastCode == 404 ? MUTED : WARN);
  row("Data", "about " + (dataBytes < 1048576 ? String(dataBytes / 1024) + " KB" : String(dataBytes / 1048576.0, 1) + " MB") + " since start", INK);
  row("Up", ago(millis()) + ", " + restartReason() + ", " + String(ESP.getFreeHeap() / 1024) + " KB free", ESP.getFreeHeap() < 30000 ? WARN : INK);
  GpsNow g;
  gpsCopy(g);
  row("GPS", !g.seen ? String("not heard (") + g.baud + " baud)" : g.fix ? String(g.sats) + " satellites, fix" + (isnan(g.hdop) ? "" : " (" + String(g.hdop, 1) + ")") : String(g.sats) + " satellites, no fix yet",
      g.fix ? INK : g.seen ? WARN : MUTED);
  int waiting = tripsQueued();
  row("Car", String(obd.status) + (waiting ? ", " + String(waiting) + " trip" + (waiting > 1 ? "s" : "") + " to send" : ""), obd.carAwake ? INK : MUTED);
}

// The picture under the strip is drawn in two halves, one after the other, into a picture half its
// height (memory: Bluetooth, Wi-Fi and HTTPS all at once need the rest). Each draw is the whole
// screen's, moved up for the bottom half: what's off the half picture isn't kept.
const int BODY_H = SCREEN_H - BAR_H, HALF_H = BODY_H / 2;
void drawBodyWhole();

void drawBodyHalf(int half) {
  canvas.setViewport(0, -half * HALF_H, SCREEN_W, BODY_H);
  drawBodyWhole();
  canvas.resetViewport();
}

void drawBody() {
  obdCopy(shown);
  for (int half = 0; half < 2; half++) {
    drawBodyHalf(half);
    canvas.pushSprite(0, BAR_H + half * HALF_H);
  }
}

void drawBodyWhole() {
  if (gaugesShown()) {
    drawGauges();
    return;
  }
  if (infoOpen && !alarmText[0]) {
    drawInfo();
    return;
  }
  switch (state) {
    case S_JOINING:
      drawMessage("Looking for Wi-Fi", "Is the phone's hotspot on?", "(" HOTSPOT1_SSID ")");
      break;
    case S_OFF:
      drawMessage("Switched off", "Switch the car display on on the", "dashboard's admin page");
      break;
    case S_NO_ANSWER:
      if (gotLines) drawLog();  // keep showing what we had; the strip's signal says it's old
      else drawMessage("Can't reach home", atHome() ? "The Pi isn't answering" : "No internet on the hotspot?", nullptr);
      break;
    case S_ASKING:
      if (!gotLines) {
        drawMessage("Asking home...", nullptr, nullptr);
        break;
      }
      // fall through: showing what we have
    case S_OK:
      if (alarmText[0]) drawAlarm();
      else drawLog();
      break;
  }
}

// The strip along the top: the clock, whether the house is armed, and the signal.
void drawBar() {
  static char last[48] = "";
  struct tm now;
  char clock[6] = "--:--";
  if (getLocalTime(&now, 5)) strftime(clock, sizeof clock, "%H:%M", &now);
  bool fresh = state == S_OK && millis() - answeredAt < OLD_AFTER_MS;
  uint16_t sig = WiFi.status() != WL_CONNECTED ? BAD : fresh ? GOOD : state == S_OFF ? MUTED : WARN;
  const char *where = WiFi.status() != WL_CONNECTED ? "No Wi-Fi" : atHome() ? "Home" : "Hotspot";
  bool flash = millis() < flashUntil && (millis() / 500) % 2 == 0;  // the door: red, on and off
  uint16_t bg = flash ? BAD : BAR_BG;
  char key[48];
  snprintf(key, sizeof key, "%s|%s|%s|%d|%d", clock, house, where, sig, flash);
  if (!strcmp(key, last)) return;  // nothing's changed: don't redraw (no flicker)
  strcpy(last, key);

  bar.fillSprite(bg);
  bar.setTextDatum(ML_DATUM);
  bar.setTextColor(flash ? TFT_BLACK : INK, bg);
  text(bar, clock, 8, BAR_H / 2 + 1, CLOCK);

  if (house[0] && state != S_OFF) {
    uint16_t c = !strcmp(house, "Disarmed") ? MUTED : !strcmp(house, "Armed") ? BAD : ARMED_OFF;
    int w = width(bar, house, SMALL) + 16;
    int x = 96;
    bar.fillRoundRect(x, 5, w, BAR_H - 10, 8, c);
    bar.setTextDatum(MC_DATUM);
    bar.setTextColor(TFT_BLACK, c);
    text(bar, house, x + w / 2, BAR_H / 2 + 1, SMALL);
  }

  bar.setTextDatum(MR_DATUM);
  bar.setTextColor(flash ? TFT_BLACK : MUTED, bg);
  text(bar, where, SCREEN_W - 22, BAR_H / 2 + 1, SMALL);
  bar.fillCircle(SCREEN_W - 11, BAR_H / 2, 5, sig);
  bar.pushSprite(0, 0);
}

// ---- 5. Touch --------------------------------------------------------------------------------

void checkTouch() {
  static bool wasDown = false, held = false;
  static unsigned long downAt = 0;
  static int downY = 0;
  bool down = touch.tirqTouched() && touch.touched();
  if (down && !wasDown) {  // a finger on the screen
    TS_Point p = touch.getPoint();
    downY = constrain(map(p.y, TOUCH_Y_MIN, TOUCH_Y_MAX, 0, SCREEN_H - 1), 0, SCREEN_H - 1);
    downAt = millis();
    held = false;
  }
  if (down && !held && downY < BAR_H + 8 && millis() - downAt >= HOLD_MS && !alarmText[0]) {  // held on the top strip
    held = true;
    infoOpen = true;
    infoAt = millis();
    redraw = true;
  }
  if (!down && wasDown && !held) {  // a tap (acted on as the finger lifts, so a hold doesn't scroll too)
    if (infoOpen) {
      infoOpen = false;
    } else if (gaugesShown()) {  // the gauges: the house's stream for a while
      houseUntil = millis() + PAGE_BACK_MS;
      scrollRows = 0;
    } else if (state == S_OK && !alarmText[0]) {
      if (driving()) houseUntil = millis() + PAGE_BACK_MS;  // still looking: the gauges wait
      int most = max(0, rowCount - ROWS);
      if (downY <= SCREEN_H / 2) scrollRows = min(scrollRows + ROWS - 1, most);  // the top half: further back
      else scrollRows = max(scrollRows - (ROWS - 1), 0);                         // the bottom half: back to now
      scrolledAt = millis();
    }
    redraw = true;
  }
  wasDown = down;
}

// ---- A screenshot (for checking the layout from a computer, at home) -------------------------

// A 320x240 BMP built from the two pictures (the screen's own readback isn't reliable).
void sendScreenshot() {
  if (web.arg("key") != OTA_PASSWORD) {
    web.send(403, "text/plain", "key?");
    return;
  }
  const uint32_t rowBytes = SCREEN_W * 3, size = 54 + rowBytes * SCREEN_H;
  uint8_t head[54] = {'B', 'M'};
  auto put32 = [&](int at, uint32_t v) { for (int i = 0; i < 4; i++) head[at + i] = v >> (8 * i); };
  put32(2, size);
  put32(10, 54);
  put32(14, 40);
  put32(18, SCREEN_W);
  put32(22, SCREEN_H);  // positive: the rows go bottom to top
  head[26] = 1;
  head[28] = 24;
  put32(34, rowBytes * SCREEN_H);
  WiFiClient c = web.client();
  c.print("HTTP/1.1 200 OK\r\nContent-Type: image/bmp\r\nConnection: close\r\nContent-Length: ");
  c.print(size);
  c.print("\r\n\r\n");
  c.write(head, 54);
  static uint8_t row[SCREEN_W * 3];
  int drawn = -1;  // which half of the picture under the strip is in the half picture (drawn again for this)
  for (int y = SCREEN_H - 1; y >= 0; y--) {
    int half = y < BAR_H ? -1 : (y - BAR_H) / HALF_H;
    if (half >= 0 && half != drawn) drawBodyHalf(drawn = half);
    for (int x = 0; x < SCREEN_W; x++) {
      uint16_t p = y < BAR_H ? bar.readPixel(x, y) : canvas.readPixel(x, y - BAR_H - half * HALF_H);
      row[x * 3] = (p & 0x1F) << 3;           // blue
      row[x * 3 + 1] = ((p >> 5) & 0x3F) << 2;  // green
      row[x * 3 + 2] = (p >> 11) << 3;         // red
    }
    c.write(row, sizeof row);
  }
  c.stop();
}

// ---- The start-up screen ----------------------------------------------------------------------
// As the DOS dashboard's: a 486 switching on (the BIOS in grey, its memory counted up: this
// board's own free memory), then HOUSE-DOS loading in green. About 8 seconds; a tap skips it.

bool bootSkip = false;
void bootWait(unsigned long ms) {
  unsigned long until = millis() + ms;
  while (!bootSkip && millis() < until) {
    if (touch.touched()) bootSkip = true;
    delay(10);
  }
}
int bootY = 4;
void bootSay(const char *s, uint16_t c, unsigned long ms) {
  tft.setTextColor(c, BG);
  text(tft, s, 4, bootY, SMALL);
  bootY += ROW_H;
  bootWait(ms);
}
void bootScreen() {
  const uint16_t GREY = colour(0xB6B6B6), WHITE = colour(0xFFFFFF), BLUE = colour(0x4992FF);
  tft.fillScreen(BG);
  tft.setTextDatum(TL_DATUM);
  // A chip in the corner
  tft.drawRect(262, 6, 52, 44, BLUE);
  tft.drawRect(264, 8, 48, 40, BLUE);
  tft.drawRect(274, 15, 28, 26, BLUE);
  tft.setTextColor(BLUE, BG);
  text(tft, "486", 276, 20, SMALL);
  text(tft, "CAR PC", 264, 54, SMALL);

  bootSay("HOUSE BIOS v4.86G", GREY, 60);
  bootSay("(C) 1993-2026 House Systems", GREY, 400);
  bootY += ROW_H / 2;
  bootSay("486DX2-66 CPU at 66MHz", GREY, 300);
  int kb = ESP.getFreeHeap() / 1024;
  tft.setTextColor(GREY, BG);
  text(tft, "Memory Test :", 4, bootY, SMALL);
  tft.setTextColor(WHITE, BG);
  for (int k = 0; k <= kb && !bootSkip; k += 8) {
    text(tft, String(k) + "K ", 4 + 14 * 8, bootY, SMALL);
    bootWait(12);
  }
  text(tft, String(kb) + "K OK", 4 + 14 * 8, bootY, SMALL);
  bootY += ROW_H;
  bootWait(400);
  bootY += ROW_H / 2;
  bootSay("Detecting Primary Master ... CAR-HDD", GREY, 350);
  bootSay("Detecting Primary Slave  ... None", GREY, 350);
  bootSay("Detecting Secondary      ... None", GREY, 350);
  bootY += ROW_H / 2;
  bootSay("Press DEL to enter SETUP", GREY, 900);

  tft.fillScreen(BG);
  bootY = 4;
  bootWait(400);
  bootSay("Starting HOUSE-DOS...", INK, 800);
  bootY += ROW_H / 2;
  bootSay("HIMEM testing extended memory..done", INK, 500);
  bootY += ROW_H / 2;
  bootSay("C:\\>CD \\CAR", INK, 300);
  bootSay("C:\\CAR>CAR.EXE", INK, 500);
  bootSay("Looking for Wi-Fi...", MUTED, 600);
  tft.fillScreen(BG);
}

// ---- 6. setup() and loop() --------------------------------------------------------------------

void memNote(const char *when) {  // the free memory at each step, on the USB log
  Serial.printf("MEM %-16s free %6u  least %6u  biggest %6u\n", when, ESP.getFreeHeap(), ESP.getMinFreeHeap(), ESP.getMaxAllocHeap());
}

void setup() {
  Serial.begin(115200);
  Serial.println("Car display starting");
  memNote("start");
  loadDrops();
  addDrop(D_START, esp_reset_reason(), -1);

  tft.init();
  tft.setRotation(1);  // sideways, USB on the right
  tft.fillScreen(BG);
  pinMode(TFT_BL, OUTPUT);
  analogWrite(TFT_BL, DAY_BRIGHTNESS);

  if (!canvas.make(SCREEN_W, HALF_H)) Serial.println("Not enough memory for the picture!");
  if (!bar.make(SCREEN_W, BAR_H)) Serial.println("Not enough memory for the top strip!");
  memNote("sprites");

  touchSpi.begin(XPT_CLK, XPT_MISO, XPT_MOSI, XPT_CS);
  touch.begin(touchSpi);
  touch.setRotation(1);
  bootScreen();

  obdSetup();  // the car: its own task, finding the OBD adapter (src/obd.cpp)
  gpsSetup();  // the GPS: its own small task (src/gps.cpp)
  memNote("obd task");
  secureClient.setCACert(CA_CERTS);  // only the real Let's Encrypt certificate for the Pi's address will do

  WiFi.mode(WIFI_STA);
  WiFi.setHostname("carscreen");
  WiFi.setSleep(true);  // Bluetooth (the OBD adapter) needs the Wi-Fi's power saving on: the radio is shared
  WiFi.onEvent(onWifiEvent);
  WiFi.setAutoReconnect(false);  // keepWifi() chooses (the driver's own reconnecting would only ever go back to the same network)
  configTzTime("GMT0BST,M3.5.0/1,M10.5.0", "pool.ntp.org", "time.google.com");  // UK time

  ArduinoOTA.setHostname("carscreen");
  ArduinoOTA.setPassword(OTA_PASSWORD);
  ArduinoOTA.onStart([]() {
    updating = true;  // no more Bluetooth searches: the radio's the update's
    tft.fillScreen(BG);
    tft.setTextColor(INK);
    tft.setTextDatum(MC_DATUM);
    text(tft, "Updating...", SCREEN_W / 2, SCREEN_H / 2, BIG);
  });
  ArduinoOTA.onError([](ota_error_t) { updating = false; });
  ArduinoOTA.begin();
  web.on("/screen.bmp", sendScreenshot);
  web.on("/info", []() {  // the info screen, to see it: /info?key=OTA_PASSWORD (&close=1 closes it)
    if (web.arg("key") != OTA_PASSWORD) return web.send(403, "text/plain", "key?");
    infoOpen = !web.hasArg("close");
    infoAt = millis();
    redraw = true;
    web.send(200, "text/plain", infoOpen ? "info" : "closed");
  });
  // The car (at home, for checking): /obd?key=... what it knows; &sim=1 or &sim=0 practice mode;
  // &scan=1 finds the car's control units again; &forget=1 forgets the adapter (for a new one);
  // &cmd=0105 asks the adapter something
  // (a made-up drive, to see the gauges); &cmd=0105 a command to the adapter, and its answer.
  web.on("/obd", []() {
    if (web.arg("key") != OTA_PASSWORD) return web.send(403, "text/plain", "key?");
    if (web.hasArg("sim")) obdSim(web.arg("sim") == "1");
    if (web.hasArg("scan")) obdScan();
    if (web.hasArg("forget")) obdForgetAdapter();  // a different adapter from now on  // find the car's control units again (at the next standstill)
    if (web.hasArg("away")) {  // ask the Pi the car's way for a while (a test of HTTPS beside Bluetooth)
      awayTestUntil = millis() + 1000UL * constrain(web.arg("away").toInt(), 0, 600);
      http.end();  // a fresh connection, the other way
    }
    if (web.hasArg("cmd")) return web.send(200, "text/plain", obdCommand(web.arg("cmd"), 7000));
    redraw = true;
    web.send(200, "application/json", obdStatusJson());
  });
  web.on("/gps", []() {  // the GPS now, for checking at home: /gps?key=OTA_PASSWORD
    if (web.arg("key") != OTA_PASSWORD) return web.send(403, "text/plain", "key?");
    web.send(200, "application/json", gpsJson());
  });
  web.on("/type", []() {  // type out the newest n lines again, to see it: /type?n=2&key=OTA_PASSWORD
    if (web.arg("key") != OTA_PASSWORD) return web.send(403, "text/plain", "key?");
    pending = min(max((int)web.arg("n").toInt(), 1), min(lineCount, TYPE_MAX));
    typed = typedDoneAt = 0;
    redraw = true;
    web.send(200, "text/plain", "typing");
  });
  web.begin();
}

void loop() {
  static unsigned long lastAsk = 0, lastFrame = 0, lastGood = 0;
  static int brightness = -1;
  static unsigned long memAt = 0;
  if (millis() - memAt > 60000) memNote(WiFi.status() == WL_CONNECTED ? "running, wifi" : "running"), memAt = millis();
  ArduinoOTA.handle();
  web.handleClient();
  if (droppedReason >= 0) {  // the network let go of us (seen in onWifiEvent)
    addDrop(D_DROP, droppedReason, droppedNet);
    droppedReason = -1;
  }
  keepWifi();
  checkTouch();

  int want = dark() ? NIGHT_BRIGHTNESS : DAY_BRIGHTNESS;
  if (alarmText[0] || millis() < flashUntil) want = 255;  // the door or the alarm: as bright as it goes
  if (want != brightness) analogWrite(TFT_BL, brightness = want);

  if (WiFi.status() == WL_CONNECTED && (!lastAsk || millis() - lastAsk > ASK_EVERY_MS)) {
    lastAsk = millis();
    askPi();
  }
  if (state == S_OK || state == S_OFF || WiFi.status() != WL_CONNECTED) lastGood = millis();
  if (millis() - lastGood > RESTART_AFTER_MS) ESP.restart();  // stuck: on a Wi-Fi with no answer for 10 minutes

  if (infoOpen && (millis() - infoAt > INFO_FOR_MS || alarmText[0])) {
    infoOpen = false;
    redraw = true;
  }
  static unsigned long infoFrame = 0;
  if (infoOpen && millis() - infoFrame > 1000) {  // its numbers, once a second
    infoFrame = millis();
    redraw = true;
  }
  if (scrollRows && millis() - scrolledAt > PAGE_BACK_MS) {
    scrollRows = 0;
    redraw = true;
  }
  // The alarm flashes, so it needs a new picture often; the log only when a letter's typed, a line's
  // "entered" or the cursor blinks.
  bool logShown = (state == S_OK || (gotLines && (state == S_ASKING || state == S_NO_ANSWER))) && !alarmText[0];
  bool gauges = gaugesShown();
  static bool wereGauges = false;
  static String gaugeKey;
  static unsigned long gaugeAt = 0;
  if (gauges != wereGauges) {
    wereGauges = gauges;
    redraw = true;
  }
  if (gauges && millis() - gaugeAt > 150) {  // the car's numbers: up to 6 pictures a second, when they change
    gaugeAt = millis();
    String k = gaugeState();
    if (k != gaugeKey) {
      gaugeKey = k;
      redraw = true;
    }
  } else if (logShown && !infoOpen && typeTick()) {
    redraw = true;
  }
  if (redraw || (alarmText[0] && millis() - lastFrame > 100)) {
    redraw = false;
    lastFrame = millis();
    drawBody();
  }
  drawBar();
  delay(10);
}
