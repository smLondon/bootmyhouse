// A Bluetooth listener for a room without a display (any ESP32 board on a USB charger).
//
// It hears the family's phones (and anything else broadcasting nearby) and tells the Pi every
// five seconds how strongly (devices/common/ble_listen.h); the Pi works out who's in which room
// (backend/providers/ble.py). It calls itself listener-<the end of its MAC address>; which room
// it's in is set on the Pi. The board's LED blinks once per report sent, so you can see it's working.
//
// http://listener-xxxxxx.local/ble?key=<OTA_PASSWORD> says how it's doing.

#include <Arduino.h>
#include <ArduinoJson.h>
#include <ArduinoOTA.h>
#include <HTTPClient.h>
#include <WebServer.h>
#include <WiFi.h>

#include "ble_listen.h"

#if __has_include("secrets.h")
#include "secrets.h"
#else
#error "Copy include/secrets.example.h to include/secrets.h and fill it in"
#endif

#ifndef LED_BUILTIN
#define LED_BUILTIN 2
#endif

static const int REJOIN_AFTER_S = 30, RESTART_AFTER_S = 300;

char name[24];
WebServer web(80);
bool online = false;
uint32_t offlineSince = 0, lastReports = 0;

void setup() {
  Serial.begin(115200);
  pinMode(LED_BUILTIN, OUTPUT);
  uint8_t mac[6];
  WiFi.macAddress(mac);
  snprintf(name, sizeof name, "listener-%02x%02x%02x", mac[3], mac[4], mac[5]);
  Serial.printf("\n%s\n", name);

  WiFi.mode(WIFI_STA);
  WiFi.setHostname(name);
  WiFi.setAutoReconnect(true);
  WiFi.setSleep(true);  // Bluetooth shares the radio, which needs the Wi-Fi's power saving on
  WiFi.setScanMethod(WIFI_ALL_CHANNEL_SCAN);  // the Decos share one name: join the strongest
  WiFi.setSortMethod(WIFI_CONNECT_AP_BY_SIGNAL);
  WiFi.begin(WIFI_SSID, WIFI_PASSWORD);
  bleListen::begin();
}

void loop() {
  uint32_t now = millis();
  if (WiFi.status() == WL_CONNECTED) {
    offlineSince = 0;
    if (!online) {
      online = true;
      ArduinoOTA.setHostname(name);
      ArduinoOTA.setPassword(OTA_PASSWORD);
      ArduinoOTA.begin();
      web.on("/ble", []() {
        if (web.arg("key") != OTA_PASSWORD) return web.send(403, "text/plain", "?key= (OTA_PASSWORD)");
        web.send(200, "text/plain", String(name) + "\nwifi: " + WiFi.RSSI() + " dBm " + WiFi.BSSIDstr() + "\nup: " + millis() / 60000 +
                                         " min\nfree heap: " + ESP.getFreeHeap() + "\n" + bleListen::info());
      });
      web.begin();
      Serial.printf("Wi-Fi: %s\n", WiFi.localIP().toString().c_str());
    }
    ArduinoOTA.handle();
    web.handleClient();
    bleListen::tick(DASHBOARD_URL, LISTENER_TOKEN, name);
    if (bleListen::reports != lastReports) {  // a blink per report
      lastReports = bleListen::reports;
      digitalWrite(LED_BUILTIN, HIGH);
      delay(30);
      digitalWrite(LED_BUILTIN, LOW);
    }
  } else {
    if (!offlineSince) offlineSince = now ? now : 1;
    uint32_t off = (now - offlineSince) / 1000;
    if (off >= RESTART_AFTER_S) ESP.restart();
    static uint32_t lastRejoin = 0;
    if (off >= REJOIN_AFTER_S && now - lastRejoin > REJOIN_AFTER_S * 1000UL) {
      lastRejoin = now;
      WiFi.disconnect();
      WiFi.begin(WIFI_SSID, WIFI_PASSWORD);
    }
  }
  delay(10);
}
