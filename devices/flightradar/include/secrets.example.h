// Copy this file to secrets.h (which is never put in git) and fill it in.
#pragma once

#define WIFI_SSID "your Wi-Fi name"
#define WIFI_PASSWORD "your Wi-Fi password"

// The dashboard Pi, and the key the girls' room display uses: KIDSROOM_TOKEN in the Pi's .env
#define DASHBOARD_URL "http://192.168.1.50"
#define KIDSROOM_TOKEN "paste KIDSROOM_TOKEN here"

// For updates over Wi-Fi (pio run -e ota -t upload): any password you like
#define OTA_PASSWORD "choose one"
