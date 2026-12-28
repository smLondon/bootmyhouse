// The office desk panel: Guition JC3248W535 (ESP32-S3, 3.5" 320x480 IPS, AXS15231B over QSPI,
// its touch on I2C at 0x3B), standing upright on the desk.
//
// Five tabs along the bottom:
// - Home: the clock, the office's and outside's temperatures (top right), the date, the next
//   prayer and rain coming; what's next on the calendar; four big buttons (the office's two
//   lamps, the TV with the dashboard, All off); and a line for an alert, what's playing or who's home.
// - Day: the weather hour by hour, today's prayer times, today's and tomorrow's calendar.
// - House: the heating (set to, - and +, boost), every room's lamps, who's home, the appliances.
// - Door: the doorbell's latest picture, its last rings and motion, the car on the drive.
// - Focus: a work timer, kept by the panel; at the end the screen says so and the light strip flashes.
// A doorbell press fills the screen with the doorbell's picture, from any tab; the dashboard's
// critical alerts take it over too. Tap to close. Left alone, it goes back to Home.
//
// It's bright while someone's at the desk (the desk's presence sensor, from the Pi) or for two
// minutes after a touch, dim when the room's empty, and dark at night. A tap on a dim screen
// only wakes it.
//
// Everything comes from the dashboard Pi (GET /api/office, backend/core/office.py) every few
// seconds; buttons go to POST /api/office/action. The clock and the timer run on their own.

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

#include "fonts.h"  // Montserrat + icons (font_16/20/28), icons_40, clock_84, big_44 (tools/make_fonts.py)

#if __has_include("secrets.h")
#include "secrets.h"
#else
#error "Copy include/secrets.example.h to include/secrets.h and fill it in"
#endif

// --- the board ------------------------------------------------------------------------------
#define GFX_BL 1
#define TOUCH_SDA 4
#define TOUCH_SCL 8
#define TOUCH_ADDR 0x3B
static const int16_t W = 320, H = 480;
// If a tap lands in the wrong place, these turn the touch to match the picture (platformio.ini).
#ifndef TOUCH_SWAP_XY
#define TOUCH_SWAP_XY 0
#endif
#ifndef TOUCH_FLIP_X
#define TOUCH_FLIP_X 0
#endif
#ifndef TOUCH_FLIP_Y
#define TOUCH_FLIP_Y 0
#endif

// The panel only takes whole frames well, so LVGL draws into a canvas (in PSRAM) that's sent whole.
Arduino_DataBus *bus = new Arduino_ESP32QSPI(45 /* CS */, 47 /* SCK */, 21 /* D0 */, 48 /* D1 */, 40 /* D2 */, 39 /* D3 */);
Arduino_GFX *panel = new Arduino_AXS15231B(bus, GFX_NOT_DEFINED /* RST */, 0 /* rotation */, false /* IPS */, W, H);
Arduino_Canvas *gfx = new Arduino_Canvas(W, H, panel, 0, 0, 0);

// --- settings -------------------------------------------------------------------------------
static const uint32_t LOOK_AWAKE_MS = 5000;   // a look at the Pi while it's lit
static const uint32_t LOOK_IDLE_MS = 8000;    // ...and while it's dim (a doorbell press shows within this)
static const uint32_t RETRY_MS = 10000;
static const uint32_t TOUCH_AWAKE_MS = 120000;  // lit this long after a touch
static const uint32_t BACK_HOME_MS = 90000;     // another tab goes back to Home when left alone
static const uint32_t TV_PENDING_MS = 75000;    // "Starting..." until the TV says it's on
static const uint32_t HEAT_PENDING_MS = 20000;  // the target just set, until the thermostat says so
static const int REJOIN_AFTER = 3, RESTART_AFTER = 18;
static const int NIGHT_FROM = 23 * 60, NIGHT_UNTIL = 7 * 60;
static const uint8_t BL_AWAKE = 255, BL_IDLE = 14, BL_NIGHT = 0;
static const int PIC_W = 320, PIC_H = 240;
static const int TAB_BAR = 56, PAGE_H = H - TAB_BAR;
static const int FOCUS_MINUTES[] = {15, 25, 50};

static const lv_color_t C_BG = lv_color_hex(0x0e0a08);
static const lv_color_t C_CARD = lv_color_hex(0x221a15);
static const lv_color_t C_LINE = lv_color_hex(0x3a2e26);
static const lv_color_t C_TEXT = lv_color_hex(0xf4eee9);
static const lv_color_t C_SUB = lv_color_hex(0xb3a49a);
static const lv_color_t C_MUTED = lv_color_hex(0x7d6f66);
static const lv_color_t C_MINT = lv_color_hex(0x4fe3c1);
static const lv_color_t C_MINT_INK = lv_color_hex(0x0b2a23);
static const lv_color_t C_AMBER = lv_color_hex(0xf5a742);
static const lv_color_t C_RED = lv_color_hex(0xff6b5e);
static const lv_color_t C_SKY = lv_color_hex(0x5cc8ff);

// --- state ----------------------------------------------------------------------------------
JsonDocument snap;
bool haveSnap = false;
uint32_t lastFetch = 0, lastOkAt = 0, lastTouch = 0, tvPendingAt = 0, heatPendingAt = 0;
bool tvPendingOn = false;
float heatPending = 0;
int failedLooks = 0;
bool otaStarted = false;
char tzSet[48] = "";
WebServer web(80);
uint8_t backlight = BL_AWAKE;
String shownAlert = "", dismissedAlert = "";
uint32_t picAt = 0;  // the doorbell picture we have (its time)
uint16_t *pic = nullptr;
lv_img_dsc_t picDsc;

// The Focus timer.
int focusMinutes = 25;
bool focusRunning = false;
uint32_t focusEndsAt = 0, focusLeftMs = 25 * 60000UL;
int focusDone = 0, focusDay = -1;

RTC_NOINIT_ATTR uint32_t restartMagic;
RTC_NOINIT_ATTR char restartNote[28];
static const uint32_t RESTART_MAGIC = 0x0FF1;
String bootWhy = "?";
volatile uint32_t loopBeat = 0;

// --- widgets --------------------------------------------------------------------------------
lv_obj_t *tabs, *tHome, *tDay, *tHouse, *tDoor, *tFocus;
lv_obj_t *lblClock, *lblInTemp, *lblOutTemp, *lblDate, *lblPrayer, *lblRain, *lblWarn;
lv_obj_t *lblEvents[4];
lv_obj_t *btn[4], *btnIcon[4], *btnText[4];
lv_obj_t *lblFoot;
// Day
lv_obj_t *hrH[8], *hrIcon[8], *hrTemp[8], *hrPop[8];
lv_obj_t *prName[5], *prTime[5];
lv_obj_t *lblAgenda;
// House
lv_obj_t *lblHeatTitle, *lblHeatNow, *lblHeatSet, *btnMinus, *btnPlus, *btnBoost, *lblBoost;
lv_obj_t *roomBtn[6], *roomText[6];
lv_obj_t *lblPeople, *lblApps[3];
// Door
lv_obj_t *doorPic, *lblDoorHead, *lblDoorBattery, *lblDoorEv[6], *lblCar;
// Focus
lv_obj_t *focusArc, *lblFocusTime, *lblFocusUnder, *chip[3], *chipText[3], *btnGo, *lblGo, *btnReset, *lblFocusDone;
// Over everything
lv_obj_t *cover, *coverTitle, *coverDetail, *coverIcon, *coverPic, *coverHint;

// --- small helpers --------------------------------------------------------------------------
const char *glyph(const char *name) {
  if (!name) return I_INFO;
  for (auto &i : ICONS)
    if (!strcmp(i.name, name)) return i.glyph;
  return I_INFO;
}

int minutesOf(const char *hhmm, int fallback) {
  int h, m;
  return hhmm && sscanf(hhmm, "%d:%d", &h, &m) == 2 ? h * 60 + m : fallback;
}

bool localNow(struct tm &t) {
  time_t now = time(nullptr);
  if (now < 1700000000) return false;
  localtime_r(&now, &t);
  return true;
}

String noHash(const char *s) {
  String out = s ? s : "";
  out.replace("#", "");
  return out;
}

String temperature(float v, bool tenths) {
  char s[16];
  if (tenths) snprintf(s, sizeof s, "%.1f\xC2\xB0", v);
  else snprintf(s, sizeof s, "%d\xC2\xB0", (int)lroundf(v));
  return s;
}

void setBacklight(uint8_t v) {
  if (v == backlight) return;
  backlight = v;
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
  if (lv_disp_flush_is_last(disp)) gfx->flush();  // the whole frame to the panel
  lv_disp_flush_ready(disp);
}

// The AXS15231B's touch: a fixed 11-byte request, then 8 bytes back (points, then x and y).
bool readPoint(int16_t &x, int16_t &y) {
  static const uint8_t ask[11] = {0xB5, 0xAB, 0xA5, 0x5A, 0x00, 0x00, 0x00, 0x08, 0x00, 0x00, 0x00};
  uint8_t b[8] = {0};
  Wire.beginTransmission(TOUCH_ADDR);
  Wire.write(ask, sizeof ask);
  if (Wire.endTransmission() != 0) return false;
  if (Wire.requestFrom(TOUCH_ADDR, (uint8_t)8) != 8) return false;
  for (int i = 0; i < 8; i++) b[i] = Wire.read();
  if (b[1] == 0 || b[1] > 4) return false;
  int16_t rx = ((b[2] & 0x0F) << 8) | b[3], ry = ((b[4] & 0x0F) << 8) | b[5];
  if (TOUCH_SWAP_XY) {
    int16_t t = rx;
    rx = ry;
    ry = t;
  }
  if (TOUCH_FLIP_X) rx = W - 1 - rx;
  if (TOUCH_FLIP_Y) ry = H - 1 - ry;
  if (rx < 0 || rx >= W || ry < 0 || ry >= H) return false;
  x = rx;
  y = ry;
  return true;
}

void readTouch(lv_indev_drv_t *, lv_indev_data_t *data) {
  static int16_t x = 0, y = 0;
  static bool swallow = false;  // a touch that woke the screen does nothing else
  int16_t nx, ny;
  bool down = readPoint(nx, ny);
  if (down) {
    if (!swallow && backlight < BL_AWAKE && millis() - lastTouch > 1000) swallow = true;
    lastTouch = millis();
    x = nx;
    y = ny;
  } else {
    swallow = false;
  }
  data->point.x = x;
  data->point.y = y;
  data->state = down && !swallow ? LV_INDEV_STATE_PR : LV_INDEV_STATE_REL;
}

// --- building blocks ------------------------------------------------------------------------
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

lv_obj_t *card(lv_obj_t *parent, int x, int y, int w, int h, int radius = 18) {
  lv_obj_t *c = plainBox(parent);
  lv_obj_set_pos(c, x, y);
  lv_obj_set_size(c, w, h);
  lv_obj_set_style_bg_color(c, C_CARD, 0);
  lv_obj_set_style_bg_opa(c, LV_OPA_COVER, 0);
  lv_obj_set_style_radius(c, radius, 0);
  lv_obj_set_style_border_color(c, C_LINE, 0);
  lv_obj_set_style_border_width(c, 1, 0);
  return c;
}

lv_obj_t *button(lv_obj_t *parent, int x, int y, int w, int h, lv_event_cb_t cb, intptr_t id, int radius = 18) {
  lv_obj_t *b = card(parent, x, y, w, h, radius);
  lv_obj_add_flag(b, LV_OBJ_FLAG_CLICKABLE);
  lv_obj_clear_flag(b, LV_OBJ_FLAG_SCROLL_ON_FOCUS);
  lv_obj_set_style_bg_color(b, C_LINE, LV_STATE_PRESSED);
  lv_obj_add_event_cb(b, cb, LV_EVENT_CLICKED, (void *)id);
  return b;
}

void paint(lv_obj_t *b, lv_obj_t *text, bool on, bool busy = false) {
  lv_obj_set_style_bg_color(b, on ? C_MINT : C_CARD, 0);
  lv_obj_set_style_border_color(b, on ? C_MINT : busy ? C_AMBER : C_LINE, 0);
  if (text) lv_obj_set_style_text_color(text, on ? C_MINT_INK : C_TEXT, 0);
}

lv_obj_t *page(lv_obj_t *tab, bool scroll) {
  lv_obj_set_style_pad_all(tab, 0, 0);
  if (!scroll) lv_obj_clear_flag(tab, LV_OBJ_FLAG_SCROLLABLE);
  lv_obj_set_scrollbar_mode(tab, LV_SCROLLBAR_MODE_OFF);
  return tab;
}

// Buttons call these (built below).
void pressed(lv_event_t *e);
void roomPressed(lv_event_t *e);
void heatPressed(lv_event_t *e);
void focusPressed(lv_event_t *e);

// --- Home -----------------------------------------------------------------------------------
void buildHome() {
  page(tHome, false);
  lblClock = label(tHome, &clock_84, C_TEXT, "--:--");
  lv_obj_set_pos(lblClock, 10, 8);
  lblInTemp = label(tHome, &font_20, C_TEXT);
  lv_obj_align(lblInTemp, LV_ALIGN_TOP_RIGHT, -14, 20);
  lblOutTemp = label(tHome, &font_20, C_SUB);
  lv_obj_align(lblOutTemp, LV_ALIGN_TOP_RIGHT, -14, 48);
  lblWarn = label(tHome, &font_16, C_RED);
  lv_obj_align(lblWarn, LV_ALIGN_TOP_RIGHT, -14, 76);

  lblDate = label(tHome, &font_20, C_SUB);
  lv_obj_set_pos(lblDate, 14, 96);
  lblPrayer = label(tHome, &font_16, C_MINT);
  lv_obj_set_pos(lblPrayer, 14, 122);
  lblRain = label(tHome, &font_16, C_SUB);
  lv_obj_set_width(lblRain, W - 28);
  lv_label_set_long_mode(lblRain, LV_LABEL_LONG_DOT);
  lv_obj_set_pos(lblRain, 14, 144);

  for (int i = 0; i < 4; i++) {
    lblEvents[i] = label(tHome, &font_16, C_TEXT);
    lv_label_set_recolor(lblEvents[i], true);
    lv_obj_set_width(lblEvents[i], W - 28);
    lv_label_set_long_mode(lblEvents[i], LV_LABEL_LONG_DOT);
    lv_obj_set_pos(lblEvents[i], 14, 174 + i * 21);
  }

  for (int i = 0; i < 4; i++) {
    int x = 12 + (i % 2) * 152, y = 264 + (i / 2) * 68;
    btn[i] = button(tHome, x, y, 144, 60, pressed, i);
    btnIcon[i] = label(btn[i], &font_28, C_SUB);
    lv_obj_align(btnIcon[i], LV_ALIGN_LEFT_MID, 12, 0);
    btnText[i] = label(btn[i], &font_16, C_TEXT);
    lv_obj_set_width(btnText[i], 90);
    lv_label_set_long_mode(btnText[i], LV_LABEL_LONG_WRAP);
    lv_obj_align(btnText[i], LV_ALIGN_LEFT_MID, 48, 0);
  }

  lblFoot = label(tHome, &font_16, C_SUB);
  lv_label_set_recolor(lblFoot, true);
  lv_obj_set_width(lblFoot, W - 28);
  lv_label_set_long_mode(lblFoot, LV_LABEL_LONG_DOT);
  lv_obj_set_pos(lblFoot, 14, 400);
}

// --- Day ------------------------------------------------------------------------------------
void buildDay() {
  page(tDay, true);
  for (int i = 0; i < 8; i++) {
    int x = 6 + i * 39;
    hrH[i] = label(tDay, &font_16, C_MUTED);
    hrIcon[i] = label(tDay, &font_20, C_SUB);
    hrTemp[i] = label(tDay, &font_16, C_TEXT);
    hrPop[i] = label(tDay, &font_16, C_SKY);
    lv_obj_t *col[] = {hrH[i], hrIcon[i], hrTemp[i], hrPop[i]};
    int ys[] = {10, 32, 60, 80};
    for (int k = 0; k < 4; k++) {
      lv_obj_set_width(col[k], 38);
      lv_obj_set_style_text_align(col[k], LV_TEXT_ALIGN_CENTER, 0);
      lv_obj_set_pos(col[k], x, ys[k]);
    }
  }
  lv_obj_t *line = plainBox(tDay);
  lv_obj_set_size(line, W - 24, 1);
  lv_obj_set_style_bg_color(line, C_LINE, 0);
  lv_obj_set_style_bg_opa(line, LV_OPA_COVER, 0);
  lv_obj_set_pos(line, 12, 108);
  for (int i = 0; i < 5; i++) {
    prName[i] = label(tDay, &font_16, C_MUTED);
    prTime[i] = label(tDay, &font_16, C_TEXT);
    for (lv_obj_t *l : {prName[i], prTime[i]}) {
      lv_obj_set_width(l, 62);
      lv_obj_set_style_text_align(l, LV_TEXT_ALIGN_CENTER, 0);
      lv_label_set_long_mode(l, LV_LABEL_LONG_CLIP);
    }
    lv_obj_set_pos(prName[i], 5 + i * 62, 118);
    lv_obj_set_pos(prTime[i], 5 + i * 62, 138);
  }
  lblAgenda = label(tDay, &font_16, C_TEXT);
  lv_label_set_recolor(lblAgenda, true);
  lv_obj_set_width(lblAgenda, W - 28);
  lv_label_set_long_mode(lblAgenda, LV_LABEL_LONG_WRAP);
  lv_obj_set_style_text_line_space(lblAgenda, 5, 0);
  lv_obj_set_pos(lblAgenda, 14, 172);
}

// --- House ----------------------------------------------------------------------------------
void buildHouse() {
  page(tHouse, false);
  lv_obj_t *h = card(tHouse, 12, 10, 296, 112);
  lblHeatTitle = label(h, &font_16, C_SUB, I_FIRE "  Heating");
  lv_obj_set_pos(lblHeatTitle, 12, 8);
  lblHeatNow = label(h, &big_44, C_TEXT, "-");
  lv_obj_set_pos(lblHeatNow, 10, 28);
  lblHeatSet = label(h, &font_16, C_SUB);
  lv_obj_set_pos(lblHeatSet, 12, 84);
  btnMinus = button(h, 140, 32, 44, 48, heatPressed, 0, 14);
  lv_obj_center(label(btnMinus, &font_28, C_TEXT, I_MINUS));
  btnPlus = button(h, 190, 32, 44, 48, heatPressed, 1, 14);
  lv_obj_center(label(btnPlus, &font_28, C_TEXT, I_PLUS));
  btnBoost = button(h, 240, 32, 46, 48, heatPressed, 2, 14);
  lblBoost = label(btnBoost, &font_28, C_AMBER, I_FIRE);
  lv_obj_center(lblBoost);

  lv_obj_t *t = label(tHouse, &font_16, C_MUTED, I_BULB "  Lamps");
  lv_obj_set_pos(t, 14, 132);
  for (int i = 0; i < 6; i++) {
    roomBtn[i] = button(tHouse, 12 + (i % 2) * 152, 156 + (i / 2) * 48, 144, 40, roomPressed, i, 12);
    roomText[i] = label(roomBtn[i], &font_16, C_TEXT);
    lv_obj_set_width(roomText[i], 136);
    lv_obj_set_style_text_align(roomText[i], LV_TEXT_ALIGN_CENTER, 0);
    lv_label_set_long_mode(roomText[i], LV_LABEL_LONG_DOT);
    lv_obj_center(roomText[i]);
    lv_obj_add_flag(roomBtn[i], LV_OBJ_FLAG_HIDDEN);
  }
  lblPeople = label(tHouse, &font_16, C_SUB);
  lv_label_set_recolor(lblPeople, true);
  lv_obj_set_width(lblPeople, W - 28);
  lv_label_set_long_mode(lblPeople, LV_LABEL_LONG_DOT);
  lv_obj_set_pos(lblPeople, 14, 306);
  for (int i = 0; i < 3; i++) {
    lblApps[i] = label(tHouse, &font_16, C_TEXT);
    lv_label_set_recolor(lblApps[i], true);
    lv_obj_set_width(lblApps[i], W - 28);
    lv_label_set_long_mode(lblApps[i], LV_LABEL_LONG_DOT);
    lv_obj_set_pos(lblApps[i], 14, 336 + i * 24);
  }
}

// --- Door -----------------------------------------------------------------------------------
void buildDoor() {
  page(tDoor, false);
  doorPic = lv_img_create(tDoor);
  lv_obj_set_pos(doorPic, 0, 0);
  lv_obj_set_size(doorPic, PIC_W, PIC_H);
  lv_obj_set_style_bg_color(doorPic, C_CARD, 0);
  lv_obj_set_style_bg_opa(doorPic, LV_OPA_COVER, 0);
  lblDoorHead = label(tDoor, &font_20, C_TEXT, I_BELL "  Doorbell");
  lv_obj_set_pos(lblDoorHead, 14, 250);
  lblDoorBattery = label(tDoor, &font_16, C_MUTED);
  lv_obj_align(lblDoorBattery, LV_ALIGN_TOP_RIGHT, -14, 254);
  for (int i = 0; i < 6; i++) {
    lblDoorEv[i] = label(tDoor, &font_16, C_SUB);
    lv_label_set_recolor(lblDoorEv[i], true);
    lv_obj_set_pos(lblDoorEv[i], 14 + (i % 2) * 152, 284 + (i / 2) * 24);
  }
  lblCar = label(tDoor, &font_16, C_SUB);
  lv_obj_set_width(lblCar, W - 28);
  lv_label_set_long_mode(lblCar, LV_LABEL_LONG_WRAP);
  lv_obj_set_pos(lblCar, 14, 364);
}

// --- Focus ----------------------------------------------------------------------------------
void buildFocus() {
  page(tFocus, false);
  focusArc = lv_arc_create(tFocus);
  lv_obj_set_size(focusArc, 220, 220);
  lv_obj_align(focusArc, LV_ALIGN_TOP_MID, 0, 12);
  lv_arc_set_rotation(focusArc, 270);
  lv_arc_set_bg_angles(focusArc, 0, 360);
  lv_arc_set_range(focusArc, 0, 1000);
  lv_arc_set_value(focusArc, 1000);
  lv_obj_remove_style(focusArc, NULL, LV_PART_KNOB);
  lv_obj_clear_flag(focusArc, LV_OBJ_FLAG_CLICKABLE);
  lv_obj_set_style_arc_width(focusArc, 14, LV_PART_MAIN);
  lv_obj_set_style_arc_width(focusArc, 14, LV_PART_INDICATOR);
  lv_obj_set_style_arc_color(focusArc, C_LINE, LV_PART_MAIN);
  lv_obj_set_style_arc_color(focusArc, C_MINT, LV_PART_INDICATOR);
  lv_obj_set_style_arc_rounded(focusArc, true, LV_PART_INDICATOR);
  lblFocusTime = label(tFocus, &big_44, C_TEXT, "25:00");
  lv_obj_align_to(lblFocusTime, focusArc, LV_ALIGN_CENTER, 0, -6);
  lblFocusUnder = label(tFocus, &font_16, C_SUB, "Ready");
  lv_obj_align_to(lblFocusUnder, focusArc, LV_ALIGN_CENTER, 0, 34);

  for (int i = 0; i < 3; i++) {
    chip[i] = button(tFocus, 22 + i * 96, 246, 84, 40, focusPressed, 10 + i, 20);
    char s[12];
    snprintf(s, sizeof s, "%d min", FOCUS_MINUTES[i]);
    chipText[i] = label(chip[i], &font_16, C_TEXT, s);
    lv_obj_center(chipText[i]);
  }
  btnGo = button(tFocus, 22, 300, 180, 60, focusPressed, 0);
  lblGo = label(btnGo, &font_20, C_MINT_INK, I_PLAY "  Start");
  lv_obj_center(lblGo);
  btnReset = button(tFocus, 214, 300, 84, 60, focusPressed, 1);
  lv_obj_center(label(btnReset, &font_28, C_SUB, I_RESET));
  lblFocusDone = label(tFocus, &font_16, C_MUTED);
  lv_obj_align(lblFocusDone, LV_ALIGN_TOP_MID, 0, 376);
}

// --- over everything: the doorbell, critical alerts, Focus over --------------------------------
void coverTapped(lv_event_t *) {
  dismissedAlert = shownAlert;
  shownAlert = "";
  lv_obj_add_flag(cover, LV_OBJ_FLAG_HIDDEN);
}

void buildCover() {
  cover = plainBox(lv_layer_top());
  lv_obj_set_size(cover, W, H);
  lv_obj_set_style_bg_color(cover, lv_color_black(), 0);
  lv_obj_set_style_bg_opa(cover, LV_OPA_COVER, 0);
  lv_obj_add_flag(cover, LV_OBJ_FLAG_CLICKABLE);
  lv_obj_add_event_cb(cover, coverTapped, LV_EVENT_CLICKED, NULL);
  coverIcon = label(cover, &icons_40, C_AMBER, I_BELL);
  lv_obj_align(coverIcon, LV_ALIGN_TOP_MID, 0, 20);
  coverTitle = label(cover, &font_28, C_TEXT);
  lv_obj_set_width(coverTitle, W - 24);
  lv_obj_set_style_text_align(coverTitle, LV_TEXT_ALIGN_CENTER, 0);
  lv_label_set_long_mode(coverTitle, LV_LABEL_LONG_WRAP);
  lv_obj_align(coverTitle, LV_ALIGN_TOP_MID, 0, 72);
  coverPic = lv_img_create(cover);
  lv_obj_align(coverPic, LV_ALIGN_TOP_MID, 0, 150);
  lv_obj_add_flag(coverPic, LV_OBJ_FLAG_HIDDEN);
  coverDetail = label(cover, &font_20, C_SUB);
  lv_obj_set_width(coverDetail, W - 24);
  lv_obj_set_style_text_align(coverDetail, LV_TEXT_ALIGN_CENTER, 0);
  lv_label_set_long_mode(coverDetail, LV_LABEL_LONG_WRAP);
  lv_obj_align(coverDetail, LV_ALIGN_TOP_MID, 0, 112);
  coverHint = label(cover, &font_16, C_MUTED, "Tap to close");
  lv_obj_align(coverHint, LV_ALIGN_BOTTOM_MID, 0, -14);
  lv_obj_add_flag(cover, LV_OBJ_FLAG_HIDDEN);
}

void showCover(const char *icon, lv_color_t iconColour, lv_color_t bg, const String &title, const String &detail, bool withPic) {
  lv_label_set_text(coverIcon, icon);
  lv_obj_set_style_text_color(coverIcon, iconColour, 0);
  lv_label_set_text(coverTitle, title.c_str());
  lv_label_set_text(coverDetail, detail.c_str());
  if (withPic) {
    lv_obj_clear_flag(coverPic, LV_OBJ_FLAG_HIDDEN);
    lv_obj_align(coverDetail, LV_ALIGN_TOP_MID, 0, 400);
  } else {
    lv_obj_add_flag(coverPic, LV_OBJ_FLAG_HIDDEN);
    lv_obj_align(coverDetail, LV_ALIGN_TOP_MID, 0, 150);
  }
  lv_obj_set_style_bg_color(cover, bg, 0);
  lv_obj_clear_flag(cover, LV_OBJ_FLAG_HIDDEN);
}

void buildUi() {
  lv_obj_t *scr = lv_scr_act();
  lv_obj_set_style_bg_color(scr, C_BG, 0);
  lv_obj_set_style_bg_opa(scr, LV_OPA_COVER, 0);
  tabs = lv_tabview_create(scr, LV_DIR_BOTTOM, TAB_BAR);
  lv_obj_set_style_bg_color(tabs, C_BG, 0);
  lv_obj_t *bar = lv_tabview_get_tab_btns(tabs);
  lv_obj_set_style_bg_color(bar, lv_color_hex(0x1a120d), 0);
  lv_obj_set_style_bg_opa(bar, LV_OPA_COVER, 0);
  lv_obj_set_style_border_width(bar, 0, 0);
  lv_obj_set_style_text_font(bar, &font_16, 0);
  lv_obj_set_style_text_color(bar, C_MUTED, 0);
  lv_obj_set_style_text_color(bar, C_MINT, LV_PART_ITEMS | LV_STATE_CHECKED);
  lv_obj_set_style_bg_opa(bar, LV_OPA_TRANSP, LV_PART_ITEMS | LV_STATE_CHECKED);
  lv_obj_set_style_border_side(bar, LV_BORDER_SIDE_TOP, LV_PART_ITEMS | LV_STATE_CHECKED);
  lv_obj_set_style_border_color(bar, C_MINT, LV_PART_ITEMS | LV_STATE_CHECKED);
  lv_obj_set_style_border_width(bar, 3, LV_PART_ITEMS | LV_STATE_CHECKED);
  tHome = lv_tabview_add_tab(tabs, I_HOUSE "\nHome");
  tDay = lv_tabview_add_tab(tabs, I_CALENDAR "\nDay");
  tHouse = lv_tabview_add_tab(tabs, I_FIRE "\nHouse");
  tDoor = lv_tabview_add_tab(tabs, I_BELL "\nDoor");
  tFocus = lv_tabview_add_tab(tabs, I_HOURGLASS "\nFocus");
  lv_obj_clear_flag(lv_tabview_get_content(tabs), LV_OBJ_FLAG_SCROLL_ELASTIC);
  buildHome();
  buildDay();
  buildHouse();
  buildDoor();
  buildFocus();
  buildCover();
}

// --- the time -------------------------------------------------------------------------------
bool isNight(const struct tm &t) {
  int m = t.tm_hour * 60 + t.tm_min;
  return m >= NIGHT_FROM || m < NIGHT_UNTIL;
}

void showFocus() {
  uint32_t left = focusRunning ? (focusEndsAt > millis() ? focusEndsAt - millis() : 0) : focusLeftMs;
  uint32_t secs = (left + 999) / 1000;
  char s[12];
  snprintf(s, sizeof s, "%02lu:%02lu", (unsigned long)(secs / 60), (unsigned long)(secs % 60));
  lv_label_set_text(lblFocusTime, s);
  lv_arc_set_value(focusArc, (int)(1000.0f * left / (focusMinutes * 60000.0f)));
  lv_label_set_text(lblFocusUnder, focusRunning ? "Focusing" : left < focusMinutes * 60000UL ? "Paused" : "Ready");
  lv_label_set_text(lblGo, focusRunning ? I_PAUSE "  Pause" : left < focusMinutes * 60000UL ? I_PLAY "  Carry on" : I_PLAY "  Start");
  lv_obj_center(lblGo);
  paint(btnGo, lblGo, true);
  for (int i = 0; i < 3; i++) paint(chip[i], chipText[i], FOCUS_MINUTES[i] == focusMinutes);
  String done = focusDone ? String(I_CHECK "  ") + focusDone + (focusDone == 1 ? " session today" : " sessions today") : String("");
  lv_label_set_text(lblFocusDone, done.c_str());
  lv_obj_align(lblFocusDone, LV_ALIGN_TOP_MID, 0, 376);
}

void sendAction(const String &body);

void focusOver() {
  focusRunning = false;
  focusLeftMs = focusMinutes * 60000UL;
  focusDone++;
  lastTouch = millis();
  shownAlert = "focus";
  showCover(I_HOURGLASS, C_MINT, lv_color_hex(0x0b2a23), "Time for a break", String(focusMinutes) + " minutes done. Stand up, stretch, have some water.", false);
  showFocus();
  sendAction("{\"what\":\"flash\"}");
}

void showTime() {
  struct tm t;
  if (!localNow(t)) {
    lv_label_set_text(lblClock, "--:--");
    return;
  }
  if (focusDay != t.tm_yday) {
    focusDay = t.tm_yday;
    focusDone = 0;
  }
  char clock[8], date[32], name[12], month[6];
  snprintf(clock, sizeof clock, "%02d:%02d", t.tm_hour, t.tm_min);
  lv_label_set_text(lblClock, clock);
  strftime(name, sizeof name, "%A", &t);
  strftime(month, sizeof month, "%b", &t);
  snprintf(date, sizeof date, "%s %d %s", name, t.tm_mday, month);
  lv_label_set_text(lblDate, date);

  // The next prayer, with how long to go.
  JsonVariant p = snap["prayer"];
  if (p.isNull()) {
    lv_label_set_text(lblPrayer, "");
  } else {
    int at = minutesOf(p["start"], -1), now = t.tm_hour * 60 + t.tm_min;
    bool today = !strcmp(p["day"] | "today", "today");
    String s = String(I_MOSQUE "  ") + noHash(p["name"]) + " " + (p["start"] | "");
    if (!today) s += " tomorrow";
    else if (at >= now) {
      int left = at - now;
      s += left < 60 ? String("  -  in ") + left + " min" : String("  -  in ") + left / 60 + " h " + left % 60 + " min";
    }
    lv_label_set_text(lblPrayer, s.c_str());
  }

  if (focusRunning && millis() >= focusEndsAt) focusOver();
  if (focusRunning || lv_tabview_get_tab_act(tabs) == 4) showFocus();

  // Back to Home when left alone (not while the timer's on screen and running).
  uint16_t tab = lv_tabview_get_tab_act(tabs);
  if (tab != 0 && millis() - lastTouch > BACK_HOME_MS && !(tab == 4 && focusRunning)) lv_tabview_set_act(tabs, 0, LV_ANIM_OFF);

  // Bright while someone's at the desk or just touched it; dim when empty; dark at night.
  bool present = snap["room"]["present"] | false;
  bool touched = lastTouch && millis() - lastTouch < TOUCH_AWAKE_MS;
  bool covered = !lv_obj_has_flag(cover, LV_OBJ_FLAG_HIDDEN);
  setBacklight(present || touched || covered ? BL_AWAKE : isNight(t) ? BL_NIGHT : BL_IDLE);
}

// --- what the Pi sends ----------------------------------------------------------------------
void styleButton(int i, bool on, bool busy, const char *icon, const String &text) {
  paint(btn[i], btnText[i], on, busy);
  lv_obj_set_style_text_color(btnIcon[i], on ? C_MINT_INK : busy ? C_AMBER : C_SUB, 0);
  lv_label_set_text(btnIcon[i], icon);
  lv_label_set_text(btnText[i], text.c_str());
}

void updateButtons() {
  JsonArray lamps = snap["room"]["lamps"].as<JsonArray>();
  for (int i = 0; i < 2; i++) {
    if (i >= (int)lamps.size()) {
      lv_obj_add_flag(btn[i], LV_OBJ_FLAG_HIDDEN);
      continue;
    }
    lv_obj_clear_flag(btn[i], LV_OBJ_FLAG_HIDDEN);
    JsonVariant l = lamps[i];
    const char *name = l["name"] | "Lamp";
    bool strip = strstr(name, "Strip") || strstr(name, "strip");
    String text = noHash(name);
    if (l["error"] | false) text += "\nNot answering";
    styleButton(i, l["on"] | false, l["error"] | false, strip ? I_STRIP : I_BULB, text);
  }
  JsonVariant tv = snap["tv"];
  if (tv.isNull()) {
    lv_obj_add_flag(btn[2], LV_OBJ_FLAG_HIDDEN);
  } else {
    lv_obj_clear_flag(btn[2], LV_OBJ_FLAG_HIDDEN);
    bool on = tv["on"] | false;
    if (tvPendingAt && (on == tvPendingOn || millis() - tvPendingAt > TV_PENDING_MS)) tvPendingAt = 0;
    bool busy = tvPendingAt != 0;
    styleButton(2, on && !busy, busy, I_TV, busy ? (tvPendingOn ? "TV\nStarting..." : "TV\nTurning off") : on ? "TV\nOn" : "TV\nOff");
  }
  styleButton(3, false, false, I_LEAVE, "All off");

  JsonArray rooms = snap["rooms"].as<JsonArray>();
  for (int i = 0; i < 6; i++) {
    if (i >= (int)rooms.size()) {
      lv_obj_add_flag(roomBtn[i], LV_OBJ_FLAG_HIDDEN);
      continue;
    }
    lv_obj_clear_flag(roomBtn[i], LV_OBJ_FLAG_HIDDEN);
    bool on = rooms[i]["on"] | false;
    lv_label_set_text(roomText[i], noHash(rooms[i]["room"]).c_str());
    paint(roomBtn[i], roomText[i], on);
  }
}

void updateHeating() {
  JsonVariant h = snap["heating"];
  if (h.isNull()) {
    lv_label_set_text(lblHeatTitle, I_FIRE "  No thermostat");
    return;
  }
  const char *mode = h["mode"] | "";
  float target = h["target"] | 0.0f;
  if (heatPendingAt && (fabsf(target - heatPending) < 0.05f || millis() - heatPendingAt > HEAT_PENDING_MS)) heatPendingAt = 0;
  if (heatPendingAt) target = heatPending;
  bool off = !strcmp(mode, "OFF") && !heatPendingAt;
  bool boost = !strcmp(mode, "BOOST");
  bool firing = h["heating"] | false;
  String title = String(I_FIRE "  ") + (boost ? String("Boost, ") + (h["boost_minutes"] | 0) + " min left" : off ? String("Heating off") : !strcmp(mode, "SCHEDULE") ? String("On schedule") : String("Heating"));
  lv_label_set_text(lblHeatTitle, title.c_str());
  lv_obj_set_style_text_color(lblHeatTitle, firing ? C_AMBER : C_SUB, 0);
  if (h["temp"].isNull()) lv_label_set_text(lblHeatNow, "-");
  else lv_label_set_text(lblHeatNow, temperature(h["temp"].as<float>(), true).c_str());
  String set = off ? String("Off") : String("Set to ") + temperature(target, true) + (firing ? "  " I_FIRE : "");
  lv_label_set_text(lblHeatSet, set.c_str());
  lv_obj_set_style_text_color(lblHeatSet, firing ? C_AMBER : C_SUB, 0);
  paint(btnBoost, nullptr, boost);
  lv_obj_set_style_text_color(lblBoost, boost ? C_MINT_INK : C_AMBER, 0);
}

void updateDay() {
  JsonArray hrs = snap["hours"].as<JsonArray>();
  for (int i = 0; i < 8; i++) {
    bool has = i < (int)hrs.size();
    JsonVariant h = hrs[i];
    lv_label_set_text(hrH[i], has ? (h["h"] | "") : "");
    const char *icon = has ? (h["icon"] | "cloud") : "";
    lv_label_set_text(hrIcon[i], has ? glyph(icon) : "");
    lv_obj_set_style_text_color(hrIcon[i], !strcmp(icon, "rain") || !strcmp(icon, "storm") ? C_SKY : !strcmp(icon, "sun") || !strcmp(icon, "cloud_sun") ? C_AMBER : C_SUB, 0);
    lv_label_set_text(hrTemp[i], has ? temperature(h["temp"] | 0, false).c_str() : "");
    int pop = has ? (h["pop"] | 0) : 0;
    lv_label_set_text(hrPop[i], pop >= 20 ? (String(pop) + "%").c_str() : "");
  }
  JsonArray prs = snap["prayers"].as<JsonArray>();
  const char *next = snap["prayer"]["name"] | "";
  bool nextToday = !strcmp(snap["prayer"]["day"] | "", "today");
  for (int i = 0; i < 5; i++) {
    bool has = i < (int)prs.size();
    lv_label_set_text(prName[i], has ? noHash(prs[i]["name"]).c_str() : "");
    lv_label_set_text(prTime[i], has ? (prs[i]["start"] | "") : "");
    bool isNext = has && nextToday && !strcmp(prs[i]["name"] | "", next);
    lv_obj_set_style_text_color(prTime[i], isNext ? C_MINT : C_TEXT, 0);
    lv_obj_set_style_text_color(prName[i], isNext ? C_MINT : C_MUTED, 0);
  }
  String a;
  for (const char *day : {"today", "tomorrow"}) {
    JsonArray evs = snap["day"][day].as<JsonArray>();
    a += String("#b3a49a ") + (strcmp(day, "today") ? "Tomorrow" : "Today") + "#\n";
    if (!evs.size()) a += "#7d6f66 Nothing on the calendar#\n";
    for (JsonVariant e : evs) a += String("#4fe3c1 ") + noHash(e["at"]) + "#  " + noHash(e["title"]) + "\n";
    a += "\n";
  }
  a.trim();
  lv_label_set_text(lblAgenda, a.c_str());
}

void updateHouse() {
  updateHeating();
  String p = I_USER "  ";
  for (JsonVariant x : snap["people"].as<JsonArray>()) {
    bool home = x["home"] | false;
    const char *room = x["room"] | "";
    p += String(home ? "#4fe3c1 " : "#7d6f66 ") + noHash(x["name"]) + (home ? (*room ? String(" (") + noHash(room) + ")" : String(" (home)")) : String(" (out)")) + "#   ";
  }
  lv_label_set_text(lblPeople, p.c_str());
  JsonArray apps = snap["appliances"].as<JsonArray>();
  for (int i = 0; i < 3; i++) {
    if (i >= (int)apps.size()) {
      lv_label_set_text(lblApps[i], "");
      continue;
    }
    JsonVariant a = apps[i];
    const char *tone = a["tone"] | "idle";
    const char *colour = !strcmp(tone, "warn") ? "f5a742" : !strcmp(tone, "on") ? "4fe3c1" : !strcmp(tone, "done") ? "5cc8ff" : "7d6f66";
    String name = noHash(a["name"]);
    const char *icon = strstr(name.c_str(), "ish") ? I_SOAP : I_SHIRT;
    lv_label_set_text(lblApps[i], (String(icon) + "  " + name + "  #" + colour + " " + noHash(a["text"]) + "#").c_str());
  }
}

void updateDoor() {
  JsonVariant d = snap["door"];
  if (d.isNull()) return;
  const char *last = d["last_ring"] | "";
  lv_label_set_text(lblDoorHead, (String(I_BELL "  ") + (*last ? String("Last rang ") + last : String("No rings lately"))).c_str());
  lv_label_set_text(lblDoorBattery, d["battery"].isNull() ? "" : (String(I_BATTERY " ") + (d["battery"] | 0) + "%").c_str());
  lv_obj_align(lblDoorBattery, LV_ALIGN_TOP_RIGHT, -14, 254);
  JsonArray evs = d["events"].as<JsonArray>();
  for (int i = 0; i < 6; i++) {
    if (i >= (int)evs.size()) {
      lv_label_set_text(lblDoorEv[i], "");
      continue;
    }
    bool ding = !strcmp(evs[i]["kind"] | "", "ding");
    String s = ding ? String("#f5a742 " I_BELL "  Ring ") : String(I_WALK "  Motion ");
    s += String(evs[i]["at"] | "") + ((evs[i]["today"] | true) ? "" : " (yest.)") + (ding ? "#" : "");
    lv_label_set_text(lblDoorEv[i], s.c_str());
  }
  lv_label_set_text(lblCar, d["car"].isNull() ? "" : (String(I_CAR "  ") + noHash(d["car"])).c_str());
}

void updateHome() {
  JsonVariant r = snap["room"];
  String in = r["temp"].isNull() ? String("") : String(I_HOUSE "  ") + temperature(r["temp"].as<float>(), true);
  lv_label_set_text(lblInTemp, in.c_str());
  lv_obj_align(lblInTemp, LV_ALIGN_TOP_RIGHT, -14, 20);
  JsonVariant o = snap["outside"];
  bool wet = o["wet"] | false;
  if (o.isNull()) {
    lv_label_set_text(lblOutTemp, "");
    lv_label_set_text(lblRain, "");
  } else {
    lv_label_set_text(lblOutTemp, (String(glyph(o["icon"])) + "  " + temperature(o["temp"] | 0, false)).c_str());
    lv_obj_set_style_text_color(lblOutTemp, wet ? C_SKY : C_SUB, 0);
    lv_label_set_text(lblRain, (String(wet ? I_UMBRELLA "  " : I_CLOUD "  ") + noHash(o["rain"])).c_str());
    lv_obj_set_style_text_color(lblRain, wet ? C_SKY : C_SUB, 0);
  }
  lv_obj_align(lblOutTemp, LV_ALIGN_TOP_RIGHT, -14, 48);

  JsonArray ev = snap["events"].as<JsonArray>();
  for (int i = 0; i < 4; i++) {
    if (i >= (int)ev.size()) {
      lv_label_set_text(lblEvents[i], i == 0 ? "#7d6f66 " I_CALENDAR "  Nothing else on the calendar#" : "");
      continue;
    }
    JsonVariant e = ev[i];
    // "Tomorrow" alone for an all-day event, "Tmrw 09:00" for one with a time.
    const char *day = e["day"] | "Today", *at = e["at"] | "";
    bool allDay = !strcmp(at, "All day");
    String when = !strcmp(day, "Today") ? String(at) : allDay ? String(day) : (!strcmp(day, "Tomorrow") ? String("Tmrw ") : String(day) + " ") + at;
    lv_label_set_text(lblEvents[i], (String("#4fe3c1 ") + noHash(when.c_str()) + "#  " + noHash(e["title"])).c_str());
  }

  // The bottom line: an alert, else what's playing, else who's home.
  String foot;
  for (JsonVariant a : snap["alerts"].as<JsonArray>()) {
    if (a["urgent"] | false) continue;
    foot = String("#f5a742 ") + glyph(a["icon"]) + "  " + noHash(a["title"]) + "#";
    break;
  }
  if (!foot.length() && !snap["music"].isNull()) {
    JsonVariant m = snap["music"];
    foot = String(I_MUSIC "  ") + noHash(m["title"]) + (m["by"].isNull() ? "" : String(" - ") + noHash(m["by"]));
  }
  if (!foot.length()) {
    for (JsonVariant p : snap["people"].as<JsonArray>()) {
      bool home = p["home"] | false;
      foot += String(home ? "#4fe3c1 " I_DOT "# " : "#7d6f66 " I_DOT "# ") + noHash(p["name"]) + "   ";
    }
  }
  lv_label_set_text(lblFoot, foot.c_str());
}

void updateUi() {
  updateHome();
  updateButtons();
  updateDay();
  updateHouse();
  updateDoor();
}

// --- the doorbell's picture and the alerts that take over the screen ----------------------------
bool fetchPicture() {
  if (!pic) pic = (uint16_t *)heap_caps_malloc(PIC_W * PIC_H * 2, MALLOC_CAP_SPIRAM);
  if (!pic) return false;
  HTTPClient http;
  http.setTimeout(8000);
  http.begin(String(DASHBOARD_URL) + "/api/office/doorbell.raw");
  http.addHeader("Authorization", String("Bearer ") + OFFICE_TOKEN);
  bool ok = false;
  if (http.GET() == 200) {
    WiFiClient *s = http.getStreamPtr();
    size_t want = PIC_W * PIC_H * 2, got = 0;
    uint32_t until = millis() + 8000;
    uint8_t *dst = (uint8_t *)pic;
    while (got < want && millis() < until && (http.connected() || s->available())) {
      int n = s->available();
      if (n > 0) got += s->readBytes(dst + got, min((size_t)n, want - got));
      else delay(2);
      loopBeat = millis();
    }
    ok = got == want;
  }
  http.end();
  if (ok) {
    picDsc.header.always_zero = 0;
    picDsc.header.w = PIC_W;
    picDsc.header.h = PIC_H;
    picDsc.header.cf = LV_IMG_CF_TRUE_COLOR;
    picDsc.data_size = PIC_W * PIC_H * 2;
    picDsc.data = (const uint8_t *)pic;
    lv_img_cache_invalidate_src(&picDsc);
    lv_img_set_src(coverPic, &picDsc);
    lv_img_set_src(doorPic, &picDsc);
  }
  return ok;
}

// The newest picture, when the Door tab's open or the doorbell's just rung.
bool freshPicture() {
  uint32_t at = snap["doorbell_at"] | 0;
  if (!at || at == picAt) return false;
  if (!fetchPicture()) return false;
  picAt = at;
  return true;
}

void updateCover() {
  if (shownAlert == "focus") return;  // Focus over: until it's tapped
  JsonVariant urgent;
  for (JsonVariant a : snap["alerts"].as<JsonArray>())
    if (a["urgent"] | false) {
      urgent = a;
      break;
    }
  String id = urgent.isNull() ? "" : String(urgent["id"] | "");
  if (!id.length() || id == dismissedAlert) {
    if (shownAlert.length()) lv_obj_add_flag(cover, LV_OBJ_FLAG_HIDDEN);
    shownAlert = "";
    return;
  }
  bool doorbell = !strcmp(urgent["kind"] | "", "doorbell");
  // The picture Ring takes of the press can arrive a few seconds after it: fetched when it does.
  bool newPic = doorbell && freshPicture();
  if (id == shownAlert && !newPic) return;
  if (id != shownAlert) lastTouch = millis();  // stays lit a while after it's closed
  shownAlert = id;
  // Only a picture taken at or after the press (not the last motion's).
  uint32_t rang = (uint32_t)atol(id.c_str() + (id.startsWith("ring:") ? 5 : 0));
  showCover(doorbell ? I_BELL : I_WARN, doorbell ? C_AMBER : C_RED, doorbell ? lv_color_black() : lv_color_hex(0x3a0d0a),
            noHash(urgent["title"]), noHash(urgent["detail"]), doorbell && picAt && picAt + 5 >= rang);
}

// --- the Pi ---------------------------------------------------------------------------------
void setWarn(const char *text) { lv_label_set_text(lblWarn, text); }

void gotSnapshot() {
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
  updateCover();
  if (lv_tabview_get_tab_act(tabs) == 3) freshPicture();
}

bool fetchSnapshot() {
  if (WiFi.status() != WL_CONNECTED) return false;
  HTTPClient http;
  http.setTimeout(6000);
  http.begin(String(DASHBOARD_URL) + "/api/office?rssi=" + WiFi.RSSI() + "&ap=" + WiFi.BSSIDstr());
  http.addHeader("Authorization", String("Bearer ") + OFFICE_TOKEN);
  int code = http.GET();
  bool ok = code == 200 && !deserializeJson(snap, http.getString());
  if (code != 200) Serial.printf("dashboard said %d\n", code);
  http.end();
  if (ok) {
    gotSnapshot();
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

void sendAction(const String &body) {
  if (WiFi.status() != WL_CONNECTED) return;
  HTTPClient http;
  http.setTimeout(10000);
  http.begin(String(DASHBOARD_URL) + "/api/office/action");
  http.addHeader("Authorization", String("Bearer ") + OFFICE_TOKEN);
  http.addHeader("Content-Type", "application/json");
  int code = http.POST(body);
  bool ok = code == 200 && !deserializeJson(snap, http.getString());
  http.end();
  if (ok) gotSnapshot();
  else setWarn(I_WARN);
  lastFetch = millis();
}

// --- the buttons ----------------------------------------------------------------------------
void pressed(lv_event_t *e) {
  int i = (int)(intptr_t)lv_event_get_user_data(e);
  lastTouch = millis();
  if (i < 2) {
    JsonVariant l = snap["room"]["lamps"][i];
    if (l.isNull()) return;
    bool on = !(l["on"] | false);
    l["on"] = on;  // straight away, before the Pi answers
    updateButtons();
    lv_refr_now(NULL);
    JsonDocument b;
    b["what"] = "lamp";
    b["lamp"] = l["name"];
    b["on"] = on;
    String body;
    serializeJson(b, body);
    sendAction(body);
  } else if (i == 2) {
    if (snap["tv"].isNull() || tvPendingAt) return;
    tvPendingOn = !(snap["tv"]["on"] | false);
    tvPendingAt = millis();
    updateButtons();
    lv_refr_now(NULL);
    sendAction(String("{\"what\":\"tv\",\"on\":") + (tvPendingOn ? "true" : "false") + "}");
  } else {
    for (JsonVariant l : snap["room"]["lamps"].as<JsonArray>()) l["on"] = false;
    if (snap["tv"]["on"] | false) {
      tvPendingOn = false;
      tvPendingAt = millis();
    }
    updateButtons();
    lv_refr_now(NULL);
    sendAction("{\"what\":\"all_off\"}");
  }
}

void roomPressed(lv_event_t *e) {
  int i = (int)(intptr_t)lv_event_get_user_data(e);
  lastTouch = millis();
  JsonVariant r = snap["rooms"][i];
  if (r.isNull()) return;
  bool on = !(r["on"] | false);
  r["on"] = on;
  updateButtons();
  lv_refr_now(NULL);
  JsonDocument b;
  b["what"] = "room";
  b["room"] = r["room"];
  b["on"] = on;
  String body;
  serializeJson(b, body);
  sendAction(body);
}

void heatPressed(lv_event_t *e) {
  int i = (int)(intptr_t)lv_event_get_user_data(e);
  lastTouch = millis();
  JsonVariant h = snap["heating"];
  if (h.isNull()) return;
  if (i == 2) {
    bool boost = !strcmp(h["mode"] | "", "BOOST");
    sendAction(boost ? "{\"what\":\"heating\",\"action\":\"cancel_boost\"}" : "{\"what\":\"heating\",\"action\":\"boost\",\"minutes\":30}");
    return;
  }
  // From off (or a frost setting), the first press starts from 18.5.
  float base = heatPendingAt ? heatPending : (h["target"] | 0.0f);
  if (!strcmp(h["mode"] | "", "OFF") || base < 10) base = 18.5f + (i ? 0 : 1.0f);
  float t = constrain(base + (i ? 0.5f : -0.5f), 10.0f, 25.0f);
  heatPending = t;
  heatPendingAt = millis();
  updateHeating();
  lv_refr_now(NULL);
  char body[80];
  snprintf(body, sizeof body, "{\"what\":\"heating\",\"action\":\"target\",\"target\":%.1f}", t);
  sendAction(body);
}

void focusPressed(lv_event_t *e) {
  int i = (int)(intptr_t)lv_event_get_user_data(e);
  lastTouch = millis();
  if (i >= 10) {  // a length: only while it isn't running
    if (focusRunning) return;
    focusMinutes = FOCUS_MINUTES[i - 10];
    focusLeftMs = focusMinutes * 60000UL;
  } else if (i == 0) {
    if (focusRunning) {
      focusLeftMs = focusEndsAt > millis() ? focusEndsAt - millis() : 0;
      focusRunning = false;
    } else {
      focusEndsAt = millis() + focusLeftMs;
      focusRunning = true;
    }
  } else {
    focusRunning = false;
    focusLeftMs = focusMinutes * 60000UL;
  }
  showFocus();
}

// --- from a browser: http://office-panel.local/screen.bmp?key=<OTA_PASSWORD>, /info, /tab?n= ----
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
  put32(22, (uint32_t)(-H));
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

// /tab?n=2&key=... shows a tab (for checking it from a browser).
void showTab() {
  if (!keyOk()) return;
  lv_tabview_set_act(tabs, constrain(web.arg("n").toInt(), 0, 4), LV_ANIM_OFF);
  lastTouch = millis();
  if (lv_tabview_get_tab_act(tabs) == 3) freshPicture();
  web.send(200, "text/plain", "ok");
}

void showInfo() {
  if (!keyOk()) return;
  char s[256];
  snprintf(s, sizeof s, "started: %s\nup: %lu min\nwifi: %d dBm %s\nlast look ok: %lus ago\nbacklight: %d\nfree heap: %u, psram: %u\n",
           bootWhy.c_str(), millis() / 60000, WiFi.RSSI(), WiFi.BSSIDstr().c_str(),
           haveSnap ? (millis() - lastOkAt) / 1000 : 0, backlight, ESP.getFreeHeap(), ESP.getFreePsram());
  web.send(200, "text/plain", s);
}

void tabChanged(lv_event_t *) {
  lastTouch = millis();
  uint16_t tab = lv_tabview_get_tab_act(tabs);
  if (tab == 3) freshPicture();
  if (tab == 4) showFocus();
}

// --- setup and loop -------------------------------------------------------------------------
void setup() {
  loopBeat = millis();
  Serial.begin(115200);
  bootWhy = startReason();
  Serial.printf("started: %s\n", bootWhy.c_str());

  if (!gfx->begin()) Serial.println("display didn't start");
  gfx->fillScreen(BLACK);
  gfx->flush();
  ledcSetup(0, 5000, 8);
  ledcAttachPin(GFX_BL, 0);
  ledcWrite(0, BL_AWAKE);

  Wire.begin(TOUCH_SDA, TOUCH_SCL, 400000);

  lv_init();
  static const uint32_t BUF_PX = W * 40;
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
  lv_disp_t *disp = lv_disp_drv_register(&dispDrv);
  lv_theme_default_init(disp, lv_palette_main(LV_PALETTE_TEAL), lv_palette_main(LV_PALETTE_AMBER), true, &font_20);
  static lv_indev_drv_t indevDrv;
  lv_indev_drv_init(&indevDrv);
  indevDrv.type = LV_INDEV_TYPE_POINTER;
  indevDrv.read_cb = readTouch;
  lv_indev_drv_register(&indevDrv);

  buildUi();
  lv_obj_add_event_cb(tabs, tabChanged, LV_EVENT_VALUE_CHANGED, NULL);
  updateButtons();
  showFocus();
  showTime();
  lastTouch = millis();

  WiFi.mode(WIFI_STA);
  WiFi.setHostname("office-panel");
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
  }

  if (WiFi.status() == WL_CONNECTED) {
    if (!otaStarted) {
      ArduinoOTA.setHostname("office-panel");
      ArduinoOTA.setPassword(OTA_PASSWORD);
      ArduinoOTA.onProgress([](unsigned int, unsigned int) { loopBeat = millis(); });
      ArduinoOTA.onEnd([]() {
        strlcpy(restartNote, "Update installed", sizeof restartNote);
        restartMagic = RESTART_MAGIC;
      });
      ArduinoOTA.begin();
      web.on("/screen.bmp", sendScreenshot);
      web.on("/info", showInfo);
      web.on("/ble", []() {
        if (keyOk()) web.send(200, "text/plain", bleListen::info());
      });
      web.on("/tab", showTab);
      web.begin();
      otaStarted = true;
      Serial.printf("Wi-Fi: %s\n", WiFi.localIP().toString().c_str());
      lastFetch = 0;
    }
    ArduinoOTA.handle();
    web.handleClient();
    bleListen::tick(DASHBOARD_URL, OFFICE_TOKEN, "office-panel");
    uint32_t every = failedLooks ? RETRY_MS : backlight == BL_AWAKE ? LOOK_AWAKE_MS : LOOK_IDLE_MS;
    if (!lastFetch || now - lastFetch >= every) {
      lastFetch = now ? now : 1;
      fetchSnapshot();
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
