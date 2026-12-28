// The bedside display: the family dashboard on a CYD (ESP32-2432S028R) by the master bed.
//
// It looks like a DOS screen: green on black, in the IBM PC's DOS fonts (src/dos_*.c).
//
// Most of the time it shows the house's logbook, as if typed at a DOS prompt: a strip with the
// time, the date and the alarm along the top, the newest lines at the bottom over a C:\HOUSE>
// prompt and a blinking cursor. A new line is typed out at the prompt, letter by letter, then
// "enter" moves it up with the rest. Dim, and dimmer at night (22:00 to 07:00).
//
// A touch brings up the board (that touch presses nothing): the time and date, with the alarm
// as a button beside them (night mode, or disarm); the temperature inside and the next prayer
// (or the most urgent alert in their place); and big boxes for the two bedside lamps and All
// off (every lamp in the house). 30 seconds after it was last touched, it's the logbook again.
// The doorbell and the alarm take over the screen, lit, whatever it's showing.
//
// Everything comes from the dashboard Pi (GET /api/bedside, every 5 seconds) and each button is
// one POST /api/bedside/action; see backend/core/bedside.py.

#include <Arduino.h>
#include <ArduinoJson.h>
#include <ArduinoOTA.h>
#include <HTTPClient.h>
#include <SPI.h>
#include <TFT_eSPI.h>
#include <WebServer.h>
#include <WiFi.h>
#include <XPT2046_Touchscreen.h>
#include <lvgl.h>

#include "ble_listen.h"  // listening for the family's phones (devices/common)
#include <time.h>

#include "icons.h"  // Font Awesome icons: I_BULB etc., fonts icons_14/16/20 (tools/make_icons.py)

#if __has_include("secrets.h")
#include "secrets.h"
#else
#error "Copy include/secrets.example.h to include/secrets.h and fill it in"
#endif

// --- the board ------------------------------------------------------------------------------
// The touch panel (XPT2046) is on its own SPI pins.
#define XPT_CLK 25
#define XPT_MISO 39
#define XPT_MOSI 32
#define XPT_CS 33
#define XPT_IRQ 36
#define LED_R 4  // the RGB LED on the back (low = on)
#define LED_G 16
#define LED_B 17

static const int16_t SCREEN_W = 320, SCREEN_H = 240;
// The touch panel's raw readings at the screen's edges: adjust if taps land off target.
static const int TOUCH_X_MIN = 200, TOUCH_X_MAX = 3700, TOUCH_Y_MIN = 240, TOUCH_Y_MAX = 3800;

// --- how it behaves -------------------------------------------------------------------------
static const uint32_t REFRESH_MS = 5000;  // a doorbell press shows within this (each look costs the Pi ~5 ms)
static const int NIGHT_FROM = 22, NIGHT_UNTIL = 7;  // hours
static const uint32_t SAVER_AFTER_MS = 30000;  // untouched this long: the logbook
static const uint8_t BRIGHT_DAY = 255, BRIGHT_NIGHT = 40;  // the board (0-255)
static const uint8_t BRIGHT_LOG_DAY = 50;  // the logbook in the day: calm, still easy to read
static const uint8_t BRIGHT_LOG_NIGHT = 10;  // the logbook at night: just readable in the dark

// The colours: green on black, like the film The Matrix; buttons a step lighter. Red and orange
// are kept for warnings, the alarm and the doorbell, so they still stand out.
static const lv_color_t C_BG = lv_color_hex(0x000000);
static const lv_color_t C_BAR = lv_color_hex(0x03140a);
static const lv_color_t C_CARD = lv_color_hex(0x062312);
static const lv_color_t C_CARD_HI = lv_color_hex(0x0c3a1f);
static const lv_color_t C_LINE = lv_color_hex(0x16582e);
static const lv_color_t C_TEXT = lv_color_hex(0x6bff8f);
static const lv_color_t C_MUTED = lv_color_hex(0x2fa555);
static const lv_color_t C_ACCENT = lv_color_hex(0x00ff41);
static const lv_color_t C_ACCENT_DIM = lv_color_hex(0x0a4a20);
static const lv_color_t C_RED = lv_color_hex(0xff5040);
static const lv_color_t C_ORANGE = lv_color_hex(0xffa94d);
static const lv_color_t C_GREEN = lv_color_hex(0x00ff41);
static const lv_color_t C_YELLOW = lv_color_hex(0x39ff6a);  // a lamp that's on: the brightest green
static const lv_color_t C_PURPLE = lv_color_hex(0x3cffd0);  // night mode: green-blue

TFT_eSPI tft;
WebServer web(80);  // screenshots and page switching, for working on the design
SPIClass touchSpi(VSPI);
XPT2046_Touchscreen touch(XPT_CS, XPT_IRQ);

static lv_disp_draw_buf_t drawBuf;
static lv_color_t *buf1;  // set aside in setup() (fixed memory is short with Bluetooth on)

JsonDocument snap;  // the Pi's latest
bool haveSnap = false;
uint32_t lastFetch = 0, lastTouch = 0, lastClock = 0;
// The Wi-Fi can stay "connected" while nothing gets through (it happens on the extenders), so
// after a run of failed looks it rejoins, and if that doesn't help, restarts the board.
static const int REJOIN_AFTER = 6;     // failed looks (~30 s)
static const int RESTART_AFTER = 36;   // failed looks (~3 min)
int failedLooks = 0;
uint32_t lastOkAt = 0;  // the last good answer from the Pi (millis)
// Once joined, the ESP32 stays on that access point however weak, until it fails (on 22 Nov it
// sat on the Dining Room extender at -84 dBm with the Office's at -43 beside it). So when the
// signal stays weak, it looks around in the background and moves to one clearly stronger.
static const int ROAM_BELOW = -75;               // dBm: weaker than this counts as weak
static const uint32_t ROAM_AFTER_MS = 60000;     // ...for this long
static const uint32_t ROAM_SCAN_GAP_MS = 300000; // at most one look around every 5 min
static const int ROAM_MARGIN = 10;               // dB: only move for one this much stronger
uint32_t weakSince = 0, lastRoamScan = 0;
bool roamScanning = false;
// Why it last started, for the info panel. A restart it chose (the Wi-Fi fix, the button, an
// update) leaves a note in RTC memory, which a software restart doesn't clear.
RTC_NOINIT_ATTR uint32_t restartMagic;
RTC_NOINIT_ATTR char restartNote[28];
static const uint32_t RESTART_MAGIC = 0x5EBED;
String bootWhy = "?";
bool screenOn = true, swallowTouch = false, otaStarted = false;
bool updatingUi = false;  // widgets being set from the Pi's data: their events send nothing
char tzSet[48] = "";

// --- widgets --------------------------------------------------------------------------------
lv_obj_t *lblClock, *lblDate, *lblStatus, *alarmBtn, *alarmIc;
lv_obj_t *rowInfo, *txtHeat, *txtPrayer;   // the heating and the next prayer, in a word or two each
lv_obj_t *rowAlert, *icAlert, *txtAlert;   // or the most urgent alert in their place (tap: all of them)
static const int QUICK = 2;
lv_obj_t *lampBtn[QUICK], *lampIc[QUICK], *lampLbl[QUICK], *allOffBtn, *allOffIc, *allOffLbl;
String lampRoom[QUICK], lampName[QUICK];
bool lampOn[QUICK];
lv_obj_t *confirmBox = nullptr;
lv_obj_t *urgentPanel = nullptr, *listPanel = nullptr;
String urgentId;           // the urgent alert on screen
String dismissed[8];       // urgent alerts closed: not shown again while they last
const char *urgentKind = "";

// --- screen and touch -----------------------------------------------------------------------
void setBacklight(uint8_t v) { ledcWrite(0, v); }

// The local time, if it's been set. Not getLocalTime(&t, 0): with no wait it gives up, at random,
// when millis() ticks over during the call (its loop runs only while millis()-start <= 0), so
// the night clock flashed the day screen for a moment (25 Nov).
bool localNow(struct tm &t) {
  time_t now = time(nullptr);
  localtime_r(&now, &t);
  return t.tm_year > (2016 - 1900);
}

bool isNight() {
  struct tm t;
  if (!localNow(t)) return false;
  return t.tm_hour >= NIGHT_FROM || t.tm_hour < NIGHT_UNTIL;
}

// The logbook: over everything, shown instead of the board while it's left alone.
lv_obj_t *logFace = nullptr;
void updateLogTop();

void showLogFace(bool on) {
  if (!logFace) return;
  if (on) {
    updateLogTop();
    lv_obj_clear_flag(logFace, LV_OBJ_FLAG_HIDDEN);
    lv_obj_move_foreground(logFace);
  } else {
    lv_obj_add_flag(logFace, LV_OBJ_FLAG_HIDDEN);
  }
}

void wake() {
  showLogFace(false);
  screenOn = true;
  lastTouch = millis();
  setBacklight(isNight() ? BRIGHT_NIGHT : BRIGHT_DAY);
}

WiFiClient *capture = nullptr;  // a screenshot being taken: each band drawn goes to it too

void flushDisplay(lv_disp_drv_t *disp, const lv_area_t *area, lv_color_t *colors) {
  uint32_t w = area->x2 - area->x1 + 1, h = area->y2 - area->y1 + 1;
  if (capture && w == (uint32_t)SCREEN_W) {
    static uint8_t out[SCREEN_W * 3];
    for (uint32_t y = 0; y < h; y++) {
      for (uint32_t x = 0; x < w; x++) {
        uint16_t c = colors[y * w + x].full;
        out[x * 3] = (c & 0x1f) << 3;              // blue
        out[x * 3 + 1] = ((c >> 5) & 0x3f) << 2;   // green
        out[x * 3 + 2] = ((c >> 11) & 0x1f) << 3;  // red
      }
      capture->write(out, w * 3);
    }
  }
  tft.startWrite();
  tft.setAddrWindow(area->x1, area->y1, w, h);
  tft.pushColors((uint16_t *)&colors->full, w * h, true);
  tft.endWrite();
  lv_disp_flush_ready(disp);
}

void readTouch(lv_indev_drv_t *, lv_indev_data_t *data) {
  if (touch.tirqTouched() && touch.touched()) {
    TS_Point p = touch.getPoint();
    lastTouch = millis();
    if (!screenOn) {
      wake();
      swallowTouch = true;  // the touch that wakes it presses nothing
    }
    if (swallowTouch) {
      data->state = LV_INDEV_STATE_REL;
      return;
    }
    data->point.x = constrain(map(p.x, TOUCH_X_MIN, TOUCH_X_MAX, 0, SCREEN_W - 1), 0, SCREEN_W - 1);
    data->point.y = constrain(map(p.y, TOUCH_Y_MIN, TOUCH_Y_MAX, 0, SCREEN_H - 1), 0, SCREEN_H - 1);
    data->state = LV_INDEV_STATE_PR;
  } else {
    swallowTouch = false;
    data->state = LV_INDEV_STATE_REL;
  }
}

void closeInfo(lv_event_t *e);
void onListClose(lv_event_t *e);

void backlightTick() {
  if (urgentPanel) lastTouch = millis();  // an urgent alert keeps it lit, even at night
  bool night = isNight();
  if (screenOn && millis() - lastTouch > SAVER_AFTER_MS) {
    // Anything left open goes, so the board's what comes back.
    if (confirmBox) {
      lv_msgbox_close(confirmBox);
      confirmBox = nullptr;
    }
    closeInfo(nullptr);
    onListClose(nullptr);
    screenOn = false;
    showLogFace(true);
  }
  setBacklight(screenOn ? (night ? BRIGHT_NIGHT : BRIGHT_DAY) : (night ? BRIGHT_LOG_NIGHT : BRIGHT_LOG_DAY));
}

// --- talking to the Pi ----------------------------------------------------------------------
void updateUi();

void setStatus(const char *text, lv_color_t color = C_MUTED) {
  if (*text) lv_obj_clear_flag(lblStatus, LV_OBJ_FLAG_HIDDEN);
  else lv_obj_add_flag(lblStatus, LV_OBJ_FLAG_HIDDEN);
  lv_label_set_text(lblStatus, text);
  lv_obj_set_style_text_color(lblStatus, color, 0);
}

void restartBecause(const char *why) {
  strlcpy(restartNote, why, sizeof restartNote);
  restartMagic = RESTART_MAGIC;
  Serial.printf("restarting: %s\n", why);
  delay(100);
  ESP.restart();
}

// A freeze watch, in a task of its own: if loop() stops coming round (on 22 Nov, with an extender
// restarting over and over, it stuck for good: it still answered pings but nothing else), it
// restarts the board. A 90 s allowance: a look at the Pi or an action can take 10-20 s, and an
// update over Wi-Fi keeps it fed through onProgress.
static const uint32_t FROZEN_AFTER_MS = 90000;
volatile uint32_t loopBeat = 0;

void freezeWatch(void *) {
  for (;;) {
    vTaskDelay(pdMS_TO_TICKS(5000));
    if (millis() - loopBeat > FROZEN_AFTER_MS) restartBecause("Froze: restarted itself");
  }
}

String startReason() {
  esp_reset_reason_t r = esp_reset_reason();
  bool noted = r == ESP_RST_SW && restartMagic == RESTART_MAGIC;
  restartMagic = 0;
  if (noted) {
    restartNote[sizeof restartNote - 1] = 0;
    return restartNote;
  }
  switch (r) {
    case ESP_RST_POWERON: return "Power on";
    case ESP_RST_EXT: return "Reset button";
    case ESP_RST_SW: return "Restarted itself";
    case ESP_RST_PANIC: return "Crashed";
    case ESP_RST_INT_WDT:
    case ESP_RST_TASK_WDT:
    case ESP_RST_WDT: return "Froze (watchdog)";
    case ESP_RST_BROWNOUT: return "Power dipped";
    default: return "Unknown";
  }
}

void updateInfo();
lv_obj_t *panel();
lv_obj_t *infoPanel = nullptr;

bool takeReply(HTTPClient &http, int code) {
  if (code != 200) {
    String why = code > 0 ? http.getString() : String(HTTPClient::errorToString(code));
    Serial.printf("dashboard said %d: %s\n", code, why.c_str());
    char msg[64];
    snprintf(msg, sizeof msg, code == 401 ? "Wrong key (BEDSIDE_TOKEN)" : code > 0 ? "Dashboard said %d" : "Can't reach the dashboard", code);
    setStatus((String(I_WARN " ") + msg).c_str(), C_RED);
    return false;
  }
  DeserializationError err = deserializeJson(snap, http.getString());
  if (err) {
    setStatus(I_WARN " Couldn't read the reply", C_RED);
    return false;
  }
  haveSnap = true;
  lastOkAt = millis();
  setStatus("");
  updateUi();
  return true;
}

bool fetchSnapshot() {
  if (WiFi.status() != WL_CONNECTED) return false;
  HTTPClient http;
  http.setTimeout(5000);
  // The signal and which access point, so the Pi's log shows how the Wi-Fi was doing.
  http.begin(String(DASHBOARD_URL) + "/api/bedside?rssi=" + WiFi.RSSI() + "&ap=" + WiFi.BSSIDstr());
  http.addHeader("Authorization", String("Bearer ") + BEDSIDE_TOKEN);
  bool ok = takeReply(http, http.GET());
  http.end();
  if (ok) {
    failedLooks = 0;
  } else if (++failedLooks >= RESTART_AFTER) {
    restartBecause("Couldn't reach the Pi");
  } else if (failedLooks % REJOIN_AFTER == 0) {
    Serial.println("can't reach the dashboard: rejoining the Wi-Fi");
    setStatus(I_WIFI " Rejoining the Wi-Fi...", C_RED);
    lv_refr_now(NULL);
    WiFi.disconnect();
    WiFi.begin(WIFI_SSID, WIFI_PASSWORD);
  }
  return ok;
}

// Called each second while on the Wi-Fi.
void roamTick(uint32_t now) {
  if (roamScanning) {
    int n = WiFi.scanComplete();
    if (n == WIFI_SCAN_RUNNING) return;
    roamScanning = false;
    if (n < 0) return;  // failed: try again after the gap
    int mine = WiFi.RSSI(), best = -1, bestRssi = mine + ROAM_MARGIN - 1;
    String here = WiFi.BSSIDstr();
    for (int i = 0; i < n; i++) {
      if (WiFi.SSID(i) == WIFI_SSID && WiFi.BSSIDstr(i) != here && WiFi.RSSI(i) > bestRssi) {
        best = i;
        bestRssi = WiFi.RSSI(i);
      }
    }
    if (best >= 0) {
      uint8_t bssid[6];
      memcpy(bssid, WiFi.BSSID(best), 6);
      int channel = WiFi.channel(best);
      Serial.printf("Wi-Fi: %s at %d dBm, moving to %s at %d dBm\n", here.c_str(), mine, WiFi.BSSIDstr(best).c_str(), bestRssi);
      WiFi.scanDelete();
      weakSince = 0;
      WiFi.disconnect();
      WiFi.begin(WIFI_SSID, WIFI_PASSWORD, channel, bssid);
    } else {
      WiFi.scanDelete();
    }
    return;
  }
  if (WiFi.RSSI() >= ROAM_BELOW) {
    weakSince = 0;
    return;
  }
  if (!weakSince) weakSince = now ? now : 1;
  if (now - weakSince >= ROAM_AFTER_MS && (!lastRoamScan || now - lastRoamScan >= ROAM_SCAN_GAP_MS)) {
    lastRoamScan = now ? now : 1;
    roamScanning = WiFi.scanNetworks(true, false, false, 120) == WIFI_SCAN_RUNNING;  // in the background, 120 ms a channel
  }
}

bool sendAction(JsonDocument &body) {
  if (WiFi.status() != WL_CONNECTED) {
    setStatus(I_WIFI " No Wi-Fi", C_RED);
    return false;
  }
  setStatus("Sending...");
  lv_refr_now(NULL);
  String out;
  serializeJson(body, out);
  HTTPClient http;
  http.setTimeout(10000);  // a lamp or the thermostat can take a few seconds
  http.begin(String(DASHBOARD_URL) + "/api/bedside/action");
  http.addHeader("Authorization", String("Bearer ") + BEDSIDE_TOKEN);
  http.addHeader("Content-Type", "application/json");
  bool ok = takeReply(http, http.POST(out));
  http.end();
  lastFetch = millis();
  if (!ok) updateUi();  // put the switches back as they were
  return ok;
}

// --- buttons --------------------------------------------------------------------------------
void showLamp(int i, bool on);

void onLamp(lv_event_t *e) {
  int i = (int)(intptr_t)lv_event_get_user_data(e);
  if (!lampRoom[i].length()) return;
  bool on = !lampOn[i];
  showLamp(i, on);  // at once; the Pi's answer puts it right if it didn't work
  JsonDocument body;
  body["what"] = "lamp";
  body["room"] = lampRoom[i];
  body["lamp"] = lampName[i];
  body["on"] = on;
  sendAction(body);
}

void onAllOff(lv_event_t *) {
  if (!haveSnap || (snap["lamps_on"] | 0) == 0) return;
  for (int i = 0; i < QUICK; i++) showLamp(i, false);
  lv_label_set_text(allOffLbl, "All off");
  JsonDocument body;
  body["what"] = "all_off";
  sendAction(body);
}

void onConfirmSecurity(lv_event_t *e) {
  lv_obj_t *box = lv_event_get_current_target(e);
  const char *answer = lv_msgbox_get_active_btn_text(box);
  const char *mode = (const char *)lv_event_get_user_data(e);
  if (answer && strcmp(answer, "Yes") == 0) {
    JsonDocument body;
    body["what"] = "security";
    body["mode"] = mode;
    sendAction(body);
  }
  lv_msgbox_close(box);
  confirmBox = nullptr;
}

void onNightButton(lv_event_t *) {
  if (!haveSnap || confirmBox) return;
  const char *mode = snap["security"]["mode"] | "off";
  static const char *buttons[] = {"Yes", "No", ""};
  bool arming = strcmp(mode, "off") == 0 && !(snap["security"]["leaving"] | false);
  confirmBox = lv_msgbox_create(NULL, arming ? "Night mode" : "Disarm",
                                arming ? "Arm night mode? Upstairs is ignored." : "Turn the alarm off?", buttons, false);
  lv_obj_center(confirmBox);
  lv_obj_add_event_cb(confirmBox, onConfirmSecurity, LV_EVENT_VALUE_CHANGED, (void *)(arming ? "night" : "off"));
}
// --- building the pages ---------------------------------------------------------------------
lv_obj_t *label(lv_obj_t *parent, const lv_font_t *font, lv_color_t color, const char *text = "") {
  lv_obj_t *l = lv_label_create(parent);
  lv_obj_set_style_text_font(l, font, 0);
  lv_obj_set_style_text_color(l, color, 0);
  lv_label_set_text(l, text);
  return l;
}

// A plain container: no background, border, padding or scrolling of its own.
lv_obj_t *box(lv_obj_t *parent) {
  lv_obj_t *o = lv_obj_create(parent);
  lv_obj_remove_style_all(o);
  lv_obj_clear_flag(o, LV_OBJ_FLAG_SCROLLABLE);
  return o;
}

// DOS's boxes: square corners and a line round the edge, on black.
void dosBox(lv_obj_t *o, lv_color_t line = C_LINE) {
  lv_obj_set_style_radius(o, 0, 0);
  lv_obj_set_style_bg_color(o, C_BG, 0);
  lv_obj_set_style_bg_opa(o, LV_OPA_COVER, 0);
  lv_obj_set_style_border_color(o, line, 0);
  lv_obj_set_style_border_width(o, 2, 0);
  lv_obj_set_style_shadow_width(o, 0, 0);
}

// Pressed: the colours swap, like a highlighted item in a DOS program.
void dosPress(lv_obj_t *b) {
  lv_obj_set_style_bg_color(b, C_ACCENT, LV_STATE_PRESSED);
  lv_obj_set_style_text_color(b, lv_color_black(), LV_STATE_PRESSED);
  lv_obj_set_style_transform_width(b, 0, LV_STATE_PRESSED);  // no growing when pressed (the theme's)
  lv_obj_set_style_transform_height(b, 0, LV_STATE_PRESSED);
}

// A box on the black background.
lv_obj_t *card(lv_obj_t *parent, int x, int y, int w, int h) {
  lv_obj_t *c = box(parent);
  lv_obj_set_pos(c, x, y);
  lv_obj_set_size(c, w, h);
  dosBox(c);
  lv_obj_set_style_pad_all(c, 6, 0);
  return c;
}

// A card's title: an icon in the accent colour, then small capitals. Returns the icon.
lv_obj_t *cardTitle(lv_obj_t *parent, const char *icon, const char *text, lv_obj_t **words = nullptr) {
  lv_obj_t *i = label(parent, &icons_14, C_ACCENT, icon);
  lv_obj_t *t = label(parent, &dos_16, C_MUTED, text);
  lv_obj_set_pos(t, 20, 0);
  if (words) *words = t;
  return i;
}

lv_obj_t *button(lv_obj_t *parent, const char *text, int w, int h, lv_event_cb_t cb, void *user, lv_obj_t **lbl = nullptr) {
  lv_obj_t *b = lv_btn_create(parent);
  lv_obj_set_size(b, w, h);
  dosBox(b, C_MUTED);
  dosPress(b);
  lv_obj_set_style_text_color(b, C_TEXT, 0);
  lv_obj_add_event_cb(b, cb, LV_EVENT_CLICKED, user);
  lv_obj_t *l = lv_label_create(b);
  lv_label_set_text(l, text);
  lv_obj_center(l);
  if (lbl) *lbl = l;
  return b;
}

// --- the info panel: hold the clock on Home for 2 s -----------------------------------------
// The display's own Wi-Fi, its last answer from the Pi, why it last started; and the Pi's
// memory, load, temperature and services. Refresh now, and Restart (tap twice).
static const uint32_t INFO_HOLD_MS = 2000, INFO_IDLE_MS = 120000;
static const int INFO_MINE = 8, INFO_PI = 6;
lv_obj_t *infoMine[INFO_MINE], *infoPi[INFO_PI], *restartLbl;
uint32_t clockPressAt = 0, restartArmedAt = 0;

void fmtUp(char *out, size_t n, uint32_t secs) {
  uint32_t d = secs / 86400, h = secs % 86400 / 3600, m = secs % 3600 / 60;
  if (d) snprintf(out, n, "%lu d %lu h", (unsigned long)d, (unsigned long)h);
  else if (h) snprintf(out, n, "%lu h %lu min", (unsigned long)h, (unsigned long)m);
  else snprintf(out, n, "%lu min", (unsigned long)m);
}

// One line of the panel: text, and its colour (amber or red when it's worth a look).
void infoLine(lv_obj_t *l, lv_color_t c, const char *fmt, ...) {
  char s[48];
  va_list ap;
  va_start(ap, fmt);
  vsnprintf(s, sizeof s, fmt, ap);
  va_end(ap);
  lv_label_set_text(l, s);
  lv_obj_set_style_text_color(l, c, 0);
}

lv_color_t level(float v, float amber, float red, bool lowIsBad = false) {
  if (lowIsBad) return v < red ? C_RED : v < amber ? C_ORANGE : C_TEXT;
  return v >= red ? C_RED : v >= amber ? C_ORANGE : C_TEXT;
}

void updateInfo() {
  if (!infoPanel) return;
  char up[24];
  if (WiFi.status() == WL_CONNECTED) {
    int rssi = WiFi.RSSI();
    infoLine(infoMine[0], level(rssi, -70, -80, true), "Wi-Fi %d dBm", rssi);
    infoLine(infoMine[1], C_MUTED, "AP %s", WiFi.BSSIDstr().c_str());
    infoLine(infoMine[2], C_MUTED, "IP %s", WiFi.localIP().toString().c_str());
  } else {
    infoLine(infoMine[0], C_RED, "No Wi-Fi");
    infoLine(infoMine[1], C_MUTED, "AP -");
    infoLine(infoMine[2], C_MUTED, "IP -");
  }
  if (failedLooks) infoLine(infoMine[3], C_RED, "Pi: %d looks failed", failedLooks);
  else if (lastOkAt) infoLine(infoMine[3], C_TEXT, "Pi answered %lus ago", (unsigned long)((millis() - lastOkAt) / 1000));
  else infoLine(infoMine[3], C_MUTED, "Pi: not yet");
  fmtUp(up, sizeof up, millis() / 1000);
  infoLine(infoMine[4], C_TEXT, "Up %s", up);
  infoLine(infoMine[5], strcmp(bootWhy.c_str(), "Crashed") == 0 || bootWhy.startsWith("Froze") ? C_ORANGE : C_MUTED, "Start: %s", bootWhy.c_str());
  infoLine(infoMine[6], level(ESP.getFreeHeap() / 1024, 40, 20, true), "Memory %lu KB free", (unsigned long)(ESP.getFreeHeap() / 1024));
  infoLine(infoMine[7], C_MUTED, "Built %s", __DATE__);

  JsonObject pi = snap["pi"];
  if (!haveSnap || pi.isNull()) {
    for (auto l : infoPi) infoLine(l, C_MUTED, "-");
    return;
  }
  if (pi["mem"].isNull()) infoLine(infoPi[0], C_MUTED, "Memory -");
  else infoLine(infoPi[0], level(pi["mem"] | 0, 200, 100, true), "Memory %d MB free", (int)(pi["mem"] | 0));
  int cpus = pi["cpus"] | 4;
  if (pi["load"].isNull()) infoLine(infoPi[1], C_MUTED, "Load -");
  else infoLine(infoPi[1], level(pi["load"] | 0.0f, cpus, cpus * 2), "Load %.2f", (float)(pi["load"] | 0.0f));
  if (pi["temp"].isNull()) infoLine(infoPi[2], C_MUTED, "Temperature -");
  else infoLine(infoPi[2], level(pi["temp"] | 0.0f, 70, 80), "Temperature %.0f\xC2\xB0", (float)(pi["temp"] | 0.0f));
  fmtUp(up, sizeof up, pi["up"] | 0);
  infoLine(infoPi[3], C_TEXT, "Up %s", up);
  const char *names[2][2] = {{"zigbee2mqtt", "Zigbee"}, {"mosquitto", "MQTT"}};
  for (int i = 0; i < 2; i++) {
    JsonVariant v = pi["services"][names[i][0]];
    if (v.isNull()) infoLine(infoPi[4 + i], C_MUTED, "%s -", names[i][1]);
    else if (v.as<bool>()) infoLine(infoPi[4 + i], C_GREEN, "%s running", names[i][1]);
    else infoLine(infoPi[4 + i], C_RED, "%s stopped", names[i][1]);
  }
}

void closeInfo(lv_event_t * = nullptr) {
  if (infoPanel) lv_obj_del(infoPanel);
  infoPanel = nullptr;
}

void onInfoRefresh(lv_event_t *) {
  lastFetch = millis();
  fetchSnapshot();
  updateInfo();
}

void onInfoRestart(lv_event_t *) {
  if (restartArmedAt && millis() - restartArmedAt < 4000) restartBecause("Restart button");
  restartArmedAt = millis();
  lv_label_set_text(restartLbl, "Tap again");
}

lv_obj_t *infoCard(int x, const char *icon, const char *title, lv_obj_t **rows, int n) {
  lv_obj_t *c = card(infoPanel, x, 30, 146, 166);
  cardTitle(c, icon, title);
  for (int i = 0; i < n; i++) {
    rows[i] = label(c, &dos_16, C_TEXT, "");
    lv_obj_set_pos(rows[i], 0, 18 + i * 16);
    lv_obj_set_size(rows[i], 134, 16);  // one line: a long one ends in "..." (without a height, it wrapped onto the next row)
    lv_label_set_long_mode(rows[i], LV_LABEL_LONG_DOT);
  }
  return c;
}

void openInfo() {
  if (infoPanel) return;
  infoPanel = panel();
  lv_obj_t *t = label(infoPanel, &icons_16, C_TEXT, I_INFO "  Info");
  lv_obj_set_pos(t, 2, 5);
  lv_obj_t *x = button(infoPanel, I_XMARK, 44, 30, closeInfo, nullptr);
  lv_obj_set_style_text_font(x, &icons_16, 0);
  lv_obj_align(x, LV_ALIGN_TOP_RIGHT, 0, 0);
  infoCard(0, I_WIFI, "THIS DISPLAY", infoMine, INFO_MINE);
  infoCard(154, I_SENSOR, "THE PI", infoPi, INFO_PI);
  lv_obj_t *r = button(infoPanel, "Refresh now", 146, 26, onInfoRefresh, nullptr);
  lv_obj_set_pos(r, 0, 198);
  lv_obj_t *rs = button(infoPanel, I_POWER " Restart", 146, 26, onInfoRestart, nullptr, &restartLbl);
  lv_obj_set_style_text_font(rs, &icons_16, 0);
  lv_obj_set_pos(rs, 154, 198);
  restartArmedAt = 0;
  updateInfo();
}

void onClockPress(lv_event_t *e) {
  lv_event_code_t code = lv_event_get_code(e);
  if (code == LV_EVENT_PRESSED) clockPressAt = millis();
  else if (code == LV_EVENT_PRESSING && clockPressAt && millis() - clockPressAt >= INFO_HOLD_MS) {
    clockPressAt = 0;
    openInfo();
  } else if (code == LV_EVENT_RELEASED || code == LV_EVENT_PRESS_LOST) clockPressAt = 0;
}

// --- alerts ---------------------------------------------------------------------------------
const char *alertGlyph(const char *key) {
  static const struct { const char *key, *glyph; } map[] = {
      {"bell", I_BELL}, {"warn", I_WARN}, {"battery", I_BATTERY}, {"cloud", I_CLOUD}, {"soap", I_SOAP},
      {"shirt", I_SHIRT}, {"drop", I_DROP}, {"fire", I_FIRE}, {"bulb", I_BULB}, {"sensor", I_SENSOR}, {"wifi", I_WIFI}};
  for (auto &m : map)
    if (strcmp(key, m.key) == 0) return m.glyph;
  return I_INFO;
}

lv_color_t levelColor(const char *level) {
  return strcmp(level, "critical") == 0 ? C_RED : strcmp(level, "warning") == 0 ? C_ORANGE : C_ACCENT;
}

// The LED on the back: red for the alarm or the boiler, blue for the doorbell, or off.
void setLed(const char *level) {
  bool red = level && strcmp(level, "info") != 0, blue = level && !red;
  digitalWrite(LED_R, red ? LOW : HIGH);
  digitalWrite(LED_B, blue ? LOW : HIGH);
}

lv_obj_t *panel() {  // full screen, over everything
  lv_obj_t *p = lv_obj_create(lv_layer_top());
  lv_obj_set_size(p, SCREEN_W, SCREEN_H);
  lv_obj_set_style_bg_color(p, C_BG, 0);
  lv_obj_set_style_bg_opa(p, LV_OPA_COVER, 0);
  lv_obj_set_style_radius(p, 0, 0);
  lv_obj_set_style_pad_all(p, 10, 0);
  lv_obj_set_scrollbar_mode(p, LV_SCROLLBAR_MODE_OFF);
  return p;
}

void closeUrgent() {
  if (urgentPanel) lv_obj_del(urgentPanel);
  urgentPanel = nullptr;
  urgentId = "";
  setLed(nullptr);
}

void dismiss(const String &id) {
  for (auto &d : dismissed)
    if (d == id) return;
  for (int i = 7; i > 0; i--) dismissed[i] = dismissed[i - 1];
  dismissed[0] = id;
}

bool isDismissed(const String &id) {
  for (auto &d : dismissed)
    if (d.length() && d == id) return true;
  return false;
}

void onUrgentClose(lv_event_t *) {
  dismiss(urgentId);
  closeUrgent();
}

void onUrgentDisarm(lv_event_t *) {
  dismiss(urgentId);
  closeUrgent();
  JsonDocument body;
  body["what"] = "security";
  body["mode"] = "off";
  sendAction(body);
}

// An urgent alert (the alarm, the boiler, the doorbell) takes over the screen, lit even at night.
void showUrgent(JsonObject a) {
  closeUrgent();
  urgentId = (const char *)(a["id"] | "");
  urgentKind = strcmp(a["kind"] | "", "alarm") == 0 ? "alarm" : "";
  lv_color_t c = levelColor(a["level"] | "critical");
  urgentPanel = panel();
  lv_obj_set_style_border_color(urgentPanel, c, 0);
  lv_obj_set_style_border_width(urgentPanel, 3, 0);
  lv_obj_t *icon = label(urgentPanel, &icons_48, c, alertGlyph(a["icon"] | ""));
  lv_obj_align(icon, LV_ALIGN_TOP_MID, 0, 6);
  lv_obj_t *title = label(urgentPanel, &dos_20, C_TEXT, a["title"] | "");
  lv_obj_set_width(title, SCREEN_W - 40);
  lv_obj_set_style_text_align(title, LV_TEXT_ALIGN_CENTER, 0);
  lv_obj_align(title, LV_ALIGN_TOP_MID, 0, 66);
  lv_obj_t *detail = label(urgentPanel, &dos_16, C_MUTED, a["detail"] | "");
  lv_obj_set_width(detail, SCREEN_W - 40);
  lv_obj_set_style_text_align(detail, LV_TEXT_ALIGN_CENTER, 0);
  lv_obj_align_to(detail, title, LV_ALIGN_OUT_BOTTOM_MID, 0, 6);
  if (strcmp(urgentKind, "alarm") == 0) {
    lv_obj_t *dis = button(urgentPanel, I_SHIELD " Disarm", 140, 44, onUrgentDisarm, nullptr);
    lv_obj_set_style_text_font(dis, &icons_16, 0);
    lv_obj_set_style_bg_color(dis, C_RED, 0);
    lv_obj_align(dis, LV_ALIGN_BOTTOM_LEFT, 6, -4);
    lv_obj_t *cl = button(urgentPanel, "Close", 120, 44, onUrgentClose, nullptr);
    lv_obj_align(cl, LV_ALIGN_BOTTOM_RIGHT, -6, -4);
  } else {
    lv_obj_t *cl = button(urgentPanel, "Close", 160, 44, onUrgentClose, nullptr);
    lv_obj_align(cl, LV_ALIGN_BOTTOM_MID, 0, -4);
  }
  setLed(a["level"] | "critical");
  wake();
}

void onListClose(lv_event_t *) {
  if (listPanel) lv_obj_del(listPanel);
  listPanel = nullptr;
}

// Tapping the alert strip on Home: all of them.
void onAlertList(lv_event_t *) {
  if (listPanel || !haveSnap || snap["alerts"].size() == 0) return;
  listPanel = panel();
  lv_obj_set_flex_flow(listPanel, LV_FLEX_FLOW_COLUMN);
  lv_obj_set_style_pad_row(listPanel, 6, 0);
  lv_obj_t *head = box(listPanel);
  lv_obj_set_size(head, lv_pct(100), 30);
  lv_obj_t *t = label(head, &icons_16, C_TEXT, I_BELL "  Alerts");
  lv_obj_align(t, LV_ALIGN_LEFT_MID, 2, 0);
  lv_obj_t *x = button(head, I_XMARK, 44, 30, onListClose, nullptr);
  lv_obj_set_style_text_font(x, &icons_16, 0);
  lv_obj_align(x, LV_ALIGN_RIGHT_MID, 0, 0);
  for (JsonObject a : snap["alerts"].as<JsonArray>()) {
    lv_obj_t *row = box(listPanel);
    lv_obj_set_size(row, lv_pct(100), 42);
    dosBox(row);
    lv_obj_set_style_pad_hor(row, 8, 0);
    lv_obj_t *i = label(row, &icons_20, levelColor(a["level"] | ""), alertGlyph(a["icon"] | ""));
    lv_obj_align(i, LV_ALIGN_LEFT_MID, 0, 0);
    lv_obj_t *tt = label(row, &dos_16, C_TEXT, a["title"] | "");
    lv_obj_set_pos(tt, 30, 3);
    lv_obj_set_size(tt, 250, 16);
    lv_label_set_long_mode(tt, LV_LABEL_LONG_DOT);
    lv_obj_t *dd = label(row, &dos_16, C_MUTED, a["detail"] | "");
    lv_obj_set_pos(dd, 30, 20);
    lv_obj_set_size(dd, 250, 16);
    lv_label_set_long_mode(dd, LV_LABEL_LONG_DOT);
  }
}

void updateAlerts(JsonArray alerts) {
  // Closed urgent alerts that have gone are forgotten, so they show again if they come back.
  for (auto &d : dismissed) {
    bool still = false;
    for (JsonObject a : alerts) still |= d == (const char *)(a["id"] | "");
    if (!still) d = "";
  }
  // The urgent one to show: the first that hasn't been closed.
  JsonObject show;
  for (JsonObject a : alerts)
    if ((a["urgent"] | false) && !isDismissed(a["id"] | "")) {
      show = a;
      break;
    }
  if (show.isNull()) {
    if (urgentPanel) closeUrgent();
  } else if (!urgentPanel || urgentId != (const char *)(show["id"] | "")) {
    showUrgent(show);
  }
}

// --- the board ------------------------------------------------------------------------------
// One screen, nothing to switch between, and little to read: the time and date on one line with
// the alarm as a button beside them; the heating and the next prayer (or an alert in their
// place); and the rest of the screen is the lamp boxes. A DOS program's look: green on black,
// boxes with square corners, a lamp that's on shown in reverse (black on green).
static const int TOP_H = 36, INFO_Y = 40, INFO_H = 30, BTN_Y = 76, BTN_H = 96, OFF_Y = 178, OFF_H = 54;

// A big box: a word, big, and a smaller one under it (or beside it, for All off).
lv_obj_t *bigButton(lv_obj_t *parent, int x, int y, int w, int h, bool column, lv_event_cb_t cb, void *user,
                    lv_obj_t **big, lv_obj_t **small) {
  lv_obj_t *b = lv_btn_create(parent);
  lv_obj_set_pos(b, x, y);
  lv_obj_set_size(b, w, h);
  dosBox(b, C_MUTED);
  dosPress(b);
  lv_obj_set_style_text_color(b, C_TEXT, 0);
  lv_obj_set_flex_flow(b, column ? LV_FLEX_FLOW_COLUMN : LV_FLEX_FLOW_ROW);
  lv_obj_set_flex_align(b, LV_FLEX_ALIGN_CENTER, LV_FLEX_ALIGN_CENTER, LV_FLEX_ALIGN_CENTER);
  lv_obj_set_style_pad_row(b, 8, 0);
  lv_obj_set_style_pad_column(b, 12, 0);
  lv_obj_add_event_cb(b, cb, LV_EVENT_CLICKED, user);
  *big = lv_label_create(b);
  lv_obj_set_style_text_font(*big, column ? &dos_32 : &dos_20, 0);
  *small = lv_label_create(b);
  lv_obj_set_style_text_font(*small, column ? &dos_16 : &dos_20, 0);
  return b;
}

void buildUi() {
  lv_obj_t *s = lv_scr_act();
  lv_obj_set_style_bg_color(s, C_BG, 0);
  lv_obj_set_style_pad_all(s, 8, 0);
  lv_obj_clear_flag(s, LV_OBJ_FLAG_SCROLLABLE);
  const int W = SCREEN_W - 16;

  lblClock = label(s, &dos_32, C_ACCENT, "--:--");
  lv_obj_set_pos(lblClock, 0, 2);
  lv_obj_add_flag(lblClock, LV_OBJ_FLAG_CLICKABLE);  // hold it for the info panel
  lv_obj_add_event_cb(lblClock, onClockPress, LV_EVENT_ALL, nullptr);
  lblDate = label(s, &dos_16, C_MUTED, "");
  lv_obj_set_pos(lblDate, 92, 10);

  // The alarm, in a word (dim when off, green-blue in night mode, red when away). Tap: night
  // mode, or disarm, after a "sure?".
  alarmBtn = button(s, "", 96, TOP_H, onNightButton, nullptr, &alarmIc);
  lv_obj_align(alarmBtn, LV_ALIGN_TOP_RIGHT, 0, 0);

  rowInfo = box(s);
  lv_obj_set_pos(rowInfo, 0, INFO_Y);
  lv_obj_set_size(rowInfo, W, INFO_H);
  txtHeat = label(rowInfo, &dos_20, C_TEXT, "");
  lv_obj_align(txtHeat, LV_ALIGN_LEFT_MID, 2, 0);
  txtPrayer = label(rowInfo, &dos_20, C_TEXT, "");
  lv_obj_align(txtPrayer, LV_ALIGN_RIGHT_MID, -2, 0);

  rowAlert = box(s);
  lv_obj_set_pos(rowAlert, 0, INFO_Y);
  lv_obj_set_size(rowAlert, W, INFO_H);
  lv_obj_set_style_bg_opa(rowAlert, LV_OPA_COVER, 0);
  lv_obj_add_flag(rowAlert, LV_OBJ_FLAG_CLICKABLE);
  lv_obj_add_event_cb(rowAlert, onAlertList, LV_EVENT_CLICKED, nullptr);
  icAlert = label(rowAlert, &icons_20, C_TEXT, "");
  lv_obj_align(icAlert, LV_ALIGN_LEFT_MID, 6, 0);
  txtAlert = label(rowAlert, &dos_16, C_TEXT, "");
  lv_obj_set_size(txtAlert, W - 40, 16);  // one line, cut short with "..."
  lv_label_set_long_mode(txtAlert, LV_LABEL_LONG_DOT);
  lv_obj_align(txtAlert, LV_ALIGN_LEFT_MID, 34, 0);
  lv_obj_add_flag(rowAlert, LV_OBJ_FLAG_HIDDEN);

  const int gap = 8, w = (W - gap) / 2;
  for (int i = 0; i < QUICK; i++)
    lampBtn[i] = bigButton(s, i * (w + gap), BTN_Y, w, BTN_H, true, onLamp, (void *)(intptr_t)i, &lampLbl[i], &lampIc[i]);
  allOffBtn = bigButton(s, 0, OFF_Y, W, OFF_H, false, onAllOff, nullptr, &allOffLbl, &allOffIc);
  lv_label_set_text(allOffLbl, "ALL OFF");

  // Errors and "sending..." float above the buttons.
  lblStatus = label(lv_layer_top(), &icons_14, C_MUTED, I_WIFI " Connecting to Wi-Fi...");
  lv_obj_set_style_bg_color(lblStatus, C_BAR, 0);
  lv_obj_set_style_bg_opa(lblStatus, LV_OPA_COVER, 0);
  lv_obj_set_style_border_color(lblStatus, C_LINE, 0);
  lv_obj_set_style_border_width(lblStatus, 1, 0);
  lv_obj_set_style_pad_hor(lblStatus, 8, 0);
  lv_obj_set_style_pad_ver(lblStatus, 3, 0);
  lv_obj_align(lblStatus, LV_ALIGN_BOTTOM_MID, 0, -(OFF_H + 12));
}

void showLamp(int i, bool on) {
  lampOn[i] = on;
  lv_obj_set_style_bg_color(lampBtn[i], on ? C_ACCENT : C_BG, 0);  // on: reverse, black on green
  lv_obj_set_style_text_color(lampBtn[i], on ? lv_color_black() : C_TEXT, 0);
  lv_obj_set_style_border_color(lampBtn[i], on ? C_ACCENT : C_MUTED, 0);
  lv_label_set_text(lampIc[i], on ? "[ ON ]" : "[ OFF ]");
}

// --- the logbook, as on a DOS screen ---------------------------------------------------------
// A strip along the top (the time, the date and the alarm), then the logbook's lines with the
// newest at the bottom, over a prompt with a blinking cursor. A new line from the Pi is typed out
// at the prompt, a letter at a time, then "enter" moves it up with the others. The lines are one
// label (it wraps long ones, and the box cuts off the oldest at the top); the prompt is another,
// so typing only redraws the bottom of the screen.
static const int LOG_KEEP = 16;        // lines kept (the Pi sends 16; about 12 fit)
static const int LOG_TYPE_MAX = 5;     // more new lines than this at once: the older ones just appear
static const uint32_t TYPE_MS = 45;    // a letter about this often (a little uneven, like typing)
static const uint32_t ENTER_MS = 600;  // a typed line waits this long before "enter"
static const int STRIP_H = 24;
#define PROMPT "C:\\HOUSE>"

struct LogLine {
  String w, x;  // when, and what
  uint8_t alert;  // 1: the door, the alarm or a critical warning (red); 2: a warning (amber)
};
LogLine logLines[LOG_KEEP];  // newest first, as the Pi sends them
int logCount = 0;
int logPending = 0;          // the newest lines not typed yet (the oldest of them is being typed)
String logTopKey;            // the newest line we've seen, to tell what's new
int typed = 0;               // letters of the line being typed so far
uint32_t typedAt = 0, typedDoneAt = 0, blinkAt = 0;
bool cursorOn = true;
lv_obj_t *lfClock, *lfState, *lfLines, *lfPrompt;

String logKey(JsonObject e) { return String((const char *)(e["w"] | "")) + "|" + (const char *)(e["x"] | ""); }
String lineText(const LogLine &l) { return l.w + " " + l.x; }

// The lines already "entered", oldest at the top; the time dim, the door and the alarm red, warnings amber.
void drawLogLines() {
  String t;
  t.reserve(LOG_KEEP * 72);
  for (int i = logCount - 1; i >= logPending; i--) {
    t += "#1f9a45 " + logLines[i].w + "# ";
    if (logLines[i].alert) t += String(logLines[i].alert == 1 ? "#ff5040 " : "#ffb000 ") + logLines[i].x + "#";
    else t += logLines[i].x;
    if (i > logPending) t += "\n";
  }
  lv_label_set_text(lfLines, t.c_str());
}

// The prompt: what's been typed of the next line, and the cursor.
void drawPrompt() {
  String t = "#00ff41 " PROMPT "#";
  if (logPending > 0) t += lineText(logLines[logPending - 1]).substring(0, typed);
  t += cursorOn ? "_" : " ";
  lv_label_set_text(lfPrompt, t.c_str());
}

// The Pi's newest lines: work out which are new since last time, to type them out.
void takeLog(JsonArray log) {
  if (log.isNull()) return;
  String top = log.size() ? logKey(log[0]) : "";
  int fresh = 0;
  bool found = true;
  if (logTopKey.length() && top != logTopKey) {
    found = false;
    for (int i = 0; i < (int)log.size(); i++)
      if (logKey(log[i]) == logTopKey) {
        fresh = i;
        found = true;
        break;
      }
  }
  if (!found) logPending = typed = 0;  // the line we knew has gone (tidied away): just show them all
  logTopKey = top;
  logCount = 0;
  for (JsonObject e : log) {
    if (logCount >= LOG_KEEP) break;
    LogLine &l = logLines[logCount++];
    l.w = (const char *)(e["w"] | "");
    l.x = (const char *)(e["x"] | "");
    l.alert = e["a"] | 0;
  }
  int was = logPending;
  logPending = min(min(logPending + fresh, LOG_TYPE_MAX), logCount);
  if (logPending < was + fresh) typed = 0;  // more than LOG_TYPE_MAX came: start the oldest typed one afresh
  drawLogLines();
  drawPrompt();
}

// Called often (the loop): a letter, an "enter", or the cursor's blink.
void logTick() {
  if (!logFace) return;
  uint32_t now = millis();
  if (logPending > 0) {
    int len = lineText(logLines[logPending - 1]).length();
    if (typed < len) {
      if (now - typedAt >= TYPE_MS + random(0, 40)) {
        typedAt = now;
        typed++;
        cursorOn = true;
        drawPrompt();
      }
    } else if (!typedDoneAt) {
      typedDoneAt = now;
    } else if (now - typedDoneAt >= ENTER_MS) {  // "enter": up it goes, and a fresh prompt
      logPending--;
      typed = 0;
      typedDoneAt = 0;
      drawLogLines();
      drawPrompt();
    }
  } else if (now - blinkAt >= 500) {
    blinkAt = now;
    cursorOn = !cursorOn;
    drawPrompt();
  }
}

// The strip along the top: the time and date, and the alarm.
void updateLogTop() {
  if (!logFace) return;
  struct tm t;
  char s[48];
  if (localNow(t) && t.tm_year >= 120) {
    strftime(s, sizeof s, "%H:%M  #1f9a45 %a %e %b#", &t);
    lv_label_set_text(lfClock, s);
  }
  if (!haveSnap) return;
  const char *mode = snap["security"]["mode"] | "off";
  bool night = strcmp(mode, "night") == 0, away = strcmp(mode, "armed") == 0;
  lv_label_set_text(lfState, night ? "NIGHT MODE" : away ? "ARMED" : "DISARMED");
  lv_obj_set_style_bg_color(lfState, night ? C_PURPLE : away ? C_RED : C_MUTED, 0);
}

void buildLogFace() {
  logFace = lv_obj_create(lv_layer_top());
  lv_obj_remove_style_all(logFace);
  lv_obj_set_size(logFace, SCREEN_W, SCREEN_H);
  lv_obj_set_style_bg_color(logFace, C_BG, 0);
  lv_obj_set_style_bg_opa(logFace, LV_OPA_COVER, 0);
  lv_obj_clear_flag(logFace, LV_OBJ_FLAG_SCROLLABLE);

  lv_obj_t *strip = box(logFace);
  lv_obj_set_size(strip, SCREEN_W, STRIP_H);
  lv_obj_set_style_bg_color(strip, C_BAR, 0);
  lv_obj_set_style_bg_opa(strip, LV_OPA_COVER, 0);
  lv_obj_set_style_border_color(strip, C_LINE, 0);
  lv_obj_set_style_border_width(strip, 1, 0);
  lv_obj_set_style_border_side(strip, LV_BORDER_SIDE_BOTTOM, 0);
  lfClock = label(strip, &dos_16, C_ACCENT, "--:--");
  lv_label_set_recolor(lfClock, true);
  lv_obj_align(lfClock, LV_ALIGN_LEFT_MID, 6, 0);
  lfState = label(strip, &dos_16, lv_color_black(), "");
  lv_obj_set_style_bg_opa(lfState, LV_OPA_COVER, 0);
  lv_obj_set_style_pad_hor(lfState, 6, 0);
  lv_obj_set_style_pad_ver(lfState, 1, 0);
  lv_obj_align(lfState, LV_ALIGN_RIGHT_MID, -4, 0);

  // The lines and the prompt, at the bottom; what doesn't fit goes off the top (the box cuts it off).
  lv_obj_t *page = box(logFace);
  const int rows = (SCREEN_H - STRIP_H - 4) / 16;  // whole lines only (13): none cut in half at the top
  lv_obj_set_pos(page, 0, SCREEN_H - rows * 16 - 2);
  lv_obj_set_size(page, SCREEN_W, rows * 16 + 2);
  lv_obj_set_style_pad_hor(page, 4, 0);
  lv_obj_set_style_pad_bottom(page, 2, 0);
  lv_obj_set_flex_flow(page, LV_FLEX_FLOW_COLUMN);
  lv_obj_set_flex_align(page, LV_FLEX_ALIGN_END, LV_FLEX_ALIGN_START, LV_FLEX_ALIGN_START);
  lfLines = label(page, &dos_16, C_TEXT, "");
  lfPrompt = label(page, &dos_16, C_TEXT, "");
  for (lv_obj_t *l : {lfLines, lfPrompt}) {
    lv_obj_set_width(l, SCREEN_W - 8);
    lv_label_set_long_mode(l, LV_LABEL_LONG_WRAP);
    lv_label_set_recolor(l, true);
  }
  drawPrompt();
  lv_obj_add_flag(logFace, LV_OBJ_FLAG_HIDDEN);
}

void updateClock() {
  struct tm t;
  if (!localNow(t) || t.tm_year < 120) return;
  char s[32];
  updateLogTop();
  strftime(s, sizeof s, "%H:%M", &t);
  lv_label_set_text(lblClock, s);
  strftime(s, sizeof s, "%a %e %b", &t);  // "Sat  5 Dec"
  lv_label_set_text(lblDate, s);
}

void updateUi() {
  if (!haveSnap) return;
  updatingUi = true;
  char s[120];

  // The house's time zone, for the clock (set once, from the Pi).
  const char *tz = snap["tz"] | "";
  if (*tz && strcmp(tz, tzSet) != 0) {
    strlcpy(tzSet, tz, sizeof tzSet);
    setenv("TZ", tzSet, 1);
    tzset();
  }

  // The heating: the temperature inside, orange while it's heating
  JsonObject h = snap["heating"];
  if (!h.isNull() && !h["temp"].isNull()) {
    bool firing = h["heating"] | false;
    snprintf(s, sizeof s, "%s %.1f\xC2\xB0", firing ? "HEAT" : "IN", (float)h["temp"]);
    lv_label_set_text(txtHeat, s);
    lv_obj_set_style_text_color(txtHeat, firing ? C_ORANGE : C_TEXT, 0);
  } else {
    lv_label_set_text(txtHeat, "");
  }

  // The next prayer
  JsonObject next = snap["prayers"]["next"];
  if (!next.isNull()) {
    snprintf(s, sizeof s, "%s %s", (const char *)(next["name"] | ""), (const char *)(next["start"] | ""));
    for (char *c = s; *c && *c != ' '; c++) *c = toupper(*c);  // ISHA 18:05
    lv_label_set_text(txtPrayer, s);
  } else {
    lv_label_set_text(txtPrayer, "");
  }
  lv_obj_align(txtPrayer, LV_ALIGN_RIGHT_MID, -2, 0);

  // The alarm's button: its icon says the state
  JsonObject sec = snap["security"];
  const char *mode = sec["mode"] | "off";
  bool leaving = sec["leaving"] | false;
  bool night = strcmp(mode, "night") == 0, away = strcmp(mode, "armed") == 0;
  lv_label_set_text(alarmIc, leaving ? "LEAVING" : night ? "NIGHT" : away ? "ARMED" : "ALARM");
  lv_color_t ac = leaving ? C_ORANGE : night ? C_PURPLE : away ? C_RED : C_MUTED;
  lv_obj_set_style_text_color(alarmBtn, ac, 0);
  lv_obj_set_style_border_color(alarmBtn, ac, 0);

  // An alert, when there is one, in place of the heating and prayer
  JsonArray alerts = snap["alerts"];
  JsonObject top = alerts[0];
  if (!top.isNull()) {
    const char *level = top["level"] | "info";
    if (alerts.size() > 1) snprintf(s, sizeof s, "%s  (+%d)", (const char *)(top["title"] | ""), (int)alerts.size() - 1);
    else snprintf(s, sizeof s, "%s", (const char *)(top["title"] | ""));
    lv_label_set_text(icAlert, alertGlyph(top["icon"] | ""));
    lv_obj_set_style_text_color(icAlert, levelColor(level), 0);
    lv_label_set_text(txtAlert, s);
    lv_obj_set_style_bg_color(rowAlert, strcmp(level, "critical") == 0 ? lv_color_hex(0x3a1a22) : strcmp(level, "warning") == 0 ? lv_color_hex(0x33281a) : C_CARD, 0);
    lv_obj_set_style_border_color(rowAlert, levelColor(level), 0);
    lv_obj_set_style_border_width(rowAlert, 1, 0);
    lv_obj_clear_flag(rowAlert, LV_OBJ_FLAG_HIDDEN);
    lv_obj_add_flag(rowInfo, LV_OBJ_FLAG_HIDDEN);
  } else {
    lv_obj_add_flag(rowAlert, LV_OBJ_FLAG_HIDDEN);
    lv_obj_clear_flag(rowInfo, LV_OBJ_FLAG_HIDDEN);
  }
  updateAlerts(alerts);

  // The lamp buttons
  JsonArray quick = snap["quick"];
  for (int i = 0; i < QUICK; i++) {
    JsonObject q = quick[i];
    if (q.isNull() || !(q["found"] | false)) {
      lampRoom[i] = "";
      lv_label_set_text(lampLbl[i], "-");
      showLamp(i, false);
      continue;
    }
    lampRoom[i] = (const char *)(q["room"] | "");
    lampName[i] = (const char *)(q["lamp"] | "");
    lv_label_set_text(lampLbl[i], q["label"] | "");
    showLamp(i, q["on"] | false);
    if (q["error"] | false) lv_obj_set_style_text_color(lampBtn[i], C_RED, 0);
  }
  int on = snap["lamps_on"] | 0;
  if (on) snprintf(s, sizeof s, "(%d ON)", on);
  else snprintf(s, sizeof s, "(ALL OFF)");
  lv_label_set_text(allOffIc, s);
  lv_obj_set_style_text_color(allOffBtn, on ? C_TEXT : C_MUTED, 0);

  takeLog(snap["log"]);
  updateLogTop();

  updatingUi = false;
  updateInfo();
}

// --- a look at the screen from the network (http://bedside.local/screen.bmp?key=OTA_PASSWORD) ---
bool webAllowed() {
  if (web.arg("key") == OTA_PASSWORD) return true;
  web.send(403, "text/plain", "key?");
  return false;
}

void sendScreenshot() {
  if (!webAllowed()) return;
  const int w = SCREEN_W, h = SCREEN_H, row = w * 3, size = 54 + row * h;
  uint8_t head[54] = {'B', 'M'};
  auto put32 = [&](int at, uint32_t v) { for (int i = 0; i < 4; i++) head[at + i] = (v >> (8 * i)) & 0xff; };
  put32(2, size);
  put32(10, 54);
  put32(14, 40);
  put32(18, w);
  put32(22, (uint32_t)-h);  // top row first
  head[26] = 1;
  head[28] = 24;
  put32(34, row * h);
  web.setContentLength(size);
  web.send(200, "image/bmp", "");
  WiFiClient client = web.client();
  client.write(head, sizeof head);
  // Draw the whole screen again (top to bottom, in full-width bands), sending each band as it goes.
  lv_refr_now(NULL);
  lv_obj_invalidate(lv_scr_act());
  capture = &client;
  lv_refr_now(NULL);
  capture = nullptr;
}

void showInfo() {
  if (!webAllowed()) return;
  if (web.arg("close").length()) closeInfo();
  else openInfo();
  wake();
  lv_refr_now(NULL);
  web.send(200, "text/plain", "ok");
}

// The screen-saver on (?on=1) or the board (?on=0), for screenshots.
void showSaver() {
  if (!webAllowed()) return;
  if (web.arg("on") == "1") {
    lastTouch = millis() - SAVER_AFTER_MS - 1;
    backlightTick();
  } else {
    wake();
  }
  lv_refr_now(NULL);
  web.send(200, "text/plain", "ok");
}

// --- start and run --------------------------------------------------------------------------
void setup() {
  loopBeat = millis();
  xTaskCreatePinnedToCore(freezeWatch, "freezeWatch", 2048, nullptr, 1, nullptr, 0);  // loop() runs on core 1
  Serial.begin(115200);
  bootWhy = startReason();
  Serial.printf("started: %s\n", bootWhy.c_str());
  for (int pin : {LED_R, LED_G, LED_B}) {
    pinMode(pin, OUTPUT);
    digitalWrite(pin, HIGH);  // LED off
  }

  tft.init();
  tft.setRotation(1);  // landscape, USB on the right
  ledcSetup(0, 5000, 8);
  ledcAttachPin(TFT_BL, 0);
  setBacklight(BRIGHT_DAY);

  touchSpi.begin(XPT_CLK, XPT_MISO, XPT_MOSI, XPT_CS);
  touch.begin(touchSpi);
  touch.setRotation(1);

  lv_init();
  buf1 = (lv_color_t *)heap_caps_malloc(SCREEN_W * 20 * sizeof(lv_color_t), MALLOC_CAP_8BIT);
  lv_disp_draw_buf_init(&drawBuf, buf1, NULL, SCREEN_W * 20);
  static lv_disp_drv_t dispDrv;
  lv_disp_drv_init(&dispDrv);
  dispDrv.hor_res = SCREEN_W;
  dispDrv.ver_res = SCREEN_H;
  dispDrv.flush_cb = flushDisplay;
  dispDrv.draw_buf = &drawBuf;
  lv_disp_t *disp = lv_disp_drv_register(&dispDrv);
  lv_theme_default_init(disp, lv_palette_main(LV_PALETTE_GREEN), lv_palette_main(LV_PALETTE_RED), true, &dos_16);
  static lv_indev_drv_t indevDrv;
  lv_indev_drv_init(&indevDrv);
  indevDrv.type = LV_INDEV_TYPE_POINTER;
  indevDrv.read_cb = readTouch;
  lv_indev_drv_register(&indevDrv);

  buildUi();
  buildLogFace();

  WiFi.mode(WIFI_STA);
  WiFi.setHostname("bedside");
  WiFi.setAutoReconnect(true);
  WiFi.setSleep(true);  // Bluetooth shares the radio, which needs the Wi-Fi's power saving on
  // The house has the router and extenders under one name: join the strongest, not the first found.
  WiFi.setScanMethod(WIFI_ALL_CHANNEL_SCAN);
  WiFi.setSortMethod(WIFI_CONNECT_AP_BY_SIGNAL);
  WiFi.begin(WIFI_SSID, WIFI_PASSWORD);
  configTzTime("GMT0BST,M3.5.0/1,M10.5.0", "pool.ntp.org", "time.google.com");
  bleListen::begin();
  lastTouch = millis();
}

void loop() {
  loopBeat = millis();
  lv_timer_handler();
  logTick();
  uint32_t now = millis();

  if (WiFi.status() == WL_CONNECTED) {
    if (!otaStarted) {
      ArduinoOTA.setHostname("bedside");
      ArduinoOTA.setPassword(OTA_PASSWORD);
      ArduinoOTA.onProgress([](unsigned int, unsigned int) { loopBeat = millis(); });  // an update blocks loop() for a while
      ArduinoOTA.onEnd([]() {  // it restarts itself after an update: say why
        strlcpy(restartNote, "Update installed", sizeof restartNote);
        restartMagic = RESTART_MAGIC;
      });
      ArduinoOTA.begin();
      web.on("/screen.bmp", sendScreenshot);
      web.on("/saver", showSaver);
      web.on("/type", []() {  // type out the newest n lines again, to see it: /type?n=2&key=...
        if (!webAllowed()) return;
        logPending = min(max((int)web.arg("n").toInt(), 1), min(logCount, LOG_TYPE_MAX));
        typed = typedDoneAt = 0;
        drawLogLines();
        drawPrompt();
        web.send(200, "text/plain", "typing");
      });
      web.on("/info", showInfo);
      web.on("/ble", []() {
        if (webAllowed()) web.send(200, "text/plain", bleListen::info());
      });
      web.begin();
      otaStarted = true;
      Serial.printf("Wi-Fi: %s\n", WiFi.localIP().toString().c_str());
      lastFetch = 0;
    }
    ArduinoOTA.handle();
    web.handleClient();
    bleListen::tick(DASHBOARD_URL, BEDSIDE_TOKEN, "bedside");
    if (!lastFetch || now - lastFetch >= REFRESH_MS) {
      lastFetch = now ? now : 1;
      fetchSnapshot();
    }
  } else if (now - lastFetch >= REFRESH_MS) {
    lastFetch = now ? now : 1;
    setStatus(I_WIFI " No Wi-Fi", C_RED);
    if (++failedLooks >= RESTART_AFTER) restartBecause("No Wi-Fi for 3 min");  // hasn't come back on its own
    else if (failedLooks % REJOIN_AFTER == 0) {
      // Join by name again: after moving to a stronger access point it's held to that one,
      // which may be gone (an extender restarting).
      WiFi.disconnect();
      WiFi.begin(WIFI_SSID, WIFI_PASSWORD);
    }
  }

  if (now - lastClock >= 1000) {
    lastClock = now;
    if (WiFi.status() == WL_CONNECTED) roamTick(now);
    updateClock();
    backlightTick();
    if (infoPanel) {
      if (now - lastTouch > INFO_IDLE_MS) closeInfo();  // left open: back to Home after 2 min
      else updateInfo();
    }
    if (restartArmedAt && now - restartArmedAt > 4000 && infoPanel) {
      restartArmedAt = 0;
      lv_label_set_text(restartLbl, I_POWER " Restart");
    }
  }
  delay(5);
}
