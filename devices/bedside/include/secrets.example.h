// Copy to secrets.h (not in git) and fill in.
#pragma once

#define WIFI_SSID "your Wi-Fi name"
#define WIFI_PASSWORD "your Wi-Fi password"

// The dashboard Pi, and the device's key: BEDSIDE_TOKEN in the Pi's .env
#define DASHBOARD_URL "http://192.168.1.50"
#define BEDSIDE_TOKEN "paste BEDSIDE_TOKEN here"

// For updates over Wi-Fi (pio run -e cyd-ota -t upload): any password you like
#define OTA_PASSWORD "choose one"
