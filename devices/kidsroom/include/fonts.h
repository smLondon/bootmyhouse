// Made by tools/make_fonts.py: don't edit.
#pragma once
#include <lvgl.h>

LV_FONT_DECLARE(font_22);
LV_FONT_DECLARE(font_30);
LV_FONT_DECLARE(font_44);
LV_FONT_DECLARE(icons_80);
LV_FONT_DECLARE(clock_76);

struct IconName { const char *name; const char *glyph; };
static const IconName ICONS[] = {
  {"sun", "\xEF\x86\x85"},
  {"moon", "\xEF\x86\x86"},
  {"star", "\xEF\x80\x85"},
  {"cloud", "\xEF\x83\x82"},
  {"cloud_sun", "\xEF\x9B\x84"},
  {"cloud_moon", "\xEF\x9B\x83"},
  {"rain", "\xEF\x9C\xBD"},
  {"snow", "\xEF\x8B\x9C"},
  {"storm", "\xEF\x9D\xAC"},
  {"fog", "\xEF\x9D\x9F"},
  {"umbrella", "\xEF\x83\xA9"},
  {"mitten", "\xEF\x9E\xB5"},
  {"coat", "\xEE\x82\x85"},
  {"shirt", "\xEF\x95\x93"},
  {"football", "\xEF\x87\xA3"},
  {"swim", "\xEF\x97\x84"},
  {"book", "\xEF\x80\xAD"},
  {"water", "\xEE\x93\x85"},
  {"apple", "\xEF\x97\x91"},
  {"pencil", "\xEF\x8C\x83"},
  {"music", "\xEF\x80\x81"},
  {"palette", "\xEF\x94\xBF"},
  {"coins", "\xEF\x94\x9E"},
  {"bus", "\xEF\x88\x87"},
  {"gift", "\xEF\x81\xAB"},
  {"cake", "\xEF\x87\xBD"},
  {"beach", "\xEF\x97\x8A"},
  {"mosque", "\xEF\x99\xB8"},
  {"heart", "\xEF\x80\x84"},
  {"run", "\xEF\x9C\x8C"},
  {"bag", "\xEF\x8A\x90"},
  {"masks", "\xEF\x98\xB0"},
  {"school", "\xEF\x95\x89"},
  {"bed", "\xEF\x88\xB6"},
  {"check", "\xEF\x80\x8C"},
  {"wifi", "\xEF\x87\xAB"},
  {"warn", "\xEF\x81\xB1"},
  {"smile", "\xEF\x84\x98"},
  {"dot", "\xEF\x84\x91"},
};

#define I_SUN "\xEF\x86\x85"
#define I_MOON "\xEF\x86\x86"
#define I_STAR "\xEF\x80\x85"
#define I_CLOUD "\xEF\x83\x82"
#define I_CLOUD_SUN "\xEF\x9B\x84"
#define I_CLOUD_MOON "\xEF\x9B\x83"
#define I_RAIN "\xEF\x9C\xBD"
#define I_SNOW "\xEF\x8B\x9C"
#define I_STORM "\xEF\x9D\xAC"
#define I_FOG "\xEF\x9D\x9F"
#define I_UMBRELLA "\xEF\x83\xA9"
#define I_MITTEN "\xEF\x9E\xB5"
#define I_COAT "\xEE\x82\x85"
#define I_SHIRT "\xEF\x95\x93"
#define I_FOOTBALL "\xEF\x87\xA3"
#define I_SWIM "\xEF\x97\x84"
#define I_BOOK "\xEF\x80\xAD"
#define I_WATER "\xEE\x93\x85"
#define I_APPLE "\xEF\x97\x91"
#define I_PENCIL "\xEF\x8C\x83"
#define I_MUSIC "\xEF\x80\x81"
#define I_PALETTE "\xEF\x94\xBF"
#define I_COINS "\xEF\x94\x9E"
#define I_BUS "\xEF\x88\x87"
#define I_GIFT "\xEF\x81\xAB"
#define I_CAKE "\xEF\x87\xBD"
#define I_BEACH "\xEF\x97\x8A"
#define I_MOSQUE "\xEF\x99\xB8"
#define I_HEART "\xEF\x80\x84"
#define I_RUN "\xEF\x9C\x8C"
#define I_BAG "\xEF\x8A\x90"
#define I_MASKS "\xEF\x98\xB0"
#define I_SCHOOL "\xEF\x95\x89"
#define I_BED "\xEF\x88\xB6"
#define I_CHECK "\xEF\x80\x8C"
#define I_WIFI "\xEF\x87\xAB"
#define I_WARN "\xEF\x81\xB1"
#define I_SMILE "\xEF\x84\x98"
#define I_DOT "\xEF\x84\x91"
