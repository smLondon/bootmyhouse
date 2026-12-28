// The kids' room display (two children): an "OK to wake" clock and their day.
// Guition ESP32-4848S040: ESP32-S3, 4" 480x480 IPS (ST7701S, RGB), GT911 touch.
//
// Home page: the day and whether it's a school day; a ring with the clock inside (big in the last
// minutes before wake-up), whose colour says what time it is for them (blue day, purple "bedtime soon", the moon at night, amber "nearly
// time" shrinking to wake-up, green with the sun when it's OK to get up); the weather with what to
// wear; and what's on for them today. Swipe left: countdowns ("12 sleeps") and what to get ready
// for tomorrow, and the next prayer.
//
// When Arsenal score, a "GOAL!" card covers the screen for GOAL_MS (by day only: not at night or
// in the quiet minutes before wake-up); a tap closes it.
//
// Everything comes from the dashboard Pi (GET /api/kidsroom, backend/core/kidsroom.py) every
// minute (every 15 s while Arsenal are playing); the clock and the ring run on their own between looks, so it keeps working if the Pi
// or the Wi-Fi is away.

#include <Arduino.h>
#include <Arduino_GFX_Library.h>
#include <ArduinoJson.h>
#include <ArduinoOTA.h>
#include <HTTPClient.h>
#include <WebServer.h>
#include <WiFi.h>
#include <Wire.h>
#include <lvgl.h>

#include "ble_listen.h"  // listening for the family's phones (devices/common)
#include <time.h>

#include "fonts.h"  // Montserrat + icons (font_22/30/44), icons_80, clock_76 (tools/make_fonts.py)

#if __has_include("secrets.h")
#include "secrets.h"
#else
#error "Copy include/secrets.example.h to include/secrets.h and fill it in"
#endif

// --- the board ------------------------------------------------------------------------------
#define GFX_BL 38
#define TOUCH_SDA 19
#define TOUCH_SCL 45
static const int16_t W = 480, H = 480;
// Mounted with the USB socket on the side: the picture is turned by LVGL (touch follows).
// 0, 90, 180 or 270 (clockwise); set in platformio.ini as -DROTATION=...
#ifndef ROTATION
#define ROTATION 0
#endif

Arduino_DataBus *bus = new Arduino_SWSPI(GFX_NOT_DEFINED /* DC */, 39 /* CS */, 48 /* SCK */, 47 /* MOSI */, GFX_NOT_DEFINED /* MISO */);
Arduino_ESP32RGBPanel *rgbpanel = new Arduino_ESP32RGBPanel(
    18 /* DE */, 17 /* VSYNC */, 16 /* HSYNC */, 21 /* PCLK */,
    11 /* R0 */, 12 /* R1 */, 13 /* R2 */, 14 /* R3 */, 0 /* R4 */,
    8 /* G0 */, 20 /* G1 */, 3 /* G2 */, 46 /* G3 */, 9 /* G4 */, 10 /* G5 */,
    4 /* B0 */, 5 /* B1 */, 6 /* B2 */, 7 /* B3 */, 15 /* B4 */,
    1 /* hsync_polarity */, 10 /* hsync_front_porch */, 8 /* hsync_pulse_width */, 50 /* hsync_back_porch */,
    1 /* vsync_polarity */, 10 /* vsync_front_porch */, 8 /* vsync_pulse_width */, 20 /* vsync_back_porch */);
Arduino_RGB_Display *gfx = new Arduino_RGB_Display(W, H, rgbpanel, 0 /* rotation */, true /* auto_flush */,
                                                   bus, GFX_NOT_DEFINED /* RST */, st7701_type9_init_operations,
                                                   sizeof(st7701_type9_init_operations));

// --- settings -------------------------------------------------------------------------------
static const uint32_t REFRESH_MS = 60000;      // a look at the Pi
static const uint32_t RETRY_MS = 10000;        // ...sooner while it isn't answering
static const uint32_t FAST_MS = 15000;         // ...and while Arsenal are playing (a goal shows sooner)
static const uint32_t GOAL_MS = 45000;         // the "GOAL!" card stays this long
static const uint32_t BACK_HOME_MS = 60000;    // the second page goes back to the first
static const uint32_t NIGHT_HINT_MS = 8000;    // a tap at night shows the time for this long
static const int REJOIN_AFTER = 3, RESTART_AFTER = 18;  // failed looks (~30 s, ~3 min at RETRY_MS)
// Backlight (0-255) by time of day.
static const uint8_t BL_DAY = 200, BL_MORNING = 255, BL_WIND_DOWN = 110, BL_QUIET = 40, BL_NIGHT = 6, BL_NIGHT_TAP = 25;

// Colours: bright and friendly by day, nothing bright at night.
static const lv_color_t C_BG = lv_color_hex(0x0d1220);
static const lv_color_t C_CARD = lv_color_hex(0x18203a);
static const lv_color_t C_TRACK = lv_color_hex(0x232c4a);
static const lv_color_t C_TEXT = lv_color_hex(0xf4f6fb);
static const lv_color_t C_MUTED = lv_color_hex(0x9aa6c4);
static const lv_color_t C_SKY = lv_color_hex(0x4dabf7);
static const lv_color_t C_GREEN = lv_color_hex(0x5ad17a);
static const lv_color_t C_AMBER = lv_color_hex(0xffb02e);
static const lv_color_t C_SUN = lv_color_hex(0xffd43b);
static const lv_color_t C_PURPLE = lv_color_hex(0x9d7bff);
static const lv_color_t C_RED = lv_color_hex(0xff6b6b);
static const lv_color_t C_NIGHT = lv_color_hex(0x8a96c0);       // the stars: faint at night brightness
static const lv_color_t C_NIGHT_MOON = lv_color_hex(0xd8c690);  // a pale gold moon, the brightest thing
static const lv_color_t C_NIGHT_TEXT = lv_color_hex(0x4a5378);
static const char *NAME_COLOURS[] = {"3fd0c9", "ff7eb6"};  // the first and second child (in names order)

// --- state ----------------------------------------------------------------------------------
JsonDocument snap;
bool haveSnap = false;
uint32_t lastFetch = 0, lastOkAt = 0, lastTouch = 0, nightHintUntil = 0;
int failedLooks = 0;
bool otaStarted = false;
char tzSet[48] = "";
WebServer web(80);

RTC_NOINIT_ATTR uint32_t restartMagic;
RTC_NOINIT_ATTR char restartNote[28];
static const uint32_t RESTART_MAGIC = 0x51D5;
String bootWhy = "?";
volatile uint32_t loopBeat = 0;

enum Phase { DAY, WIND_DOWN, NIGHT, QUIET, MORNING };
Phase phase = DAY;
float phaseLeft = 1;  // the share of the wind-down or quiet time still to go (the ring's length)
int minutesLeft = 0;

// --- widgets --------------------------------------------------------------------------------
lv_obj_t *tiles, *home, *page2;
lv_obj_t *lblDay, *badge, *lblBadge, *lblWarn;
lv_obj_t *ring, *lblPhaseIcon, *lblClock, *lblUnder;
lv_obj_t *lblWxIcon, *lblWxTemp, *lblWear[2];
static const int AGENDA_ROWS = 8;
lv_obj_t *agendaLine, *agIcon[AGENDA_ROWS], *agText[AGENDA_ROWS], *lblTodayMore;
bool bigRing = false;  // the last minutes before wake-up: the ring's the thing to see from bed
lv_obj_t *cdRow[3], *cdIcon[3], *cdTitle[3], *cdDots[3], *cdNum[3], *cdUnit[3];
lv_obj_t *lblTomorrowHead, *lblTomorrow[4], *lblPrayer;
lv_obj_t *night, *nightMoon, *nightClock, *nightHint;
lv_obj_t *goalBox, *goalTeam, *goalScore, *goalWho;
String goalSeen = "";      // the last goal's id: each shows once
uint32_t goalUntil = 0;    // millis() the card goes at (0: not showing)

// --- small helpers --------------------------------------------------------------------------
const char *glyph(const char *name) {
  if (!name) return I_STAR;
  for (auto &i : ICONS)
    if (!strcmp(i.name, name)) return i.glyph;
  return I_STAR;
}

int minutesOf(const char *hhmm, int fallback) {
  int h, m;
  return hhmm && sscanf(hhmm, "%d:%d", &h, &m) == 2 ? h * 60 + m : fallback;
}

// 12-hour, as they learn it at school: 7:05, 12:30.
String clock12(int minutes) {
  int h = (minutes / 60) % 12;
  char s[8];
  snprintf(s, sizeof s, "%d:%02d", h ? h : 12, minutes % 60);
  return s;
}

String hhmm12(const char *hhmm) {
  int m = minutesOf(hhmm, -1);
  return m < 0 ? String(hhmm ? hhmm : "") : clock12(m);
}

bool localNow(struct tm &t) {
  time_t now = time(nullptr);
  if (now < 1700000000) return false;  // not set yet
  localtime_r(&now, &t);
  return true;
}

// "#rrggbb Noor:# " for an item that's only one of theirs.
String whoTag(const char *who) {
  if (!who || !*who) return "";
  int i = 0;
  for (JsonVariant n : snap["names"].as<JsonArray>()) {
    if (n.as<String>() == who) break;
    i++;
  }
  return String("#") + NAME_COLOURS[i % 2] + " " + who + ":# ";
}

String noHash(const char *s) {
  String out = s ? s : "";
  out.replace("#", "");
  return out;
}

void setBacklight(uint8_t v) {
  static int last = -1;
  if (v == last) return;
  last = v;
  ledcWrite(0, v);
}

void restartBecause(const char *why) {
  strlcpy(restartNote, why, sizeof restartNote);
  restartMagic = RESTART_MAGIC;
  Serial.printf("restarting: %s\n", why);
  delay(100);
  ESP.restart();
}

void freezeWatch(void *) {
  for (;;) {
    vTaskDelay(pdMS_TO_TICKS(5000));
    if (millis() - loopBeat > 90000) restartBecause("Froze: restarted itself");
  }
}

String startReason() {
  esp_reset_reason_t r = esp_reset_reason();
  // A deliberate restart can come back as a watchdog reset on the S3 (seen after every Wi-Fi
  // update), so the note counts for either; a real freeze never leaves one.
  bool noted = (r == ESP_RST_SW || r == ESP_RST_WDT) && restartMagic == RESTART_MAGIC;
  restartMagic = 0;
  if (noted) {
    restartNote[sizeof restartNote - 1] = 0;
    return restartNote;
  }
  switch (r) {
    case ESP_RST_POWERON: return "Power on";
    case ESP_RST_SW: return "Restarted itself";
    case ESP_RST_PANIC: return "Crashed";
    case ESP_RST_INT_WDT:
    case ESP_RST_TASK_WDT:
    case ESP_RST_WDT: return "Froze (watchdog)";
    case ESP_RST_BROWNOUT: return "Power dipped";
    default: return "Unknown";
  }
}

// --- display and touch ----------------------------------------------------------------------
void flushDisplay(lv_disp_drv_t *disp, const lv_area_t *a, lv_color_t *colors) {
  gfx->draw16bitRGBBitmap(a->x1, a->y1, (uint16_t *)&colors->full, a->x2 - a->x1 + 1, a->y2 - a->y1 + 1);
  lv_disp_flush_ready(disp);
}

// The GT911, read directly: it sits at 0x5D (or 0x14), status at 0x814E, first point at 0x8150.
uint8_t gtAddr = 0x5D;
bool gtRead(uint16_t reg, uint8_t *buf, uint8_t n) {
  Wire.beginTransmission(gtAddr);
  Wire.write(reg >> 8);
  Wire.write(reg & 0xFF);
  if (Wire.endTransmission(false) != 0) return false;
  if (Wire.requestFrom(gtAddr, n) != n) return false;
  for (uint8_t i = 0; i < n; i++) buf[i] = Wire.read();
  return true;
}
void gtWrite(uint16_t reg, uint8_t v) {
  Wire.beginTransmission(gtAddr);
  Wire.write(reg >> 8);
  Wire.write(reg & 0xFF);
  Wire.write(v);
  Wire.endTransmission();
}

void readTouch(lv_indev_drv_t *, lv_indev_data_t *data) {
  static bool down = false;
  static int16_t x = 0, y = 0;
  uint8_t st;
  if (gtRead(0x814E, &st, 1) && (st & 0x80)) {
    uint8_t n = st & 0x0F;
    uint8_t p[4];
    if (n && gtRead(0x8150, p, 4)) {
      x = p[0] | (p[1] << 8);
      y = p[2] | (p[3] << 8);
      down = x < W && y < H;
    } else {
      down = false;
    }
    gtWrite(0x814E, 0);
  }
  if (down) lastTouch = millis();
  data->point.x = x;
  data->point.y = y;
  data->state = down ? LV_INDEV_STATE_PR : LV_INDEV_STATE_REL;
}

// --- building the screens -------------------------------------------------------------------
lv_obj_t *label(lv_obj_t *parent, const lv_font_t *font, lv_color_t colour, const char *text = "") {
  lv_obj_t *l = lv_label_create(parent);
  lv_obj_set_style_text_font(l, font, 0);
  lv_obj_set_style_text_color(l, colour, 0);
  lv_label_set_text(l, text);
  return l;
}

lv_obj_t *plainBox(lv_obj_t *parent) {
  lv_obj_t *o = lv_obj_create(parent);
  lv_obj_remove_style_all(o);
  lv_obj_clear_flag(o, LV_OBJ_FLAG_SCROLLABLE);
  return o;
}

// Small: the ring at the left, the weather beside it, and the agenda below (over half the screen's
// words). Big, for "stay in bed": the ring across the middle, with two lines of agenda.
void layoutHome(bool big) {
  bigRing = big;
  int size = big ? 262 : 168, width = big ? 20 : 14;
  lv_obj_set_size(ring, size, size);
  lv_obj_set_pos(ring, big ? (W - size) / 2 : 20, big ? 58 : 64);
  lv_obj_set_style_arc_width(ring, width, LV_PART_MAIN);
  lv_obj_set_style_arc_width(ring, width, LV_PART_INDICATOR);
  lv_obj_set_style_text_font(lblClock, big ? &clock_76 : &font_44, 0);
  lv_obj_set_style_text_font(lblPhaseIcon, big ? &font_44 : &font_30, 0);
  lv_obj_set_pos(lblWxIcon, big ? 22 : 214, big ? 334 : 66);
  lv_obj_set_pos(lblWxTemp, big ? 82 : 278, big ? 334 : 66);
  for (int i = 0; i < 2; i++) {
    lv_obj_set_size(lblWear[i], big ? 290 : W - 214 - 14, 28);
    lv_obj_set_pos(lblWear[i], big ? 172 : 214, (big ? 332 : 124) + i * (big ? 30 : 32));
  }
  lv_obj_set_pos(agendaLine, 20, big ? 398 : 246);
}

void placeClock() {
  lv_obj_align_to(lblClock, ring, LV_ALIGN_CENTER, 0, bigRing ? -6 : 12);
  lv_obj_align_to(lblPhaseIcon, ring, LV_ALIGN_CENTER, 0, bigRing ? -72 : -34);
  if (bigRing) lv_obj_align_to(lblUnder, ring, LV_ALIGN_CENTER, 0, 64);
  else lv_obj_set_pos(lblUnder, 214, 196);
}

void buildHome() {
  lblDay = label(home, &font_30, C_TEXT);
  lv_obj_set_pos(lblDay, 22, 16);

  badge = plainBox(home);
  lv_obj_set_style_radius(badge, LV_RADIUS_CIRCLE, 0);
  lv_obj_set_style_bg_opa(badge, LV_OPA_COVER, 0);
  lv_obj_set_style_pad_hor(badge, 14, 0);
  lv_obj_set_style_pad_ver(badge, 6, 0);
  lv_obj_set_size(badge, LV_SIZE_CONTENT, LV_SIZE_CONTENT);
  lv_obj_align(badge, LV_ALIGN_TOP_RIGHT, -18, 16);
  lblBadge = label(badge, &font_22, C_BG);
  lv_obj_add_flag(badge, LV_OBJ_FLAG_HIDDEN);

  lblWarn = label(home, &font_22, C_RED);  // Wi-Fi or the Pi away: a small sign, the clock carries on
  lv_obj_align(lblWarn, LV_ALIGN_TOP_RIGHT, -20, 60);

  ring = lv_arc_create(home);
  lv_arc_set_rotation(ring, 270);
  lv_arc_set_bg_angles(ring, 0, 360);
  lv_arc_set_range(ring, 0, 1000);
  lv_arc_set_value(ring, 1000);
  lv_obj_remove_style(ring, NULL, LV_PART_KNOB);
  lv_obj_clear_flag(ring, LV_OBJ_FLAG_CLICKABLE);
  lv_obj_set_style_arc_color(ring, C_TRACK, LV_PART_MAIN);
  lv_obj_set_style_arc_rounded(ring, true, LV_PART_INDICATOR);
  lblPhaseIcon = label(home, &font_30, C_SUN);
  lblClock = label(home, &font_44, C_TEXT);
  lblUnder = label(home, &font_22, C_MUTED);
  lv_obj_set_style_text_align(lblUnder, LV_TEXT_ALIGN_CENTER, 0);

  // The weather and what to wear.
  lblWxIcon = label(home, &font_44, C_SUN);
  lblWxTemp = label(home, &font_44, C_TEXT);
  for (int i = 0; i < 2; i++) {
    lblWear[i] = label(home, &font_22, C_TEXT);
    lv_label_set_long_mode(lblWear[i], LV_LABEL_LONG_DOT);
  }

  // The agenda: today's things, then tomorrow's if there's room.
  agendaLine = plainBox(home);
  lv_obj_set_size(agendaLine, W - 40, 2);
  lv_obj_set_style_bg_color(agendaLine, C_TRACK, 0);
  lv_obj_set_style_bg_opa(agendaLine, LV_OPA_COVER, 0);
  for (int i = 0; i < AGENDA_ROWS; i++) {
    agIcon[i] = label(home, &font_22, C_TEXT);
    agText[i] = label(home, &font_22, C_TEXT);
    lv_label_set_recolor(agText[i], true);
    lv_label_set_long_mode(agText[i], LV_LABEL_LONG_DOT);
  }
  lblTodayMore = label(home, &font_22, C_MUTED);
  layoutHome(false);
}

void buildPage2() {
  lv_obj_t *t = label(page2, &font_30, C_TEXT, I_STAR " Coming up");
  lv_obj_set_pos(t, 22, 14);
  for (int i = 0; i < 3; i++) {
    cdRow[i] = plainBox(page2);
    lv_obj_set_size(cdRow[i], W - 32, 72);
    lv_obj_set_pos(cdRow[i], 16, 58 + i * 80);
    lv_obj_set_style_bg_color(cdRow[i], C_CARD, 0);
    lv_obj_set_style_bg_opa(cdRow[i], LV_OPA_COVER, 0);
    lv_obj_set_style_radius(cdRow[i], 16, 0);
    cdIcon[i] = label(cdRow[i], &font_30, C_AMBER);
    lv_obj_align(cdIcon[i], LV_ALIGN_LEFT_MID, 14, 0);
    cdTitle[i] = label(cdRow[i], &font_22, C_TEXT);
    lv_obj_set_width(cdTitle[i], 270);
    lv_label_set_long_mode(cdTitle[i], LV_LABEL_LONG_DOT);
    lv_obj_set_pos(cdTitle[i], 62, 8);
    cdDots[i] = label(cdRow[i], &font_22, C_MUTED);  // a dot a sleep (up to 14), or the date
    lv_label_set_recolor(cdDots[i], true);
    lv_obj_set_width(cdDots[i], 280);
    lv_label_set_long_mode(cdDots[i], LV_LABEL_LONG_CLIP);
    lv_obj_set_pos(cdDots[i], 62, 38);
    cdNum[i] = label(cdRow[i], &font_44, C_TEXT);
    lv_obj_align(cdNum[i], LV_ALIGN_RIGHT_MID, -16, -8);
    cdUnit[i] = label(cdRow[i], &font_22, C_MUTED);
    lv_obj_align(cdUnit[i], LV_ALIGN_BOTTOM_RIGHT, -14, -2);
  }

  lblTomorrowHead = label(page2, &font_30, C_TEXT);
  lv_obj_set_pos(lblTomorrowHead, 22, 300);
  for (int i = 0; i < 4; i++) {
    lblTomorrow[i] = label(page2, &font_22, C_TEXT);
    lv_label_set_recolor(lblTomorrow[i], true);
    lv_obj_set_width(lblTomorrow[i], W - 44);
    lv_label_set_long_mode(lblTomorrow[i], LV_LABEL_LONG_DOT);
    lv_obj_set_pos(lblTomorrow[i], 22, 340 + i * 30);
  }
  lblPrayer = label(page2, &font_22, C_GREEN);
  lv_obj_align(lblPrayer, LV_ALIGN_BOTTOM_LEFT, 22, -8);
}

void nightTapped(lv_event_t *) {
  nightHintUntil = millis();
}

void buildNight() {
  night = plainBox(lv_layer_top());
  lv_obj_set_size(night, W, H);
  lv_obj_set_style_bg_color(night, lv_color_black(), 0);
  lv_obj_set_style_bg_opa(night, LV_OPA_COVER, 0);
  lv_obj_add_flag(night, LV_OBJ_FLAG_CLICKABLE);
  lv_obj_add_event_cb(night, nightTapped, LV_EVENT_CLICKED, NULL);
  static const lv_point_t STARS[] = {{70, 90}, {390, 70}, {120, 330}, {410, 300}, {250, 50}, {60, 420}, {430, 430}};
  for (auto &p : STARS) {
    lv_obj_t *s = label(night, &font_22, C_NIGHT, I_STAR);
    lv_obj_set_pos(s, p.x, p.y);
  }
  nightMoon = label(night, &icons_80, C_NIGHT_MOON, I_MOON);
  lv_obj_align(nightMoon, LV_ALIGN_CENTER, 0, -40);
  nightClock = label(night, &font_44, C_NIGHT_TEXT);
  lv_obj_align(nightClock, LV_ALIGN_CENTER, 0, 60);
  nightHint = label(night, &font_22, C_NIGHT_TEXT);
  lv_obj_set_style_text_align(nightHint, LV_TEXT_ALIGN_CENTER, 0);
  lv_obj_align(nightHint, LV_ALIGN_CENTER, 0, 120);
  lv_obj_add_flag(night, LV_OBJ_FLAG_HIDDEN);
}

void goalTapped(lv_event_t *) {
  goalUntil = 0;
  lv_obj_add_flag(goalBox, LV_OBJ_FLAG_HIDDEN);
}

void buildGoal() {
  goalBox = plainBox(lv_layer_top());
  lv_obj_set_size(goalBox, W, H);
  lv_obj_set_style_bg_color(goalBox, lv_color_hex(0xc8102e), 0);  // Arsenal red
  lv_obj_set_style_bg_opa(goalBox, LV_OPA_COVER, 0);
  lv_obj_add_flag(goalBox, LV_OBJ_FLAG_CLICKABLE);
  lv_obj_add_event_cb(goalBox, goalTapped, LV_EVENT_CLICKED, NULL);
  lv_obj_t *ball = label(goalBox, &icons_80, lv_color_white(), I_FOOTBALL);
  lv_obj_align(ball, LV_ALIGN_CENTER, 0, -135);
  lv_obj_t *title = label(goalBox, &font_44, lv_color_white(), "GOAL!");
  lv_obj_align(title, LV_ALIGN_CENTER, 0, -30);
  goalTeam = label(goalBox, &font_30, lv_color_white());
  lv_obj_align(goalTeam, LV_ALIGN_CENTER, 0, 40);
  goalScore = label(goalBox, &font_30, lv_color_white());
  lv_obj_set_width(goalScore, W - 40);
  lv_obj_set_style_text_align(goalScore, LV_TEXT_ALIGN_CENTER, 0);
  lv_label_set_long_mode(goalScore, LV_LABEL_LONG_DOT);
  lv_obj_align(goalScore, LV_ALIGN_CENTER, 0, 100);
  goalWho = label(goalBox, &font_22, lv_color_hex(0xffe0e0));
  lv_obj_set_width(goalWho, W - 40);
  lv_obj_set_style_text_align(goalWho, LV_TEXT_ALIGN_CENTER, 0);
  lv_obj_align(goalWho, LV_ALIGN_CENTER, 0, 150);
  lv_obj_add_flag(goalBox, LV_OBJ_FLAG_HIDDEN);
}

// A new goal in the latest look: the card, by day. One that comes at night is just noted.
void showGoal() {
  JsonVariant g = snap["goal"];
  const char *id = g["id"] | "";
  if (!*id || goalSeen == id) return;
  goalSeen = id;
  if (phase == NIGHT || phase == QUIET) return;
  lv_label_set_text(goalTeam, (String(g["team"] | "Arsenal") + " scored!").c_str());
  lv_label_set_text(goalScore, g["score"] | "");
  lv_label_set_text(goalWho, g["who"] | "");
  lv_obj_clear_flag(goalBox, LV_OBJ_FLAG_HIDDEN);
  lv_obj_move_foreground(goalBox);
  goalUntil = millis() + GOAL_MS;
  if (!goalUntil) goalUntil = 1;
}

void buildUi() {
  lv_obj_t *scr = lv_scr_act();
  lv_obj_set_style_bg_color(scr, C_BG, 0);
  lv_obj_set_style_bg_opa(scr, LV_OPA_COVER, 0);
  tiles = lv_tileview_create(scr);
  lv_obj_set_style_bg_opa(tiles, LV_OPA_TRANSP, 0);
  lv_obj_set_scrollbar_mode(tiles, LV_SCROLLBAR_MODE_OFF);
  home = lv_tileview_add_tile(tiles, 0, 0, LV_DIR_RIGHT);
  page2 = lv_tileview_add_tile(tiles, 1, 0, LV_DIR_LEFT);
  for (lv_obj_t *t : {home, page2}) lv_obj_clear_flag(t, LV_OBJ_FLAG_SCROLLABLE);
  buildHome();
  buildPage2();
  buildNight();
  buildGoal();
}

// --- the time of day ------------------------------------------------------------------------
void workOutPhase(const struct tm &t) {
  int now = t.tm_hour * 60 + t.tm_min;
  float nowF = now + t.tm_sec / 60.0f;
  int sleep = minutesOf(snap["sleep"] | "19:30", 19 * 60 + 30);
  int wake = minutesOf(snap["wake"] | "07:00", 7 * 60);
  int quiet = snap["quiet"] | 15, windDown = snap["wind_down"] | 30, morning = snap["morning"] | 60;
  phaseLeft = 1;
  if (now >= wake - quiet && now < wake) {
    phase = QUIET;
    phaseLeft = (wake - nowF) / quiet;
    minutesLeft = wake - now;
  } else if (now >= wake && now < wake + morning) {
    phase = MORNING;
  } else if (now >= sleep - windDown && now < sleep) {
    phase = WIND_DOWN;
    phaseLeft = (sleep - nowF) / windDown;
    minutesLeft = sleep - now;
  } else if (now >= sleep || now < wake - quiet) {
    phase = NIGHT;
  } else {
    phase = DAY;
  }
}

void showAgenda();

void showTime() {
  struct tm t;
  if (!localNow(t)) {
    lv_label_set_text(lblClock, "--:--");
    lv_label_set_text(lblUnder, "Setting the clock...");
    placeClock();
    return;
  }
  workOutPhase(t);
  String clock = clock12(t.tm_hour * 60 + t.tm_min);
  lv_label_set_text(lblClock, clock.c_str());
  if ((phase == QUIET) != bigRing) {
    layoutHome(phase == QUIET);
    if (haveSnap) showAgenda();
  }

  char name[12], month[6], day[40];  // not "%-d": the ESP32's strftime stops at it
  strftime(name, sizeof name, "%A", &t);
  strftime(month, sizeof month, "%b", &t);
  snprintf(day, sizeof day, "%s %d %s", name, t.tm_mday, month);
  lv_label_set_text(lblDay, day);

  lv_color_t colour = C_SKY, iconColour = C_SUN;
  const char *icon = I_SUN;
  String under;
  switch (phase) {
    case MORNING:
      colour = C_GREEN;
      under = "Good morning!";
      break;
    case QUIET:
      colour = C_AMBER;
      iconColour = C_AMBER;
      icon = I_BED;
      under = minutesLeft <= 1 ? "Nearly time!" : String("Stay in bed\n") + minutesLeft + " min";
      break;
    case WIND_DOWN:
      colour = C_PURPLE;
      iconColour = C_PURPLE;
      icon = I_MOON;
      under = String("Bedtime at ") + hhmm12(snap["sleep"] | "19:30");
      break;
    default:
      under = String("Bedtime ") + hhmm12(snap["sleep"] | "19:30");
      break;
  }
  lv_obj_set_style_arc_color(ring, colour, LV_PART_INDICATOR);
  lv_arc_set_value(ring, (int)(constrain(phaseLeft, 0.0f, 1.0f) * 1000));
  lv_label_set_text(lblPhaseIcon, icon);
  lv_obj_set_style_text_color(lblPhaseIcon, iconColour, 0);
  lv_label_set_text(lblUnder, under.c_str());
  placeClock();

  // Night: the moon, nearly dark. A tap shows the time and when it's OK to get up.
  bool isNight = phase == NIGHT;
  bool hint = isNight && nightHintUntil && millis() - nightHintUntil < NIGHT_HINT_MS;
  if (isNight) {
    lv_obj_clear_flag(night, LV_OBJ_FLAG_HIDDEN);
    lv_label_set_text(nightClock, hint ? clock.c_str() : "");
    String wake = String("Sleep time.\nOK to get up at ") + hhmm12(snap["wake"] | "07:00");
    lv_label_set_text(nightHint, hint ? wake.c_str() : "");
    lv_obj_align(nightHint, LV_ALIGN_CENTER, 0, 130);
    if (lv_tileview_get_tile_act(tiles) != home) lv_obj_set_tile(tiles, home, LV_ANIM_OFF);
  } else {
    lv_obj_add_flag(night, LV_OBJ_FLAG_HIDDEN);
    nightHintUntil = 0;
  }
  setBacklight(isNight ? (hint ? BL_NIGHT_TAP : BL_NIGHT)
               : phase == QUIET ? BL_QUIET
               : phase == WIND_DOWN ? BL_WIND_DOWN
               : phase == MORNING ? BL_MORNING
                                  : BL_DAY);
}

// --- what the Pi sends ----------------------------------------------------------------------
String itemText(JsonVariant it) {
  return String(glyph(it["icon"])) + "  " + whoTag(it["who"]) + noHash(it["text"]);
}

// One agenda line (up to `lines` lines tall) at y; how far down it goes, or 0 if it won't fit.
int agendaRow(int row, int y, int bottom, const char *icon, const String &text, int lines, lv_color_t colour) {
  if (row >= AGENDA_ROWS) return 0;
  const int x = *icon ? 60 : 22, w = W - x - 18, one = lv_font_get_line_height(&font_22);
  lv_point_t size;
  lv_txt_get_size(&size, text.c_str(), &font_22, 0, 0, w, LV_TEXT_FLAG_RECOLOR);
  int h = lines > 1 && size.y > one ? 2 * one : one;
  if (y + h > bottom) return 0;
  lv_label_set_text(agIcon[row], icon);
  lv_obj_set_pos(agIcon[row], 22, y);
  lv_obj_set_style_text_line_space(agText[row], 0, 0);
  lv_obj_set_size(agText[row], w, h);
  lv_obj_set_style_text_color(agText[row], colour, 0);
  lv_obj_set_pos(agText[row], x, y);
  lv_label_set_text(agText[row], text.c_str());
  return y + h;
}

void showAgenda() {
  const int one = lv_font_get_line_height(&font_22), bottom = H - 6;
  int y = bigRing ? 408 : 258, row = 0, gap = bigRing ? 8 : 10;
  for (int i = 0; i < AGENDA_ROWS; i++) {
    lv_label_set_text(agIcon[i], "");
    lv_label_set_text(agText[i], "");
  }
  lv_label_set_text(lblTodayMore, "");
  auto textOf = [](JsonVariant it) { return whoTag(it["who"]) + noHash(it["text"]); };

  JsonArray items = snap["today"]["items"].as<JsonArray>();
  int n = items.size(), shown = 0;
  // Long ones take two lines. A busy day: closer together, and second lines only while there's
  // room for every item, so that all of them show.
  int longOnes = 0;
  for (JsonVariant it : items) {
    lv_point_t size;
    lv_txt_get_size(&size, textOf(it).c_str(), &font_22, 0, 0, W - 78, LV_TEXT_FLAG_RECOLOR);
    if (size.y > one) longOnes++;
  }
  int spare = bottom - y - n * (one + gap) + gap;  // after a line each
  if (!bigRing && spare < longOnes * one) {
    gap = 5;
    spare = bottom - y - n * (one + gap) + gap;
  }
  int seconds = bigRing ? 0 : max(0, spare / one);
  bool over = spare < 0 || n > AGENDA_ROWS;  // even so: "+2 more" on a line of its own
  for (JsonVariant it : items) {
    int to = agendaRow(row, y, over && !bigRing ? bottom - one - 4 : bottom, glyph(it["icon"]), textOf(it), seconds > 0 ? 2 : 1, C_TEXT);
    if (!to) break;
    if (to - y > one) seconds--;
    y = to + gap;
    row++;
    shown++;
  }
  if (n == 0) {
    bool school = snap["today"]["school"] | false;
    y = agendaRow(row++, y, bottom, school ? I_CHECK : I_SMILE, school ? "Nothing extra today" : "Enjoy your day!", 1, C_TEXT) + gap;
  }
  if (shown < n) {
    lv_label_set_text(lblTodayMore, (String("+") + (n - shown) + " more").c_str());
    if (bigRing) lv_obj_set_width(agText[1], W - 78 - 90);
    lv_obj_align(lblTodayMore, LV_ALIGN_BOTTOM_RIGHT, -20, bigRing ? -10 : -4);
    return;
  }
  // Tomorrow's, in the room that's left, if at least one fits under its heading.
  JsonArray next = snap["tomorrow"]["items"].as<JsonArray>();
  if (bigRing || next.size() == 0 || row + 2 > AGENDA_ROWS || y + 6 + one + 8 + one > bottom) return;
  y = agendaRow(row++, y + 6, bottom, "", "Tomorrow", 1, C_MUTED) + 8;
  for (JsonVariant it : next) {
    int to = agendaRow(row, y, bottom, glyph(it["icon"]), textOf(it), y + 2 * one <= bottom ? 2 : 1, C_TEXT);
    if (!to) break;
    y = to + gap;
    row++;
  }
}

void updateUi() {
  // The day: school day, weekend, half term...
  const char *lbl = snap["today"]["label"] | "";
  if (*lbl) {
    bool school = snap["today"]["school"] | false;
    lv_label_set_text(lblBadge, (String(school ? I_SCHOOL "  " : I_SMILE "  ") + lbl).c_str());
    lv_obj_set_style_bg_color(badge, school ? C_SKY : C_GREEN, 0);
    lv_obj_clear_flag(badge, LV_OBJ_FLAG_HIDDEN);
  }

  JsonVariant wx = snap["weather"];
  if (wx.isNull()) {
    lv_label_set_text(lblWxIcon, "");
    lv_label_set_text(lblWxTemp, "");
  } else {
    const char *icon = wx["icon"] | "cloud";
    lv_label_set_text(lblWxIcon, glyph(icon));
    bool sunny = !strcmp(icon, "sun") || !strcmp(icon, "cloud_sun");
    lv_obj_set_style_text_color(lblWxIcon, sunny ? C_SUN : !strcmp(icon, "rain") || !strcmp(icon, "storm") ? C_SKY : C_MUTED, 0);
    char temp[16];
    JsonVariant now = wx["now"];
    snprintf(temp, sizeof temp, "%d\xC2\xB0", now.isNull() ? (int)(wx["high"] | 0) : now.as<int>());
    lv_label_set_text(lblWxTemp, temp);
  }
  JsonArray wear = wx["wear"].as<JsonArray>();
  for (int i = 0; i < 2; i++) {
    if (i < (int)wear.size()) {
      String s = String(glyph(wear[i]["icon"])) + "  " + noHash(wear[i]["text"]);
      if (i == 0 && strcmp(wx["when"] | "Today", "Today")) s = String("Tomorrow: ") + noHash(wear[i]["text"]);
      lv_label_set_text(lblWear[i], s.c_str());
    } else {
      lv_label_set_text(lblWear[i], "");
    }
  }

  showAgenda();

  // Countdowns.
  JsonArray cds = snap["countdowns"].as<JsonArray>();
  for (int i = 0; i < 3; i++) {
    if (i >= (int)cds.size()) {
      lv_obj_add_flag(cdRow[i], LV_OBJ_FLAG_HIDDEN);
      continue;
    }
    JsonVariant c = cds[i];
    int sleeps = c["sleeps"] | 0;
    lv_obj_clear_flag(cdRow[i], LV_OBJ_FLAG_HIDDEN);
    lv_label_set_text(cdIcon[i], glyph(c["icon"]));
    lv_label_set_text(cdTitle[i], noHash(c["title"]).c_str());
    if (sleeps > 0 && sleeps <= 14) {  // a dot a sleep: easy to count
      String dots = "#ffb02e ";
      for (int d = 0; d < sleeps; d++) dots += I_DOT " ";
      lv_label_set_text(cdDots[i], (dots + "#").c_str());
    } else {
      lv_label_set_text(cdDots[i], noHash(c["date"]).c_str());
    }
    lv_label_set_text(cdNum[i], sleeps == 0 ? I_STAR : String(sleeps).c_str());
    lv_label_set_text(cdUnit[i], sleeps == 0 ? "today!" : sleeps == 1 ? "sleep" : "sleeps");
    lv_obj_align(cdNum[i], LV_ALIGN_RIGHT_MID, -16, -10);
    lv_obj_align(cdUnit[i], LV_ALIGN_BOTTOM_RIGHT, -14, -2);
  }

  // Tomorrow.
  bool school = snap["tomorrow"]["school"] | false;
  String head = school ? String(I_BAG "  Ready for ") + (snap["tomorrow"]["day"] | "tomorrow")
                       : String(I_SMILE "  Tomorrow: ") + (snap["tomorrow"]["label"] | "no school");
  lv_label_set_text(lblTomorrowHead, head.c_str());
  JsonArray prep = snap["tomorrow"]["items"].as<JsonArray>();
  for (int i = 0; i < 4; i++) lv_label_set_text(lblTomorrow[i], i < (int)prep.size() ? itemText(prep[i]).c_str() : "");
  if (prep.size() == 0) lv_label_set_text(lblTomorrow[0], school ? "Nothing extra to pack" : "No school bag needed");

  JsonVariant p = snap["prayer"];
  if (p.isNull()) {
    lv_label_set_text(lblPrayer, "");
  } else {
    String s = String(I_MOSQUE "  ") + noHash(p["name"]) + " at " + hhmm12(p["start"]);
    if (strcmp(p["day"] | "today", "today")) s += " tomorrow";
    lv_label_set_text(lblPrayer, s.c_str());
  }
}

// --- the Pi ---------------------------------------------------------------------------------
void setWarn(const char *text) { lv_label_set_text(lblWarn, text); }

bool fetchSnapshot() {
  if (WiFi.status() != WL_CONNECTED) return false;
  HTTPClient http;
  http.setTimeout(8000);
  // The signal and which access point, so the Pi's log shows how the Wi-Fi was doing.
  http.begin(String(DASHBOARD_URL) + "/api/kidsroom?rssi=" + WiFi.RSSI() + "&ap=" + WiFi.BSSIDstr());
  http.addHeader("Authorization", String("Bearer ") + KIDSROOM_TOKEN);
  int code = http.GET();
  bool ok = false;
  if (code == 200) {
    ok = !deserializeJson(snap, http.getString());
  } else {
    Serial.printf("dashboard said %d\n", code);
  }
  http.end();
  if (ok) {
    haveSnap = true;
    lastOkAt = millis();
    failedLooks = 0;
    setWarn("");
    const char *tz = snap["tz"] | "";
    if (*tz && strcmp(tz, tzSet)) {
      strlcpy(tzSet, tz, sizeof tzSet);
      setenv("TZ", tzSet, 1);
      tzset();
    }
    updateUi();
    showGoal();
  } else {
    setWarn(code == 401 ? I_WARN " key" : I_WARN);
    if (++failedLooks >= RESTART_AFTER) restartBecause("Couldn't reach the Pi");
    else if (failedLooks % REJOIN_AFTER == 0) {
      WiFi.disconnect();
      WiFi.begin(WIFI_SSID, WIFI_PASSWORD);
    }
  }
  return ok;
}

// --- a look at the screen from a browser: http://kidsroom.local/screen.bmp?key=<OTA_PASSWORD>
bool keyOk() {
  if (web.arg("key") == OTA_PASSWORD) return true;
  web.send(403, "text/plain", "?key= (OTA_PASSWORD)");
  return false;
}

void sendScreenshot() {
  if (!keyOk()) return;
  uint16_t *fb = gfx->getFramebuffer();
  if (!fb) {
    web.send(500, "text/plain", "no framebuffer");
    return;
  }
  const uint32_t rowBytes = W * 3, size = 54 + rowBytes * H;
  uint8_t head[54] = {'B', 'M'};
  auto put32 = [&](int at, uint32_t v) { for (int i = 0; i < 4; i++) head[at + i] = v >> (8 * i); };
  put32(2, size);
  put32(10, 54);
  put32(14, 40);
  put32(18, W);
  put32(22, (uint32_t)(-H));  // top-down
  head[26] = 1;
  head[28] = 24;
  put32(34, rowBytes * H);
  WiFiClient client = web.client();
  web.setContentLength(size);
  web.send(200, "image/bmp", "");
  client.write(head, sizeof head);
  static uint8_t row[W * 3];
  for (int y = 0; y < H; y++) {
    for (int x = 0; x < W; x++) {
      uint16_t c = fb[y * W + x];
      row[x * 3] = (c & 0x1F) << 3;
      row[x * 3 + 1] = ((c >> 5) & 0x3F) << 2;
      row[x * 3 + 2] = (c >> 11) << 3;
    }
    client.write(row, sizeof row);
    loopBeat = millis();
  }
}

// /page?n=1&key=... shows the second page (for checking it from a browser).
void showPage() {
  if (!keyOk()) return;
  int n = web.arg("n").toInt();
  lv_obj_set_tile_id(tiles, n ? 1 : 0, 0, LV_ANIM_OFF);
  lastTouch = millis();
  web.send(200, "text/plain", "ok");
}

void showInfo() {
  if (!keyOk()) return;
  char s[256];
  snprintf(s, sizeof s, "started: %s\nup: %lu min\nwifi: %d dBm %s\nlast look ok: %lus ago\nfree heap: %u, psram: %u\n",
           bootWhy.c_str(), millis() / 60000, WiFi.RSSI(), WiFi.BSSIDstr().c_str(),
           haveSnap ? (millis() - lastOkAt) / 1000 : 0, ESP.getFreeHeap(), ESP.getFreePsram());
  web.send(200, "text/plain", s);
}

// --- setup and loop -------------------------------------------------------------------------
void setup() {
  loopBeat = millis();
  Serial.begin(115200);
  bootWhy = startReason();
  Serial.printf("started: %s\n", bootWhy.c_str());

  gfx->begin();
  gfx->fillScreen(BLACK);
  ledcSetup(0, 5000, 8);
  ledcAttachPin(GFX_BL, 0);
  setBacklight(BL_DAY);

  Wire.begin(TOUCH_SDA, TOUCH_SCL, 400000);
  Wire.beginTransmission(0x5D);
  if (Wire.endTransmission() != 0) gtAddr = 0x14;

  lv_init();
  static const uint32_t BUF_PX = W * 48;
  lv_color_t *b1 = (lv_color_t *)heap_caps_malloc(BUF_PX * sizeof(lv_color_t), MALLOC_CAP_INTERNAL | MALLOC_CAP_8BIT);
  lv_color_t *b2 = (lv_color_t *)heap_caps_malloc(BUF_PX * sizeof(lv_color_t), MALLOC_CAP_INTERNAL | MALLOC_CAP_8BIT);
  static lv_disp_draw_buf_t drawBuf;
  lv_disp_draw_buf_init(&drawBuf, b1, b2, BUF_PX);
  static lv_disp_drv_t dispDrv;
  lv_disp_drv_init(&dispDrv);
  dispDrv.hor_res = W;
  dispDrv.ver_res = H;
  dispDrv.flush_cb = flushDisplay;
  dispDrv.draw_buf = &drawBuf;
  dispDrv.sw_rotate = ROTATION != 0;
  dispDrv.rotated = ROTATION == 90 ? LV_DISP_ROT_90 : ROTATION == 180 ? LV_DISP_ROT_180 : ROTATION == 270 ? LV_DISP_ROT_270 : LV_DISP_ROT_NONE;
  lv_disp_t *disp = lv_disp_drv_register(&dispDrv);
  lv_theme_default_init(disp, lv_palette_main(LV_PALETTE_BLUE), lv_palette_main(LV_PALETTE_PINK), true, &font_22);
  static lv_indev_drv_t indevDrv;
  lv_indev_drv_init(&indevDrv);
  indevDrv.type = LV_INDEV_TYPE_POINTER;
  indevDrv.read_cb = readTouch;
  lv_indev_drv_register(&indevDrv);

  buildUi();
  showTime();

  WiFi.mode(WIFI_STA);
  WiFi.setHostname("kidsroom");
  WiFi.setAutoReconnect(true);
  WiFi.setSleep(true);  // Bluetooth shares the radio, which needs the Wi-Fi's power saving on
  WiFi.setScanMethod(WIFI_ALL_CHANNEL_SCAN);  // the Decos share one name: join the strongest
  WiFi.setSortMethod(WIFI_CONNECT_AP_BY_SIGNAL);
  WiFi.begin(WIFI_SSID, WIFI_PASSWORD);
  configTzTime("GMT0BST,M3.5.0/1,M10.5.0", "pool.ntp.org", "time.google.com");
  bleListen::begin();
  xTaskCreatePinnedToCore(freezeWatch, "freezeWatch", 2048, nullptr, 1, nullptr, 0);
}

void loop() {
  loopBeat = millis();
  lv_timer_handler();
  uint32_t now = millis();

  static uint32_t lastTick = 0;
  if (now - lastTick >= 1000) {
    lastTick = now;
    showTime();
    if (lv_tileview_get_tile_act(tiles) != home && now - lastTouch > BACK_HOME_MS) lv_obj_set_tile(tiles, home, LV_ANIM_ON);
    if (goalUntil && (int32_t)(now - goalUntil) >= 0) goalTapped(nullptr);
  }

  if (WiFi.status() == WL_CONNECTED) {
    if (!otaStarted) {
      ArduinoOTA.setHostname("kidsroom");
      ArduinoOTA.setPassword(OTA_PASSWORD);
      ArduinoOTA.onProgress([](unsigned int, unsigned int) { loopBeat = millis(); });
      ArduinoOTA.onEnd([]() {
        strlcpy(restartNote, "Update installed", sizeof restartNote);
        restartMagic = RESTART_MAGIC;
      });
      ArduinoOTA.begin();
      web.on("/screen.bmp", sendScreenshot);
      web.on("/page", showPage);
      web.on("/info", showInfo);
      web.on("/ble", []() {
        if (keyOk()) web.send(200, "text/plain", bleListen::info());
      });
      web.begin();
      otaStarted = true;
      Serial.printf("Wi-Fi: %s\n", WiFi.localIP().toString().c_str());
      lastFetch = 0;
    }
    ArduinoOTA.handle();
    web.handleClient();
    bleListen::tick(DASHBOARD_URL, KIDSROOM_TOKEN, "kidsroom");
    uint32_t every = failedLooks ? RETRY_MS : (snap["fast"] | false) ? FAST_MS : REFRESH_MS;
    if (!lastFetch || now - lastFetch >= every) {
      lastFetch = now ? now : 1;
      fetchSnapshot();
      showTime();
    }
  } else if (now - lastFetch >= RETRY_MS) {
    lastFetch = now ? now : 1;
    setWarn(I_WIFI);
    if (++failedLooks >= RESTART_AFTER) restartBecause("No Wi-Fi for 3 min");
    else if (failedLooks % REJOIN_AFTER == 0) {
      WiFi.disconnect();
      WiFi.begin(WIFI_SSID, WIFI_PASSWORD);
    }
  }
  delay(5);
}
