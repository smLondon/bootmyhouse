"""Turn a pixel font (TTF) into an Adafruit GFX font header, for TFT_eSPI's setFreeFont().

The car display's font was made with (the TTF is in the font pack's "ttf - Px (pixel outline)" folder):

    python3 tools/to_gfx.py Px437_IBM_VGA_8x16.ttf 16 IBM_VGA_16 include/ibm_vga_16.h
    python3 tools/to_gfx.py Px437_IBM_XGA-AI_12x20.ttf 20 IBM_XGA_20 include/ibm_xga_20.h \
        "IBM XGA 12x20: the bigger DOS text font of IBM's XGA (1990)"

Each character is drawn at the font's own pixel size with no smoothing, so it comes out exact.
"""
import os
import sys
from PIL import Image, ImageDraw, ImageFont
path, size, name, out = sys.argv[1], int(sys.argv[2]), sys.argv[3], sys.argv[4]
title = sys.argv[5] if len(sys.argv) > 5 else "IBM PC VGA 8x16: the text-mode font of IBM's VGA (1987), as on a DOS screen"
source = os.path.splitext(os.path.basename(path))[0].replace("_", " ")
F = ImageFont.truetype(path, size)
bitmaps, glyphs = [], []
for code in range(0x20, 0x7F):
    im = Image.new("1", (48, 48), 0)
    d = ImageDraw.Draw(im); d.fontmode = "1"
    d.text((8, 32), chr(code), font=F, fill=1, anchor="ls")
    adv = int(F.getlength(chr(code)))
    bb = im.getbbox()
    if not bb:
        glyphs.append((len(bitmaps), 0, 0, adv, 0, 0)); continue
    x0, y0, x1, y1 = bb
    bits = [im.getpixel((x, y)) for y in range(y0, y1) for x in range(x0, x1)]
    off = len(bitmaps)
    for i in range(0, len(bits), 8):
        chunk = bits[i:i + 8] + [0] * (8 - len(bits[i:i + 8]))
        bitmaps.append(sum((1 if b else 0) << (7 - j) for j, b in enumerate(chunk)))
    glyphs.append((off, x1 - x0, y1 - y0, adv, x0 - 8, y0 - 32))
with open(out, "w") as f:
    f.write(f"""// {title}.
// From "{source}" in The Ultimate Oldschool PC Font Pack by VileR (https://int10h.org/oldschool-pc-fonts/),
// licensed CC BY-SA 4.0 (https://creativecommons.org/licenses/by-sa/4.0/); this file is a conversion of it
// to an Adafruit GFX font (characters 32-126, {size} px), under the same licence, made by
// tools/to_gfx.py.
#pragma once
#include <Arduino.h>

const uint8_t {name}Bitmaps[] PROGMEM = {{
""")
    for i in range(0, len(bitmaps), 16):
        f.write("  " + ", ".join(f"0x{b:02X}" for b in bitmaps[i:i + 16]) + ",\n")
    f.write(f"}};\n\nconst GFXglyph {name}Glyphs[] PROGMEM = {{\n")
    for code, g in zip(range(0x20, 0x7F), glyphs):
        c = chr(code)
        f.write(f"  {{{g[0]:5d}, {g[1]:2d}, {g[2]:2d}, {g[3]:2d}, {g[4]:3d}, {g[5]:4d}}},  // '{c if c not in chr(92) else 'backslash'}'\n")
    f.write(f"}};\n\nconst GFXfont {name} PROGMEM = {{(uint8_t *){name}Bitmaps, (GFXglyph *){name}Glyphs, 0x20, 0x7E, {size}}};\n")
print(len(bitmaps), "bytes")
