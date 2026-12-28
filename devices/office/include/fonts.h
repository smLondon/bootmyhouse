// Made by tools/make_fonts.py: don't edit.
#pragma once
#include <lvgl.h>

LV_FONT_DECLARE(font_16);
LV_FONT_DECLARE(font_20);
LV_FONT_DECLARE(font_28);
LV_FONT_DECLARE(icons_40);
LV_FONT_DECLARE(clock_84);
LV_FONT_DECLARE(big_44);

struct IconName { const char *name; const char *glyph; };
static const IconName ICONS[] = {
  {"sun", "\xEF\x86\x85"},
  {"moon", "\xEF\x86\x86"},
  {"cloud", "\xEF\x83\x82"},
  {"cloud_sun", "\xEF\x9B\x84"},
  {"cloud_moon", "\xEF\x9B\x83"},
  {"rain", "\xEF\x9C\xBD"},
  {"snow", "\xEF\x8B\x9C"},
  {"storm", "\xEF\x9D\xAC"},
  {"fog", "\xEF\x9D\x9F"},
  {"umbrella", "\xEF\x83\xA9"},
  {"bulb", "\xEF\x83\xAB"},
  {"strip", "\xEE\x8B\x8A"},
  {"tv", "\xEF\x89\xAC"},
  {"power", "\xEF\x80\x91"},
  {"leave", "\xEF\x8B\xB5"},
  {"temp", "\xEF\x8B\x89"},
  {"drop", "\xEF\x81\x83"},
  {"bell", "\xEF\x83\xB3"},
  {"music", "\xEF\x80\x81"},
  {"mosque", "\xEF\x99\xB8"},
  {"calendar", "\xEF\x84\xB3"},
  {"clock", "\xEF\x80\x97"},
  {"wifi", "\xEF\x87\xAB"},
  {"warn", "\xEF\x81\xB1"},
  {"house", "\xEF\x80\x95"},
  {"check", "\xEF\x80\x8C"},
  {"user", "\xEF\x80\x87"},
  {"soap", "\xEE\x81\xAE"},
  {"shirt", "\xEF\x95\x93"},
  {"fire", "\xEF\x81\xAD"},
  {"battery", "\xEF\x89\x80"},
  {"sensor", "\xEF\x8B\x9B"},
  {"info", "\xEF\x81\x9A"},
  {"dot", "\xEF\x84\x91"},
  {"xmark", "\xEF\x80\x8D"},
  {"plus", "\xEF\x81\xA7"},
  {"minus", "\xEF\x81\xA8"},
  {"play", "\xEF\x81\x8B"},
  {"pause", "\xEF\x81\x8C"},
  {"reset", "\xEF\x8B\xAA"},
  {"car", "\xEF\x86\xB9"},
  {"walk", "\xEF\x95\x94"},
  {"hourglass", "\xEF\x89\x94"},
};

#define I_SUN "\xEF\x86\x85"
#define I_MOON "\xEF\x86\x86"
#define I_CLOUD "\xEF\x83\x82"
#define I_CLOUD_SUN "\xEF\x9B\x84"
#define I_CLOUD_MOON "\xEF\x9B\x83"
#define I_RAIN "\xEF\x9C\xBD"
#define I_SNOW "\xEF\x8B\x9C"
#define I_STORM "\xEF\x9D\xAC"
#define I_FOG "\xEF\x9D\x9F"
#define I_UMBRELLA "\xEF\x83\xA9"
#define I_BULB "\xEF\x83\xAB"
#define I_STRIP "\xEE\x8B\x8A"
#define I_TV "\xEF\x89\xAC"
#define I_POWER "\xEF\x80\x91"
#define I_LEAVE "\xEF\x8B\xB5"
#define I_TEMP "\xEF\x8B\x89"
#define I_DROP "\xEF\x81\x83"
#define I_BELL "\xEF\x83\xB3"
#define I_MUSIC "\xEF\x80\x81"
#define I_MOSQUE "\xEF\x99\xB8"
#define I_CALENDAR "\xEF\x84\xB3"
#define I_CLOCK "\xEF\x80\x97"
#define I_WIFI "\xEF\x87\xAB"
#define I_WARN "\xEF\x81\xB1"
#define I_HOUSE "\xEF\x80\x95"
#define I_CHECK "\xEF\x80\x8C"
#define I_USER "\xEF\x80\x87"
#define I_SOAP "\xEE\x81\xAE"
#define I_SHIRT "\xEF\x95\x93"
#define I_FIRE "\xEF\x81\xAD"
#define I_BATTERY "\xEF\x89\x80"
#define I_SENSOR "\xEF\x8B\x9B"
#define I_INFO "\xEF\x81\x9A"
#define I_DOT "\xEF\x84\x91"
#define I_XMARK "\xEF\x80\x8D"
#define I_PLUS "\xEF\x81\xA7"
#define I_MINUS "\xEF\x81\xA8"
#define I_PLAY "\xEF\x81\x8B"
#define I_PAUSE "\xEF\x81\x8C"
#define I_RESET "\xEF\x8B\xAA"
#define I_CAR "\xEF\x86\xB9"
#define I_WALK "\xEF\x95\x94"
#define I_HOURGLASS "\xEF\x89\x94"
