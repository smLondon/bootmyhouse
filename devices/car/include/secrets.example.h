// Copy this file to secrets.h (which is never put in git) and fill it in.
#pragma once

// Up to three Wi-Fi networks: it joins whichever it can see (the strongest if more than one).
// Leave a hotspot's name "" if there's no second one.
#define HOME_WIFI_SSID "home Wi-Fi name"
#define HOME_WIFI_PASSWORD "home Wi-Fi password"
#define HOTSPOT1_SSID "first phone's hotspot name"
#define HOTSPOT1_PASSWORD "its password"
#define HOTSPOT2_SSID ""
#define HOTSPOT2_PASSWORD ""

// At home it asks the Pi directly; anywhere else, over the internet through Tailscale Funnel.
#define HOME_URL "http://192.168.1.50/api/car"
#define AWAY_URL "https://your-pi.your-tailnet.ts.net:8443/car"

// The car display's own key: CAR_TOKEN in the Pi's .env
#define CAR_TOKEN "paste CAR_TOKEN here"

// For updates over Wi-Fi at home (pio run -e ota -t upload): any password you like
#define OTA_PASSWORD "choose one"
