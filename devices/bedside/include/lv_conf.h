// LVGL 8.3 settings for the bedside display: only what differs from LVGL's defaults.
#if 1
#ifndef LV_CONF_H
#define LV_CONF_H

#define LV_COLOR_DEPTH 16
#define LV_COLOR_16_SWAP 0  // TFT_eSPI swaps the bytes as it sends them

#define LV_MEM_CUSTOM 0
#define LV_MEM_SIZE (48U * 1024U)

#define LV_TICK_CUSTOM 1
#define LV_TICK_CUSTOM_INCLUDE "Arduino.h"
#define LV_TICK_CUSTOM_SYS_TIME_EXPR (millis())

#define LV_DPI_DEF 130
#define LV_USE_LOG 0

// All its text is in the IBM PC's DOS fonts (src/dos_*.c, made by tools/make_icons.py), so none
// of LVGL's own (Montserrat is on by default at 14: off, to save the room).
#define LV_FONT_MONTSERRAT_14 0
#define LV_FONT_CUSTOM_DECLARE LV_FONT_DECLARE(dos_16)
#define LV_FONT_DEFAULT &dos_16

#define LV_THEME_DEFAULT_DARK 1

#endif
#endif
