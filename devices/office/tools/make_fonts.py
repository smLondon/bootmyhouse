"""Makes src/font_*.c and include/fonts.h: Montserrat (LVGL's own) with the Font Awesome (free,
solid) icons the office panel uses mixed in, so one label can hold words and pictures. Plus an
icons-only font for the big buttons, the clock's digits and the temperatures' digits.

    npm install lv_font_conv@1.5.2 @fortawesome/fontawesome-free@6.7.2   (anywhere)
    pio pkg install                                                       (here: gets LVGL's Montserrat)
    python3 tools/make_fonts.py <that folder's node_modules>
"""

import subprocess
import sys
from pathlib import Path

# name (as the Pi sends it, or the panel uses): Font Awesome 6 code point
ICONS = {
    "sun": 0xF185, "moon": 0xF186, "cloud": 0xF0C2, "cloud_sun": 0xF6C4, "cloud_moon": 0xF6C3,
    "rain": 0xF73D, "snow": 0xF2DC, "storm": 0xF76C, "fog": 0xF75F, "umbrella": 0xF0E9,
    "bulb": 0xF0EB, "strip": 0xE2CA, "tv": 0xF26C, "power": 0xF011, "leave": 0xF2F5,
    "temp": 0xF2C9, "drop": 0xF043, "bell": 0xF0F3, "music": 0xF001, "mosque": 0xF678,
    "calendar": 0xF133, "clock": 0xF017, "wifi": 0xF1EB, "warn": 0xF071, "house": 0xF015,
    "check": 0xF00C, "user": 0xF007, "soap": 0xE06E, "shirt": 0xF553, "fire": 0xF06D,
    "battery": 0xF240, "sensor": 0xF2DB, "info": 0xF05A, "dot": 0xF111, "xmark": 0xF00D,
    "plus": 0xF067, "minus": 0xF068, "play": 0xF04B, "pause": 0xF04C, "reset": 0xF2EA,
    "car": 0xF1B9, "walk": 0xF554, "hourglass": 0xF254,
}
TEXT = "0x20-0x7E,0xB0"  # ASCII and the degree sign
SIZES = (16, 20, 28)
BUTTON_ICONS = 40
CLOCK = 84
BIG = 44  # the temperatures

modules = Path(sys.argv[1])
here = Path(__file__).resolve().parent.parent
fa = modules / "@fortawesome/fontawesome-free/webfonts/fa-solid-900.ttf"
conv = modules / ".bin/lv_font_conv"
montserrat = next(here.glob(".pio/libdeps/*/lvgl/scripts/built_in_font/Montserrat-Medium.ttf"))
codes = ",".join(hex(c) for c in ICONS.values())


def make(name: str, size: int, *sources: list[str]) -> None:
    out = here / f"src/{name}.c"
    args = [str(conv), "--size", str(size), "--bpp", "4", "--format", "lvgl", "--no-compress", "--lv-include", "lvgl.h", "-o", str(out)]
    for s in sources:
        args += s
    subprocess.run(args, check=True)
    text = out.read_text().replace(str(modules), "<node_modules>").replace(str(here), ".")
    out.write_text(f"// Made by tools/make_fonts.py: don't edit.\n{text}")


for size in SIZES:
    make(f"font_{size}", size, ["--font", str(montserrat), "-r", TEXT], ["--font", str(fa), "-r", codes])
make(f"icons_{BUTTON_ICONS}", BUTTON_ICONS, ["--font", str(fa), "-r", codes])
make(f"clock_{CLOCK}", CLOCK, ["--font", str(montserrat), "--symbols", "0123456789:-"])
make(f"big_{BIG}", BIG, ["--font", str(montserrat), "--symbols", "0123456789.:-%°"])


def utf8(c: int) -> str:
    return "".join(f"\\x{b:02X}" for b in chr(c).encode())


fonts = [f"font_{s}" for s in SIZES] + [f"icons_{BUTTON_ICONS}", f"clock_{CLOCK}", f"big_{BIG}"]
lines = ["// Made by tools/make_fonts.py: don't edit.", "#pragma once", "#include <lvgl.h>", ""]
lines += [f"LV_FONT_DECLARE({f});" for f in fonts]
lines += ["", "struct IconName { const char *name; const char *glyph; };", "static const IconName ICONS[] = {"]
lines += [f'  {{"{n}", "{utf8(c)}"}},' for n, c in ICONS.items()]
lines += ["};", ""]
lines += [f'#define I_{n.upper()} "{utf8(c)}"' for n, c in ICONS.items()]
(here / "include/fonts.h").write_text("\n".join(lines) + "\n")
