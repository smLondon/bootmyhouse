// The boiler camera (see platformio.ini and backend/core/boilercam.py).
//
// Each wake: start the camera, join the Wi-Fi, take a burst of photos a second apart (the boiler's
// display flashes "Lo" in turn with the pressure when the pressure's low, so one photo could miss
// it), POST them to the Pi together, and sleep for as long as the answer says ({"sleep": seconds}). If the
// Pi can't be reached it tries again sooner (30 min, then 1, 2, 4 h), so a Pi restart doesn't cost
// a day's readings, nor a long outage the battery.
//
// Plugged in afresh (not waking from sleep) it first stays awake for 10 minutes, so it can be
// aimed: http://boilercam.local/ shows what it sees, a new photo every 2 s. Updates over Wi-Fi
// work then too.

#include <Arduino.h>
#include <ArduinoJson.h>
#include <ArduinoOTA.h>
#include <ESPmDNS.h>
#include <HTTPClient.h>
#include <WebServer.h>
#include <WiFi.h>
#include <esp_camera.h>
#include <img_converters.h>
#include <esp_sleep.h>
#include <esp_wifi.h>

#include "secrets.h"

#if defined(CAMERA_AI_THINKER)
#define PWDN 32
#define RESET -1
#define XCLK 0
#define SIOD 26
#define SIOC 27
#define Y9 35
#define Y8 34
#define Y7 39
#define Y6 36
#define Y5 21
#define Y4 19
#define Y3 18
#define Y2 5
#define VSYNC 25
#define HREF 23
#define PCLK 22
#else  // CAMERA_WROVER_KIT: Freenove ESP32-WROVER CAM
#define PWDN -1
#define RESET -1
#define XCLK 21
#define SIOD 26
#define SIOC 27
#define Y9 35
#define Y8 34
#define Y7 39
#define Y6 36
#define Y5 19
#define Y4 18
#define Y3 5
#define Y2 4
#define VSYNC 25
#define HREF 23
#define PCLK 22
#endif

namespace {

constexpr uint32_t AIM_MS = 10 * 60 * 1000;  // awake this long after being plugged in
constexpr uint32_t WIFI_MS = 15000;          // give up joining after this
constexpr int SETTLE_FRAMES = 4;             // thrown away: the first frames are too dark or too bright
constexpr int BURST = 5;                     // photos each wake...
constexpr uint32_t BURST_GAP_MS = 900;       // ...this far apart
constexpr int GC0308 = 0x9b;                 // the camera on this board (no JPEG of its own)
constexpr uint32_t RETRY_S = 30 * 60;        // first retry when the Pi can't be reached; doubles, up to...
constexpr uint32_t RETRY_MAX_S = 4 * 3600;
constexpr uint32_t SLEEP_MIN_S = 5 * 60, SLEEP_MAX_S = 24 * 3600;

// Kept through deep sleep (RTC memory), lost when unplugged.
RTC_DATA_ATTR uint32_t wakes = 0;
RTC_DATA_ATTR uint32_t fails = 0;     // photos in a row that didn't reach the Pi
RTC_DATA_ATTR int8_t exposure = 0;    // -2..2, from the Pi's answer (config.yaml boiler_camera: exposure)
                                      // each step doubles (or halves) the exposure time
RTC_DATA_ATTR uint8_t apBssid[6];     // the access point last joined, to join it again faster
RTC_DATA_ATTR int32_t apChannel = 0;

WebServer web(80);
bool softJpeg = false;  // a camera that can't make JPEGs itself (not an OV2640): made here instead

// A photo as JPEG, in memory of its own (freed with free()).
struct Photo {
  uint8_t* buf = nullptr;
  size_t len = 0;
  camera_fb_t* fb = nullptr;
  void release() {
    if (fb) esp_camera_fb_return(fb);
    else free(buf);
    buf = nullptr;
    fb = nullptr;
  }
};

bool startCamera() {
  camera_config_t c = {};
  c.pin_pwdn = PWDN;
  c.pin_reset = RESET;
  c.pin_xclk = XCLK;
  c.pin_sccb_sda = SIOD;
  c.pin_sccb_scl = SIOC;
  c.pin_d7 = Y9;
  c.pin_d6 = Y8;
  c.pin_d5 = Y7;
  c.pin_d4 = Y6;
  c.pin_d3 = Y5;
  c.pin_d2 = Y4;
  c.pin_d1 = Y3;
  c.pin_d0 = Y2;
  c.pin_vsync = VSYNC;
  c.pin_href = HREF;
  c.pin_pclk = PCLK;
  c.xclk_freq_hz = 20000000;
  c.ledc_timer = LEDC_TIMER_0;
  c.ledc_channel = LEDC_CHANNEL_0;
  c.pixel_format = PIXFORMAT_JPEG;
  c.frame_size = FRAMESIZE_SVGA;  // 800x600: plenty for a few digits, 30-80 KB
  c.jpeg_quality = 12;
  c.fb_count = 1;
  c.fb_location = psramFound() ? CAMERA_FB_IN_PSRAM : CAMERA_FB_IN_DRAM;
  c.grab_mode = CAMERA_GRAB_LATEST;
  esp_err_t err = esp_camera_init(&c);
  if (err == ESP_ERR_NOT_SUPPORTED) {  // found a camera, but one without JPEG: raw pictures, made into JPEGs here
    esp_camera_deinit();
    softJpeg = true;
    c.pixel_format = PIXFORMAT_RGB565;
    c.frame_size = FRAMESIZE_VGA;
    c.xclk_freq_hz = 10000000;  // raw pictures are 4x the bytes: slower, or the ESP32 can't keep up
    c.fb_count = 2;
    err = esp_camera_init(&c);
    if (err == ESP_OK) {  // still dropping frames at 640x480? then 320x240
      camera_fb_t* fb = nullptr;
      for (int i = 0; i < 4 && !fb; i++) fb = esp_camera_fb_get();
      if (fb) esp_camera_fb_return(fb);
      else {
        Serial.println("camera: no picture at 640x480, trying 320x240");
        esp_camera_deinit();
        c.frame_size = FRAMESIZE_QVGA;
        err = esp_camera_init(&c);
      }
    }
  }
  if (err != ESP_OK) {
    Serial.printf("camera: didn't start (0x%x): is it the right board (env wrover or aithinker)?\n", err);
    return false;
  }
  sensor_t* s = esp_camera_sensor_get();
  Serial.printf("camera: sensor PID 0x%02x%s\n", s->id.PID, softJpeg ? " (no JPEG of its own)" : "");
  if (s->id.PID == GC0308) {
    // The loft is dark and the display small and bright: left to itself the camera turns its exposure
    // right up and the digits blur into a glow. So a fixed, short exposure (registers on page 0).
    s->set_reg(s, 0xfe, 0xff, 0x00);
    s->set_reg(s, 0xd2, 0x80, 0x00);  // automatic exposure off
    int e = constrain(0x60 << 2 >> (2 - exposure), 1, 0xfff);  // 0x60 at 0, 0x18 at -2, 0x180 at 2
    s->set_reg(s, 0x03, 0xff, e >> 8);
    s->set_reg(s, 0x04, 0xff, e & 0xff);
    s->set_reg(s, 0x14, 0x01, 0x00);  // its pictures came out mirrored
  } else {
    s->set_ae_level(s, exposure);
  }
  return true;
}

Photo takePhoto(int settle) {
  for (int i = 0; i < settle; i++) {
    camera_fb_t* fb = esp_camera_fb_get();
    if (fb) esp_camera_fb_return(fb);
    delay(60);
  }
  Photo p;
  camera_fb_t* fb = esp_camera_fb_get();
  if (!fb) return p;
  if (!softJpeg) {  // a copy: the camera has one buffer, and a burst keeps several photos
    p.buf = (uint8_t*)(psramFound() ? ps_malloc(fb->len) : malloc(fb->len));
    if (p.buf) memcpy(p.buf, fb->buf, fb->len), p.len = fb->len;
    esp_camera_fb_return(fb);
    return p;
  }
  if (!frame2jpg(fb, 85, &p.buf, &p.len)) p.buf = nullptr, p.len = 0;
  esp_camera_fb_return(fb);
  return p;
}

bool joinWifi() {
  WiFi.persistent(false);
  WiFi.mode(WIFI_STA);
  if (apChannel > 0) WiFi.begin(WIFI_SSID, WIFI_PASSWORD, apChannel, apBssid);
  else WiFi.begin(WIFI_SSID, WIFI_PASSWORD);
  uint32_t t0 = millis();
  while (WiFi.status() != WL_CONNECTED && millis() - t0 < WIFI_MS) delay(50);
  if (WiFi.status() != WL_CONNECTED && apChannel > 0) {  // the access point it knew has gone: look afresh
    apChannel = 0;
    WiFi.disconnect();
    WiFi.begin(WIFI_SSID, WIFI_PASSWORD);
    t0 = millis();
    while (WiFi.status() != WL_CONNECTED && millis() - t0 < WIFI_MS) delay(50);
  }
  if (WiFi.status() != WL_CONNECTED) {
    Serial.println("wifi: couldn't join");
    return false;
  }
  memcpy(apBssid, WiFi.BSSID(), 6);
  apChannel = WiFi.channel();
  Serial.printf("wifi: joined in %lu ms, %d dBm, %s\n", millis() - t0, WiFi.RSSI(), WiFi.localIP().toString().c_str());
  return true;
}

// Sends the photos (one after another in the body, their sizes in X-Sizes); returns the seconds the
// Pi says to sleep, or 0 if they couldn't be sent.
uint32_t send(Photo* photos, int n) {
  size_t total = 0;
  String sizes;
  for (int i = 0; i < n; i++) {
    total += photos[i].len;
    sizes += (i ? "," : "") + String(photos[i].len);
  }
  uint8_t* body = (uint8_t*)(psramFound() ? ps_malloc(total) : malloc(total));
  if (!body) return 0;
  size_t at = 0;
  for (int i = 0; i < n; i++) {
    memcpy(body + at, photos[i].buf, photos[i].len);
    at += photos[i].len;
  }
  HTTPClient http;
  http.setTimeout(20000);
  if (!http.begin(PHOTO_URL)) {
    free(body);
    return 0;
  }
  http.addHeader("Authorization", "Bearer " BOILERCAM_TOKEN);
  http.addHeader("Content-Type", "image/jpeg");
  http.addHeader("X-Sizes", sizes);
  http.addHeader("X-Rssi", String(WiFi.RSSI()));
  http.addHeader("X-Wakes", String(wakes));
  http.addHeader("X-Fails", String(fails));
  int code = http.POST(body, total);
  free(body);
  uint32_t sleep = 0;
  if (code == 200) {
    JsonDocument doc;
    if (!deserializeJson(doc, http.getString())) {
      sleep = doc["sleep"] | 0;
      exposure = constrain((int)(doc["exposure"] | 0), -2, 2);
    }
  }
  Serial.printf("pi: %d, sleep %lu s\n", code, (unsigned long)sleep);
  http.end();
  return sleep;
}

void aim() {
  Serial.println("aim: 10 minutes awake, http://boilercam.local/");
  MDNS.begin("boilercam");
  web.on("/", [] {
    web.send(200, "text/html",
             "<!doctype html><meta name=viewport content='width=device-width'><title>Boiler camera</title>"
             "<body style='margin:0;background:#000'><img id=p style='width:100%' src='/photo.jpg'>"
             "<script>const p=document.getElementById('p');p.onload=p.onerror=()=>setTimeout(()=>p.src='/photo.jpg?'+Date.now(),2000)</script>");
  });
  web.on("/photo.jpg", [] {
    Photo p = takePhoto(1);
    if (!p.buf) return web.send(503, "text/plain", "no photo");
    web.sendHeader("Cache-Control", "no-store");
    web.send_P(200, "image/jpeg", (const char*)p.buf, p.len);
    p.release();
  });
  // Reading and setting the camera's registers while aiming: /reg?r=d3 (read), /reg?r=d3&v=30 (set), hex
  web.on("/reg", [] {
    sensor_t* s = esp_camera_sensor_get();
    int r = strtol(web.arg("r").c_str(), nullptr, 16);
    if (web.hasArg("v")) s->set_reg(s, r, 0xff, strtol(web.arg("v").c_str(), nullptr, 16));
    web.send(200, "text/plain", String(s->get_reg(s, r, 0xff), HEX));
  });
  web.begin();
  ArduinoOTA.setHostname("boilercam");
  ArduinoOTA.setPassword(OTA_PASSWORD);
  ArduinoOTA.begin();
  uint32_t t0 = millis();
  while (millis() - t0 < AIM_MS) {
    web.handleClient();
    ArduinoOTA.handle();
    delay(2);
  }
  web.stop();
}

void sleepFor(uint32_t s) {
  s = constrain(s, SLEEP_MIN_S, SLEEP_MAX_S);
  Serial.printf("sleep: %lu s (%.1f h)\n", (unsigned long)s, s / 3600.0);
  Serial.flush();
  esp_camera_deinit();
  WiFi.disconnect(true);
  WiFi.mode(WIFI_OFF);
  esp_sleep_enable_timer_wakeup((uint64_t)s * 1000000ULL);
  esp_deep_sleep_start();
}

uint32_t retryAfter() {
  fails++;
  uint32_t s = RETRY_S << min<uint32_t>(fails - 1, 4);
  return min(s, RETRY_MAX_S);
}

}  // namespace

void setup() {
  Serial.begin(115200);
  bool pluggedIn = esp_sleep_get_wakeup_cause() != ESP_SLEEP_WAKEUP_TIMER;
  wakes++;
  Serial.printf("\nboiler camera: wake %lu%s, %lu failed before\n", (unsigned long)wakes, pluggedIn ? " (plugged in)" : "", (unsigned long)fails);
  if (!startCamera()) sleepFor(retryAfter());
  if (!joinWifi()) sleepFor(retryAfter());
  if (pluggedIn) aim();
  Photo photos[BURST];
  int n = 0;
  for (int i = 0; i < BURST; i++) {
    if (i) delay(BURST_GAP_MS);
    Photo p = takePhoto(i ? 1 : SETTLE_FRAMES);
    if (p.buf) photos[n++] = p;
  }
  if (!n) {
    Serial.println("camera: no photo");
    sleepFor(retryAfter());
  }
  Serial.printf("photos: %d\n", n);
  uint32_t s = send(photos, n);
  for (int i = 0; i < n; i++) photos[i].release();
  if (s) {
    fails = 0;
    sleepFor(s);
  }
  sleepFor(retryAfter());
}

void loop() {}
