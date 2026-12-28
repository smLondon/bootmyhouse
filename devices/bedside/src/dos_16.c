// Made by tools/make_icons.py from VileR's Oldschool PC Font Pack (CC BY-SA 4.0): don't edit.
/*******************************************************************************
 * Size: 16 px
 * Bpp: 1
 * Opts: --font "<oldschool-pc-fonts>/ttf - Px (pixel outline)/PxPlus_IBM_VGA_8x16.ttf" -r 0x20-0x7E -r 0xB0 -r 0x2500-0x257F -r 0x2580-0x259F --size 16 --bpp 1 --format lvgl --no-compress --lv-include lvgl.h -o devices/bedside/src/dos_16.c
 ******************************************************************************/

#ifdef LV_LVGL_H_INCLUDE_SIMPLE
#include "lvgl.h"
#else
#include "lvgl.h"
#endif

#ifndef DOS_16
#define DOS_16 1
#endif

#if DOS_16

/*-----------------
 *    BITMAPS
 *----------------*/

/*Store the image of the glyphs*/
static LV_ATTRIBUTE_LARGE_CONST const uint8_t glyph_bitmap[] = {
    /* U+0020 " " */
    0x0,

    /* U+0021 "!" */
    0x6f, 0xff, 0x66, 0x60, 0x66,

    /* U+0022 "\"" */
    0xcf, 0x3c, 0xd2,

    /* U+0023 "#" */
    0x6c, 0xdb, 0xfb, 0x66, 0xcd, 0xbf, 0xb6, 0x6c,

    /* U+0024 "$" */
    0x18, 0x31, 0xf6, 0x3c, 0x38, 0x1f, 0x3, 0x7,
    0xf, 0x1b, 0xe1, 0x83, 0x0,

    /* U+0025 "%" */
    0xc3, 0x8c, 0x30, 0xc3, 0xc, 0x31, 0xc3,

    /* U+0026 "&" */
    0x38, 0xd9, 0xb1, 0xc7, 0x7b, 0xb3, 0x66, 0xcc,
    0xec,

    /* U+0027 "'" */
    0x6d, 0xe0,

    /* U+0028 "(" */
    0x36, 0xcc, 0xcc, 0xcc, 0x63,

    /* U+0029 ")" */
    0xc6, 0x33, 0x33, 0x33, 0x6c,

    /* U+002A "*" */
    0x66, 0x3c, 0xff, 0x3c, 0x66,

    /* U+002B "+" */
    0x30, 0xcf, 0xcc, 0x30,

    /* U+002C "," */
    0x6d, 0xe0,

    /* U+002D "-" */
    0xfe,

    /* U+002E "." */
    0xf0,

    /* U+002F "/" */
    0x2, 0xc, 0x30, 0xc3, 0xc, 0x30, 0x40,

    /* U+0030 "0" */
    0x38, 0xdb, 0x1e, 0x3d, 0x7a, 0xf1, 0xe3, 0x6c,
    0x70,

    /* U+0031 "1" */
    0x31, 0xcf, 0xc, 0x30, 0xc3, 0xc, 0x33, 0xf0,

    /* U+0032 "2" */
    0x7d, 0x8c, 0x18, 0x61, 0x86, 0x18, 0x60, 0xc7,
    0xfc,

    /* U+0033 "3" */
    0x7d, 0x8c, 0x18, 0x33, 0xc0, 0xc1, 0x83, 0xc6,
    0xf8,

    /* U+0034 "4" */
    0xc, 0x38, 0xf3, 0x6c, 0xdf, 0xc3, 0x6, 0xc,
    0x3c,

    /* U+0035 "5" */
    0xff, 0x83, 0x6, 0xf, 0xc0, 0xc1, 0x83, 0xc6,
    0xf8,

    /* U+0036 "6" */
    0x38, 0xc3, 0x6, 0xf, 0xd8, 0xf1, 0xe3, 0xc6,
    0xf8,

    /* U+0037 "7" */
    0xff, 0x8c, 0x18, 0x30, 0xc3, 0xc, 0x18, 0x30,
    0x60,

    /* U+0038 "8" */
    0x7d, 0x8f, 0x1e, 0x37, 0xd8, 0xf1, 0xe3, 0xc6,
    0xf8,

    /* U+0039 "9" */
    0x7d, 0x8f, 0x1e, 0x37, 0xe0, 0xc1, 0x83, 0xc,
    0xf0,

    /* U+003A ":" */
    0xf0, 0x3c,

    /* U+003B ";" */
    0x6c, 0x0, 0xde,

    /* U+003C "<" */
    0xc, 0x63, 0x18, 0xc1, 0x83, 0x6, 0xc,

    /* U+003D "=" */
    0xfc, 0x0, 0x3f,

    /* U+003E ">" */
    0xc1, 0x83, 0x6, 0xc, 0x63, 0x18, 0xc0,

    /* U+003F "?" */
    0x7d, 0x8f, 0x18, 0x61, 0x83, 0x6, 0x0, 0x18,
    0x30,

    /* U+0040 "@" */
    0x7d, 0x8f, 0x1e, 0xfd, 0xfb, 0xf7, 0x60, 0x7c,

    /* U+0041 "A" */
    0x10, 0x71, 0xb6, 0x3c, 0x7f, 0xf1, 0xe3, 0xc7,
    0x8c,

    /* U+0042 "B" */
    0xfc, 0xcd, 0x9b, 0x37, 0xcc, 0xd9, 0xb3, 0x67,
    0xf8,

    /* U+0043 "C" */
    0x3c, 0xcf, 0xe, 0xc, 0x18, 0x30, 0x61, 0x66,
    0x78,

    /* U+0044 "D" */
    0xf8, 0xd9, 0x9b, 0x36, 0x6c, 0xd9, 0xb3, 0x6d,
    0xf0,

    /* U+0045 "E" */
    0xfe, 0xcd, 0x8b, 0x47, 0x8d, 0x18, 0x31, 0x67,
    0xfc,

    /* U+0046 "F" */
    0xfe, 0xcd, 0x8b, 0x47, 0x8d, 0x18, 0x30, 0x61,
    0xe0,

    /* U+0047 "G" */
    0x3c, 0xcf, 0xe, 0xc, 0x1b, 0xf1, 0xe3, 0x66,
    0x74,

    /* U+0048 "H" */
    0xc7, 0x8f, 0x1e, 0x3f, 0xf8, 0xf1, 0xe3, 0xc7,
    0x8c,

    /* U+0049 "I" */
    0xf6, 0x66, 0x66, 0x66, 0x6f,

    /* U+004A "J" */
    0x1e, 0x18, 0x30, 0x60, 0xc1, 0xb3, 0x66, 0xcc,
    0xf0,

    /* U+004B "K" */
    0xe6, 0xcd, 0x9b, 0x67, 0x8f, 0x1b, 0x33, 0x67,
    0xcc,

    /* U+004C "L" */
    0xf0, 0xc1, 0x83, 0x6, 0xc, 0x18, 0x31, 0x67,
    0xfc,

    /* U+004D "M" */
    0xc7, 0xdf, 0xff, 0xfd, 0x78, 0xf1, 0xe3, 0xc7,
    0x8c,

    /* U+004E "N" */
    0xc7, 0xcf, 0xdf, 0xfd, 0xf9, 0xf1, 0xe3, 0xc7,
    0x8c,

    /* U+004F "O" */
    0x7d, 0x8f, 0x1e, 0x3c, 0x78, 0xf1, 0xe3, 0xc6,
    0xf8,

    /* U+0050 "P" */
    0xfc, 0xcd, 0x9b, 0x37, 0xcc, 0x18, 0x30, 0x61,
    0xe0,

    /* U+0051 "Q" */
    0x7d, 0x8f, 0x1e, 0x3c, 0x78, 0xf1, 0xeb, 0xde,
    0xf8, 0x30, 0x70,

    /* U+0052 "R" */
    0xfc, 0xcd, 0x9b, 0x37, 0xcd, 0x99, 0xb3, 0x67,
    0xcc,

    /* U+0053 "S" */
    0x7d, 0x8f, 0x1b, 0x3, 0x81, 0x81, 0xe3, 0xc6,
    0xf8,

    /* U+0054 "T" */
    0xff, 0xfb, 0x4c, 0x30, 0xc3, 0xc, 0x31, 0xe0,

    /* U+0055 "U" */
    0xc7, 0x8f, 0x1e, 0x3c, 0x78, 0xf1, 0xe3, 0xc6,
    0xf8,

    /* U+0056 "V" */
    0xc7, 0x8f, 0x1e, 0x3c, 0x78, 0xf1, 0xb6, 0x38,
    0x20,

    /* U+0057 "W" */
    0xc7, 0x8f, 0x1e, 0x3d, 0x7a, 0xf5, 0xff, 0xee,
    0xd8,

    /* U+0058 "X" */
    0xc7, 0x8d, 0xb3, 0xe3, 0x87, 0x1f, 0x36, 0xc7,
    0x8c,

    /* U+0059 "Y" */
    0xcf, 0x3c, 0xf3, 0x78, 0xc3, 0xc, 0x31, 0xe0,

    /* U+005A "Z" */
    0xff, 0x8e, 0x18, 0x61, 0x86, 0x18, 0x61, 0xc7,
    0xfc,

    /* U+005B "[" */
    0xfc, 0xcc, 0xcc, 0xcc, 0xcf,

    /* U+005C "\\" */
    0x81, 0x83, 0x83, 0x83, 0x83, 0x83, 0x83, 0x2,

    /* U+005D "]" */
    0xf3, 0x33, 0x33, 0x33, 0x3f,

    /* U+005E "^" */
    0x10, 0x71, 0xb6, 0x30,

    /* U+005F "_" */
    0xff,

    /* U+0060 "`" */
    0xd9, 0x80,

    /* U+0061 "a" */
    0x78, 0x19, 0xf6, 0x6c, 0xd9, 0x9d, 0x80,

    /* U+0062 "b" */
    0xe0, 0xc1, 0x83, 0xc6, 0xcc, 0xd9, 0xb3, 0x66,
    0xf8,

    /* U+0063 "c" */
    0x7d, 0x8f, 0x6, 0xc, 0x18, 0xdf, 0x0,

    /* U+0064 "d" */
    0x1c, 0x18, 0x31, 0xe6, 0xd9, 0xb3, 0x66, 0xcc,
    0xec,

    /* U+0065 "e" */
    0x7d, 0x8f, 0xfe, 0xc, 0x18, 0xdf, 0x0,

    /* U+0066 "f" */
    0x39, 0xb6, 0x58, 0xf1, 0x86, 0x18, 0x63, 0xc0,

    /* U+0067 "g" */
    0x77, 0x9b, 0x36, 0x6c, 0xd9, 0x9f, 0x6, 0xcc,
    0xf0,

    /* U+0068 "h" */
    0xe0, 0xc1, 0x83, 0x67, 0x6c, 0xd9, 0xb3, 0x67,
    0xcc,

    /* U+0069 "i" */
    0x66, 0xe, 0x66, 0x66, 0x6f,

    /* U+006A "j" */
    0xc, 0x30, 0x7, 0xc, 0x30, 0xc3, 0xc, 0x3c,
    0xf3, 0x78,

    /* U+006B "k" */
    0xe0, 0xc1, 0x83, 0x36, 0xcf, 0x1e, 0x36, 0x67,
    0xcc,

    /* U+006C "l" */
    0xe6, 0x66, 0x66, 0x66, 0x6f,

    /* U+006D "m" */
    0xed, 0xff, 0x5e, 0xbd, 0x7a, 0xf1, 0x80,

    /* U+006E "n" */
    0xdc, 0xcd, 0x9b, 0x36, 0x6c, 0xd9, 0x80,

    /* U+006F "o" */
    0x7d, 0x8f, 0x1e, 0x3c, 0x78, 0xdf, 0x0,

    /* U+0070 "p" */
    0xdc, 0xcd, 0x9b, 0x36, 0x6c, 0xdf, 0x30, 0x61,
    0xe0,

    /* U+0071 "q" */
    0x77, 0x9b, 0x36, 0x6c, 0xd9, 0x9f, 0x6, 0xc,
    0x3c,

    /* U+0072 "r" */
    0xdc, 0xed, 0x9b, 0x6, 0xc, 0x3c, 0x0,

    /* U+0073 "s" */
    0x7d, 0x8d, 0x81, 0xc0, 0xd8, 0xdf, 0x0,

    /* U+0074 "t" */
    0x10, 0x60, 0xc7, 0xe3, 0x6, 0xc, 0x18, 0x36,
    0x38,

    /* U+0075 "u" */
    0xcd, 0x9b, 0x36, 0x6c, 0xd9, 0x9d, 0x80,

    /* U+0076 "v" */
    0xcf, 0x3c, 0xf3, 0xcd, 0xe3, 0x0,

    /* U+0077 "w" */
    0xc7, 0x8f, 0x5e, 0xbd, 0x7f, 0xdb, 0x0,

    /* U+0078 "x" */
    0xc6, 0xd8, 0xe1, 0xc3, 0x8d, 0xb1, 0x80,

    /* U+0079 "y" */
    0xc7, 0x8f, 0x1e, 0x3c, 0x78, 0xdf, 0x83, 0xd,
    0xf0,

    /* U+007A "z" */
    0xff, 0x98, 0x61, 0x86, 0x18, 0xff, 0x80,

    /* U+007B "{" */
    0x1c, 0xc3, 0xc, 0xe0, 0xc3, 0xc, 0x30, 0x70,

    /* U+007C "|" */
    0xff, 0x3f, 0xf0,

    /* U+007D "}" */
    0xe0, 0xc3, 0xc, 0x1c, 0xc3, 0xc, 0x33, 0x80,

    /* U+007E "~" */
    0x77, 0xb8,

    /* U+00B0 "°" */
    0x76, 0xf6, 0xe0,

    /* U+2500 "─" */
    0xff,

    /* U+2502 "│" */
    0xff, 0xff, 0xff, 0xff,

    /* U+250C "┌" */
    0xfe, 0x31, 0x8c, 0x63, 0x18, 0xc0,

    /* U+2510 "┐" */
    0xf8, 0xc6, 0x31, 0x8c, 0x63, 0x18,

    /* U+2514 "└" */
    0xc6, 0x31, 0x8c, 0x63, 0x1f,

    /* U+2518 "┘" */
    0x18, 0xc6, 0x31, 0x8c, 0x7f,

    /* U+251C "├" */
    0xc6, 0x31, 0x8c, 0x63, 0x1f, 0xc6, 0x31, 0x8c,
    0x63, 0x18,

    /* U+2524 "┤" */
    0x18, 0xc6, 0x31, 0x8c, 0x7f, 0x18, 0xc6, 0x31,
    0x8c, 0x63,

    /* U+252C "┬" */
    0xff, 0x18, 0x18, 0x18, 0x18, 0x18, 0x18, 0x18,
    0x18,

    /* U+2534 "┴" */
    0x18, 0x18, 0x18, 0x18, 0x18, 0x18, 0x18, 0xff,

    /* U+253C "┼" */
    0x18, 0x18, 0x18, 0x18, 0x18, 0x18, 0x18, 0xff,
    0x18, 0x18, 0x18, 0x18, 0x18, 0x18, 0x18, 0x18,

    /* U+2550 "═" */
    0xff, 0x0, 0xff,

    /* U+2551 "║" */
    0xde, 0xf7, 0xbd, 0xef, 0x7b, 0xde, 0xf7, 0xbd,
    0xef, 0x7b,

    /* U+2552 "╒" */
    0xfe, 0x3f, 0x8c, 0x63, 0x18, 0xc6, 0x30,

    /* U+2553 "╓" */
    0xff, 0x6d, 0xb6, 0xdb, 0x6d, 0xb6, 0xd8,

    /* U+2554 "╔" */
    0xff, 0xd, 0xf6, 0xdb, 0x6d, 0xb6, 0xdb, 0x6d,
    0x80,

    /* U+2555 "╕" */
    0xf8, 0xfe, 0x31, 0x8c, 0x63, 0x18, 0xc6,

    /* U+2556 "╖" */
    0xfe, 0x6c, 0xd9, 0xb3, 0x66, 0xcd, 0x9b, 0x36,

    /* U+2557 "╗" */
    0xfe, 0xf, 0xd9, 0xb3, 0x66, 0xcd, 0x9b, 0x36,
    0x6c, 0xd8,

    /* U+2558 "╘" */
    0xc6, 0x31, 0x8c, 0x7f, 0x1f,

    /* U+2559 "╙" */
    0xdb, 0x6d, 0xb6, 0xdb, 0x6d, 0xbf,

    /* U+255A "╚" */
    0xdb, 0x6d, 0xb6, 0xdb, 0x7c, 0x3f,

    /* U+255B "╛" */
    0x18, 0xc6, 0x31, 0xfc, 0x7f,

    /* U+255C "╜" */
    0x36, 0x6c, 0xd9, 0xb3, 0x66, 0xcd, 0xff,

    /* U+255D "╝" */
    0x36, 0x6c, 0xd9, 0xb3, 0x7e, 0xc1, 0xff,

    /* U+255E "╞" */
    0xc6, 0x31, 0x8c, 0x7f, 0x1f, 0xc6, 0x31, 0x8c,
    0x63, 0x18,

    /* U+255F "╟" */
    0xdb, 0x6d, 0xb6, 0xdb, 0x6d, 0xb7, 0xdb, 0x6d,
    0xb6, 0xdb, 0x6d, 0xb6,

    /* U+2560 "╠" */
    0xdb, 0x6d, 0xb6, 0xdb, 0x7c, 0x37, 0xdb, 0x6d,
    0xb6, 0xdb, 0x6d, 0xb6,

    /* U+2561 "╡" */
    0x18, 0xc6, 0x31, 0xfc, 0x7f, 0x18, 0xc6, 0x31,
    0x8c, 0x63,

    /* U+2562 "╢" */
    0x36, 0x6c, 0xd9, 0xb3, 0x66, 0xcd, 0xfb, 0x36,
    0x6c, 0xd9, 0xb3, 0x66, 0xcd, 0x9b,

    /* U+2563 "╣" */
    0x36, 0x6c, 0xd9, 0xb3, 0x7e, 0xc1, 0xfb, 0x36,
    0x6c, 0xd9, 0xb3, 0x66, 0xcd, 0x9b,

    /* U+2564 "╤" */
    0xff, 0x0, 0xff, 0x18, 0x18, 0x18, 0x18, 0x18,
    0x18, 0x18, 0x18,

    /* U+2565 "╥" */
    0xff, 0x36, 0x36, 0x36, 0x36, 0x36, 0x36, 0x36,
    0x36,

    /* U+2566 "╦" */
    0xff, 0x0, 0xf7, 0x36, 0x36, 0x36, 0x36, 0x36,
    0x36, 0x36, 0x36,

    /* U+2567 "╧" */
    0x18, 0x18, 0x18, 0x18, 0x18, 0xff, 0x0, 0xff,

    /* U+2568 "╨" */
    0x36, 0x36, 0x36, 0x36, 0x36, 0x36, 0x36, 0xff,

    /* U+2569 "╩" */
    0x36, 0x36, 0x36, 0x36, 0x36, 0xf7, 0x0, 0xff,

    /* U+256A "╪" */
    0x18, 0x18, 0x18, 0x18, 0x18, 0xff, 0x18, 0xff,
    0x18, 0x18, 0x18, 0x18, 0x18, 0x18, 0x18, 0x18,

    /* U+256B "╫" */
    0x36, 0x36, 0x36, 0x36, 0x36, 0x36, 0x36, 0xff,
    0x36, 0x36, 0x36, 0x36, 0x36, 0x36, 0x36, 0x36,

    /* U+256C "╬" */
    0x36, 0x36, 0x36, 0x36, 0x36, 0xf7, 0x0, 0xf7,
    0x36, 0x36, 0x36, 0x36, 0x36, 0x36, 0x36, 0x36,

    /* U+2580 "▀" */
    0xff, 0xff, 0xff, 0xff, 0xff, 0xff, 0xff,

    /* U+2581 "▁" */
    0xff, 0xff,

    /* U+2584 "▄" */
    0xff, 0xff, 0xff, 0xff, 0xff, 0xff, 0xff, 0xff,
    0xff,

    /* U+2588 "█" */
    0xff, 0xff, 0xff, 0xff, 0xff, 0xff, 0xff, 0xff,
    0xff, 0xff, 0xff, 0xff, 0xff, 0xff, 0xff, 0xff,

    /* U+258C "▌" */
    0xff, 0xff, 0xff, 0xff, 0xff, 0xff, 0xff, 0xff,

    /* U+2590 "▐" */
    0xff, 0xff, 0xff, 0xff, 0xff, 0xff, 0xff, 0xff,

    /* U+2591 "░" */
    0x23, 0x10, 0x8c, 0x42, 0x31, 0x8, 0xc4, 0x23,
    0x10, 0x8c, 0x42, 0x31, 0x8, 0xc4,

    /* U+2592 "▒" */
    0x55, 0xaa, 0x55, 0xaa, 0x55, 0xaa, 0x55, 0xaa,
    0x55, 0xaa, 0x55, 0xaa, 0x55, 0xaa, 0x55, 0xaa,

    /* U+2593 "▓" */
    0xdd, 0x77, 0xdd, 0x77, 0xdd, 0x77, 0xdd, 0x77,
    0xdd, 0x77, 0xdd, 0x77, 0xdd, 0x77, 0xdd, 0x77
};


/*---------------------
 *  GLYPH DESCRIPTION
 *--------------------*/

static const lv_font_fmt_txt_glyph_dsc_t glyph_dsc[] = {
    {.bitmap_index = 0, .adv_w = 0, .box_w = 0, .box_h = 0, .ofs_x = 0, .ofs_y = 0} /* id = 0 reserved */,
    {.bitmap_index = 0, .adv_w = 128, .box_w = 1, .box_h = 1, .ofs_x = 0, .ofs_y = 0},
    {.bitmap_index = 1, .adv_w = 128, .box_w = 4, .box_h = 10, .ofs_x = 2, .ofs_y = 0},
    {.bitmap_index = 6, .adv_w = 128, .box_w = 6, .box_h = 4, .ofs_x = 1, .ofs_y = 7},
    {.bitmap_index = 9, .adv_w = 128, .box_w = 7, .box_h = 9, .ofs_x = 0, .ofs_y = 0},
    {.bitmap_index = 17, .adv_w = 128, .box_w = 7, .box_h = 14, .ofs_x = 0, .ofs_y = -2},
    {.bitmap_index = 30, .adv_w = 128, .box_w = 7, .box_h = 8, .ofs_x = 0, .ofs_y = 0},
    {.bitmap_index = 37, .adv_w = 128, .box_w = 7, .box_h = 10, .ofs_x = 0, .ofs_y = 0},
    {.bitmap_index = 46, .adv_w = 128, .box_w = 3, .box_h = 4, .ofs_x = 1, .ofs_y = 7},
    {.bitmap_index = 48, .adv_w = 128, .box_w = 4, .box_h = 10, .ofs_x = 2, .ofs_y = 0},
    {.bitmap_index = 53, .adv_w = 128, .box_w = 4, .box_h = 10, .ofs_x = 2, .ofs_y = 0},
    {.bitmap_index = 58, .adv_w = 128, .box_w = 8, .box_h = 5, .ofs_x = 0, .ofs_y = 2},
    {.bitmap_index = 63, .adv_w = 128, .box_w = 6, .box_h = 5, .ofs_x = 1, .ofs_y = 2},
    {.bitmap_index = 67, .adv_w = 128, .box_w = 3, .box_h = 4, .ofs_x = 2, .ofs_y = -1},
    {.bitmap_index = 69, .adv_w = 128, .box_w = 7, .box_h = 1, .ofs_x = 0, .ofs_y = 4},
    {.bitmap_index = 70, .adv_w = 128, .box_w = 2, .box_h = 2, .ofs_x = 3, .ofs_y = 0},
    {.bitmap_index = 71, .adv_w = 128, .box_w = 7, .box_h = 8, .ofs_x = 0, .ofs_y = 0},
    {.bitmap_index = 78, .adv_w = 128, .box_w = 7, .box_h = 10, .ofs_x = 0, .ofs_y = 0},
    {.bitmap_index = 87, .adv_w = 128, .box_w = 6, .box_h = 10, .ofs_x = 1, .ofs_y = 0},
    {.bitmap_index = 95, .adv_w = 128, .box_w = 7, .box_h = 10, .ofs_x = 0, .ofs_y = 0},
    {.bitmap_index = 104, .adv_w = 128, .box_w = 7, .box_h = 10, .ofs_x = 0, .ofs_y = 0},
    {.bitmap_index = 113, .adv_w = 128, .box_w = 7, .box_h = 10, .ofs_x = 0, .ofs_y = 0},
    {.bitmap_index = 122, .adv_w = 128, .box_w = 7, .box_h = 10, .ofs_x = 0, .ofs_y = 0},
    {.bitmap_index = 131, .adv_w = 128, .box_w = 7, .box_h = 10, .ofs_x = 0, .ofs_y = 0},
    {.bitmap_index = 140, .adv_w = 128, .box_w = 7, .box_h = 10, .ofs_x = 0, .ofs_y = 0},
    {.bitmap_index = 149, .adv_w = 128, .box_w = 7, .box_h = 10, .ofs_x = 0, .ofs_y = 0},
    {.bitmap_index = 158, .adv_w = 128, .box_w = 7, .box_h = 10, .ofs_x = 0, .ofs_y = 0},
    {.bitmap_index = 167, .adv_w = 128, .box_w = 2, .box_h = 7, .ofs_x = 3, .ofs_y = 1},
    {.bitmap_index = 169, .adv_w = 128, .box_w = 3, .box_h = 8, .ofs_x = 2, .ofs_y = 0},
    {.bitmap_index = 172, .adv_w = 128, .box_w = 6, .box_h = 9, .ofs_x = 1, .ofs_y = 0},
    {.bitmap_index = 179, .adv_w = 128, .box_w = 6, .box_h = 4, .ofs_x = 1, .ofs_y = 3},
    {.bitmap_index = 182, .adv_w = 128, .box_w = 6, .box_h = 9, .ofs_x = 1, .ofs_y = 0},
    {.bitmap_index = 189, .adv_w = 128, .box_w = 7, .box_h = 10, .ofs_x = 0, .ofs_y = 0},
    {.bitmap_index = 198, .adv_w = 128, .box_w = 7, .box_h = 9, .ofs_x = 0, .ofs_y = 0},
    {.bitmap_index = 206, .adv_w = 128, .box_w = 7, .box_h = 10, .ofs_x = 0, .ofs_y = 0},
    {.bitmap_index = 215, .adv_w = 128, .box_w = 7, .box_h = 10, .ofs_x = 0, .ofs_y = 0},
    {.bitmap_index = 224, .adv_w = 128, .box_w = 7, .box_h = 10, .ofs_x = 0, .ofs_y = 0},
    {.bitmap_index = 233, .adv_w = 128, .box_w = 7, .box_h = 10, .ofs_x = 0, .ofs_y = 0},
    {.bitmap_index = 242, .adv_w = 128, .box_w = 7, .box_h = 10, .ofs_x = 0, .ofs_y = 0},
    {.bitmap_index = 251, .adv_w = 128, .box_w = 7, .box_h = 10, .ofs_x = 0, .ofs_y = 0},
    {.bitmap_index = 260, .adv_w = 128, .box_w = 7, .box_h = 10, .ofs_x = 0, .ofs_y = 0},
    {.bitmap_index = 269, .adv_w = 128, .box_w = 7, .box_h = 10, .ofs_x = 0, .ofs_y = 0},
    {.bitmap_index = 278, .adv_w = 128, .box_w = 4, .box_h = 10, .ofs_x = 2, .ofs_y = 0},
    {.bitmap_index = 283, .adv_w = 128, .box_w = 7, .box_h = 10, .ofs_x = 0, .ofs_y = 0},
    {.bitmap_index = 292, .adv_w = 128, .box_w = 7, .box_h = 10, .ofs_x = 0, .ofs_y = 0},
    {.bitmap_index = 301, .adv_w = 128, .box_w = 7, .box_h = 10, .ofs_x = 0, .ofs_y = 0},
    {.bitmap_index = 310, .adv_w = 128, .box_w = 7, .box_h = 10, .ofs_x = 0, .ofs_y = 0},
    {.bitmap_index = 319, .adv_w = 128, .box_w = 7, .box_h = 10, .ofs_x = 0, .ofs_y = 0},
    {.bitmap_index = 328, .adv_w = 128, .box_w = 7, .box_h = 10, .ofs_x = 0, .ofs_y = 0},
    {.bitmap_index = 337, .adv_w = 128, .box_w = 7, .box_h = 10, .ofs_x = 0, .ofs_y = 0},
    {.bitmap_index = 346, .adv_w = 128, .box_w = 7, .box_h = 12, .ofs_x = 0, .ofs_y = -2},
    {.bitmap_index = 357, .adv_w = 128, .box_w = 7, .box_h = 10, .ofs_x = 0, .ofs_y = 0},
    {.bitmap_index = 366, .adv_w = 128, .box_w = 7, .box_h = 10, .ofs_x = 0, .ofs_y = 0},
    {.bitmap_index = 375, .adv_w = 128, .box_w = 6, .box_h = 10, .ofs_x = 1, .ofs_y = 0},
    {.bitmap_index = 383, .adv_w = 128, .box_w = 7, .box_h = 10, .ofs_x = 0, .ofs_y = 0},
    {.bitmap_index = 392, .adv_w = 128, .box_w = 7, .box_h = 10, .ofs_x = 0, .ofs_y = 0},
    {.bitmap_index = 401, .adv_w = 128, .box_w = 7, .box_h = 10, .ofs_x = 0, .ofs_y = 0},
    {.bitmap_index = 410, .adv_w = 128, .box_w = 7, .box_h = 10, .ofs_x = 0, .ofs_y = 0},
    {.bitmap_index = 419, .adv_w = 128, .box_w = 6, .box_h = 10, .ofs_x = 1, .ofs_y = 0},
    {.bitmap_index = 427, .adv_w = 128, .box_w = 7, .box_h = 10, .ofs_x = 0, .ofs_y = 0},
    {.bitmap_index = 436, .adv_w = 128, .box_w = 4, .box_h = 10, .ofs_x = 2, .ofs_y = 0},
    {.bitmap_index = 441, .adv_w = 128, .box_w = 7, .box_h = 9, .ofs_x = 0, .ofs_y = 0},
    {.bitmap_index = 449, .adv_w = 128, .box_w = 4, .box_h = 10, .ofs_x = 2, .ofs_y = 0},
    {.bitmap_index = 454, .adv_w = 128, .box_w = 7, .box_h = 4, .ofs_x = 0, .ofs_y = 8},
    {.bitmap_index = 458, .adv_w = 128, .box_w = 8, .box_h = 1, .ofs_x = 0, .ofs_y = -2},
    {.bitmap_index = 459, .adv_w = 128, .box_w = 3, .box_h = 3, .ofs_x = 2, .ofs_y = 9},
    {.bitmap_index = 461, .adv_w = 128, .box_w = 7, .box_h = 7, .ofs_x = 0, .ofs_y = 0},
    {.bitmap_index = 468, .adv_w = 128, .box_w = 7, .box_h = 10, .ofs_x = 0, .ofs_y = 0},
    {.bitmap_index = 477, .adv_w = 128, .box_w = 7, .box_h = 7, .ofs_x = 0, .ofs_y = 0},
    {.bitmap_index = 484, .adv_w = 128, .box_w = 7, .box_h = 10, .ofs_x = 0, .ofs_y = 0},
    {.bitmap_index = 493, .adv_w = 128, .box_w = 7, .box_h = 7, .ofs_x = 0, .ofs_y = 0},
    {.bitmap_index = 500, .adv_w = 128, .box_w = 6, .box_h = 10, .ofs_x = 0, .ofs_y = 0},
    {.bitmap_index = 508, .adv_w = 128, .box_w = 7, .box_h = 10, .ofs_x = 0, .ofs_y = -3},
    {.bitmap_index = 517, .adv_w = 128, .box_w = 7, .box_h = 10, .ofs_x = 0, .ofs_y = 0},
    {.bitmap_index = 526, .adv_w = 128, .box_w = 4, .box_h = 10, .ofs_x = 2, .ofs_y = 0},
    {.bitmap_index = 531, .adv_w = 128, .box_w = 6, .box_h = 13, .ofs_x = 1, .ofs_y = -3},
    {.bitmap_index = 541, .adv_w = 128, .box_w = 7, .box_h = 10, .ofs_x = 0, .ofs_y = 0},
    {.bitmap_index = 550, .adv_w = 128, .box_w = 4, .box_h = 10, .ofs_x = 2, .ofs_y = 0},
    {.bitmap_index = 555, .adv_w = 128, .box_w = 7, .box_h = 7, .ofs_x = 0, .ofs_y = 0},
    {.bitmap_index = 562, .adv_w = 128, .box_w = 7, .box_h = 7, .ofs_x = 0, .ofs_y = 0},
    {.bitmap_index = 569, .adv_w = 128, .box_w = 7, .box_h = 7, .ofs_x = 0, .ofs_y = 0},
    {.bitmap_index = 576, .adv_w = 128, .box_w = 7, .box_h = 10, .ofs_x = 0, .ofs_y = -3},
    {.bitmap_index = 585, .adv_w = 128, .box_w = 7, .box_h = 10, .ofs_x = 0, .ofs_y = -3},
    {.bitmap_index = 594, .adv_w = 128, .box_w = 7, .box_h = 7, .ofs_x = 0, .ofs_y = 0},
    {.bitmap_index = 601, .adv_w = 128, .box_w = 7, .box_h = 7, .ofs_x = 0, .ofs_y = 0},
    {.bitmap_index = 608, .adv_w = 128, .box_w = 7, .box_h = 10, .ofs_x = 0, .ofs_y = 0},
    {.bitmap_index = 617, .adv_w = 128, .box_w = 7, .box_h = 7, .ofs_x = 0, .ofs_y = 0},
    {.bitmap_index = 624, .adv_w = 128, .box_w = 6, .box_h = 7, .ofs_x = 1, .ofs_y = 0},
    {.bitmap_index = 630, .adv_w = 128, .box_w = 7, .box_h = 7, .ofs_x = 0, .ofs_y = 0},
    {.bitmap_index = 637, .adv_w = 128, .box_w = 7, .box_h = 7, .ofs_x = 0, .ofs_y = 0},
    {.bitmap_index = 644, .adv_w = 128, .box_w = 7, .box_h = 10, .ofs_x = 0, .ofs_y = -3},
    {.bitmap_index = 653, .adv_w = 128, .box_w = 7, .box_h = 7, .ofs_x = 0, .ofs_y = 0},
    {.bitmap_index = 660, .adv_w = 128, .box_w = 6, .box_h = 10, .ofs_x = 1, .ofs_y = 0},
    {.bitmap_index = 668, .adv_w = 128, .box_w = 2, .box_h = 10, .ofs_x = 3, .ofs_y = 0},
    {.bitmap_index = 671, .adv_w = 128, .box_w = 6, .box_h = 10, .ofs_x = 1, .ofs_y = 0},
    {.bitmap_index = 679, .adv_w = 128, .box_w = 7, .box_h = 2, .ofs_x = 0, .ofs_y = 8},
    {.bitmap_index = 681, .adv_w = 128, .box_w = 5, .box_h = 4, .ofs_x = 1, .ofs_y = 7},
    {.bitmap_index = 684, .adv_w = 128, .box_w = 8, .box_h = 1, .ofs_x = 0, .ofs_y = 4},
    {.bitmap_index = 685, .adv_w = 128, .box_w = 2, .box_h = 16, .ofs_x = 3, .ofs_y = -4},
    {.bitmap_index = 689, .adv_w = 128, .box_w = 5, .box_h = 9, .ofs_x = 3, .ofs_y = -4},
    {.bitmap_index = 695, .adv_w = 128, .box_w = 5, .box_h = 9, .ofs_x = 0, .ofs_y = -4},
    {.bitmap_index = 701, .adv_w = 128, .box_w = 5, .box_h = 8, .ofs_x = 3, .ofs_y = 4},
    {.bitmap_index = 706, .adv_w = 128, .box_w = 5, .box_h = 8, .ofs_x = 0, .ofs_y = 4},
    {.bitmap_index = 711, .adv_w = 128, .box_w = 5, .box_h = 16, .ofs_x = 3, .ofs_y = -4},
    {.bitmap_index = 721, .adv_w = 128, .box_w = 5, .box_h = 16, .ofs_x = 0, .ofs_y = -4},
    {.bitmap_index = 731, .adv_w = 128, .box_w = 8, .box_h = 9, .ofs_x = 0, .ofs_y = -4},
    {.bitmap_index = 740, .adv_w = 128, .box_w = 8, .box_h = 8, .ofs_x = 0, .ofs_y = 4},
    {.bitmap_index = 748, .adv_w = 128, .box_w = 8, .box_h = 16, .ofs_x = 0, .ofs_y = -4},
    {.bitmap_index = 764, .adv_w = 128, .box_w = 8, .box_h = 3, .ofs_x = 0, .ofs_y = 4},
    {.bitmap_index = 767, .adv_w = 128, .box_w = 5, .box_h = 16, .ofs_x = 2, .ofs_y = -4},
    {.bitmap_index = 777, .adv_w = 128, .box_w = 5, .box_h = 11, .ofs_x = 3, .ofs_y = -4},
    {.bitmap_index = 784, .adv_w = 128, .box_w = 6, .box_h = 9, .ofs_x = 2, .ofs_y = -4},
    {.bitmap_index = 791, .adv_w = 128, .box_w = 6, .box_h = 11, .ofs_x = 2, .ofs_y = -4},
    {.bitmap_index = 800, .adv_w = 128, .box_w = 5, .box_h = 11, .ofs_x = 0, .ofs_y = -4},
    {.bitmap_index = 807, .adv_w = 128, .box_w = 7, .box_h = 9, .ofs_x = 0, .ofs_y = -4},
    {.bitmap_index = 815, .adv_w = 128, .box_w = 7, .box_h = 11, .ofs_x = 0, .ofs_y = -4},
    {.bitmap_index = 825, .adv_w = 128, .box_w = 5, .box_h = 8, .ofs_x = 3, .ofs_y = 4},
    {.bitmap_index = 830, .adv_w = 128, .box_w = 6, .box_h = 8, .ofs_x = 2, .ofs_y = 4},
    {.bitmap_index = 836, .adv_w = 128, .box_w = 6, .box_h = 8, .ofs_x = 2, .ofs_y = 4},
    {.bitmap_index = 842, .adv_w = 128, .box_w = 5, .box_h = 8, .ofs_x = 0, .ofs_y = 4},
    {.bitmap_index = 847, .adv_w = 128, .box_w = 7, .box_h = 8, .ofs_x = 0, .ofs_y = 4},
    {.bitmap_index = 854, .adv_w = 128, .box_w = 7, .box_h = 8, .ofs_x = 0, .ofs_y = 4},
    {.bitmap_index = 861, .adv_w = 128, .box_w = 5, .box_h = 16, .ofs_x = 3, .ofs_y = -4},
    {.bitmap_index = 871, .adv_w = 128, .box_w = 6, .box_h = 16, .ofs_x = 2, .ofs_y = -4},
    {.bitmap_index = 883, .adv_w = 128, .box_w = 6, .box_h = 16, .ofs_x = 2, .ofs_y = -4},
    {.bitmap_index = 895, .adv_w = 128, .box_w = 5, .box_h = 16, .ofs_x = 0, .ofs_y = -4},
    {.bitmap_index = 905, .adv_w = 128, .box_w = 7, .box_h = 16, .ofs_x = 0, .ofs_y = -4},
    {.bitmap_index = 919, .adv_w = 128, .box_w = 7, .box_h = 16, .ofs_x = 0, .ofs_y = -4},
    {.bitmap_index = 933, .adv_w = 128, .box_w = 8, .box_h = 11, .ofs_x = 0, .ofs_y = -4},
    {.bitmap_index = 944, .adv_w = 128, .box_w = 8, .box_h = 9, .ofs_x = 0, .ofs_y = -4},
    {.bitmap_index = 953, .adv_w = 128, .box_w = 8, .box_h = 11, .ofs_x = 0, .ofs_y = -4},
    {.bitmap_index = 964, .adv_w = 128, .box_w = 8, .box_h = 8, .ofs_x = 0, .ofs_y = 4},
    {.bitmap_index = 972, .adv_w = 128, .box_w = 8, .box_h = 8, .ofs_x = 0, .ofs_y = 4},
    {.bitmap_index = 980, .adv_w = 128, .box_w = 8, .box_h = 8, .ofs_x = 0, .ofs_y = 4},
    {.bitmap_index = 988, .adv_w = 128, .box_w = 8, .box_h = 16, .ofs_x = 0, .ofs_y = -4},
    {.bitmap_index = 1004, .adv_w = 128, .box_w = 8, .box_h = 16, .ofs_x = 0, .ofs_y = -4},
    {.bitmap_index = 1020, .adv_w = 128, .box_w = 8, .box_h = 16, .ofs_x = 0, .ofs_y = -4},
    {.bitmap_index = 1036, .adv_w = 128, .box_w = 8, .box_h = 7, .ofs_x = 0, .ofs_y = 5},
    {.bitmap_index = 1043, .adv_w = 128, .box_w = 8, .box_h = 2, .ofs_x = 0, .ofs_y = -3},
    {.bitmap_index = 1045, .adv_w = 128, .box_w = 8, .box_h = 9, .ofs_x = 0, .ofs_y = -4},
    {.bitmap_index = 1054, .adv_w = 128, .box_w = 8, .box_h = 16, .ofs_x = 0, .ofs_y = -4},
    {.bitmap_index = 1070, .adv_w = 128, .box_w = 4, .box_h = 16, .ofs_x = 0, .ofs_y = -4},
    {.bitmap_index = 1078, .adv_w = 128, .box_w = 4, .box_h = 16, .ofs_x = 4, .ofs_y = -4},
    {.bitmap_index = 1086, .adv_w = 128, .box_w = 7, .box_h = 16, .ofs_x = 1, .ofs_y = -4},
    {.bitmap_index = 1100, .adv_w = 128, .box_w = 8, .box_h = 16, .ofs_x = 0, .ofs_y = -4},
    {.bitmap_index = 1116, .adv_w = 128, .box_w = 8, .box_h = 16, .ofs_x = 0, .ofs_y = -4}
};

/*---------------------
 *  CHARACTER MAPPING
 *--------------------*/

static const uint16_t unicode_list_1[] = {
    0x0, 0x2450, 0x2452, 0x245c, 0x2460, 0x2464, 0x2468, 0x246c,
    0x2474, 0x247c, 0x2484, 0x248c
};

static const uint16_t unicode_list_3[] = {
    0x0, 0x1, 0x4, 0x8, 0xc, 0x10, 0x11, 0x12,
    0x13
};

/*Collect the unicode lists and glyph_id offsets*/
static const lv_font_fmt_txt_cmap_t cmaps[] =
{
    {
        .range_start = 32, .range_length = 95, .glyph_id_start = 1,
        .unicode_list = NULL, .glyph_id_ofs_list = NULL, .list_length = 0, .type = LV_FONT_FMT_TXT_CMAP_FORMAT0_TINY
    },
    {
        .range_start = 176, .range_length = 9357, .glyph_id_start = 96,
        .unicode_list = unicode_list_1, .glyph_id_ofs_list = NULL, .list_length = 12, .type = LV_FONT_FMT_TXT_CMAP_SPARSE_TINY
    },
    {
        .range_start = 9552, .range_length = 29, .glyph_id_start = 108,
        .unicode_list = NULL, .glyph_id_ofs_list = NULL, .list_length = 0, .type = LV_FONT_FMT_TXT_CMAP_FORMAT0_TINY
    },
    {
        .range_start = 9600, .range_length = 20, .glyph_id_start = 137,
        .unicode_list = unicode_list_3, .glyph_id_ofs_list = NULL, .list_length = 9, .type = LV_FONT_FMT_TXT_CMAP_SPARSE_TINY
    }
};



/*--------------------
 *  ALL CUSTOM DATA
 *--------------------*/

#if LV_VERSION_CHECK(8, 0, 0)
/*Store all the custom data of the font*/
static  lv_font_fmt_txt_glyph_cache_t cache;
static const lv_font_fmt_txt_dsc_t font_dsc = {
#else
static lv_font_fmt_txt_dsc_t font_dsc = {
#endif
    .glyph_bitmap = glyph_bitmap,
    .glyph_dsc = glyph_dsc,
    .cmaps = cmaps,
    .kern_dsc = NULL,
    .kern_scale = 0,
    .cmap_num = 4,
    .bpp = 1,
    .kern_classes = 0,
    .bitmap_format = 0,
#if LV_VERSION_CHECK(8, 0, 0)
    .cache = &cache
#endif
};


/*-----------------
 *  PUBLIC FONT
 *----------------*/

/*Initialize a public general font descriptor*/
#if LV_VERSION_CHECK(8, 0, 0)
const lv_font_t dos_16 = {
#else
lv_font_t dos_16 = {
#endif
    .get_glyph_dsc = lv_font_get_glyph_dsc_fmt_txt,    /*Function pointer to get glyph's data*/
    .get_glyph_bitmap = lv_font_get_bitmap_fmt_txt,    /*Function pointer to get glyph's bitmap*/
    .line_height = 16,          /*The maximum line height required by the font*/
    .base_line = 4,             /*Baseline measured from the bottom of the line*/
#if !(LVGL_VERSION_MAJOR == 6 && LVGL_VERSION_MINOR == 0)
    .subpx = LV_FONT_SUBPX_NONE,
#endif
#if LV_VERSION_CHECK(7, 4, 0) || LVGL_VERSION_MAJOR >= 8
    .underline_position = -3,
    .underline_thickness = 1,
#endif
    .dsc = &font_dsc           /*The custom font data. Will be accessed by `get_glyph_bitmap/dsc` */
};



#endif /*#if DOS_16*/

