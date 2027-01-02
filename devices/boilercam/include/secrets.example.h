// Copy this file to secrets.h (which is never put in git) and fill it in.
#pragma once

#define WIFI_SSID "home Wi-Fi name"
#define WIFI_PASSWORD "home Wi-Fi password"

// Where it sends its photos: the Pi, on the home network
#define PHOTO_URL "http://192.168.1.x/api/boilercam"

// Its own key: BOILERCAM_TOKEN in the Pi's .env
#define BOILERCAM_TOKEN "paste BOILERCAM_TOKEN here"

// For updates over Wi-Fi in the 10 minutes after it's plugged in: any password you like
#define OTA_PASSWORD "choose one"
