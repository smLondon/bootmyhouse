"""Makes src/font_*.c and include/fonts.h: Montserrat (LVGL's own) with the Font Awesome (free,
solid) icons the girls' room display uses mixed in, so one label can hold words and pictures.
Plus a big icons-only font (the sun, the moon, the weather) and the clock's big digits.

    npm install lv_font_conv@1.5.2 @fortawesome/fontawesome-free@6.7.2   (anywhere)
    pio pkg install                                                       (here: gets LVGL's Montserrat)
    python3 tools/make_fonts.py <that folder's node_modules>
"""

import subprocess
import sys
from pathlib import Path

# name (as the Pi sends it): Font Awesome 6 code point
ICONS = {
    "sun": 0xF185, "moon": 0xF186, "star": 0xF005, "cloud": 0xF0C2, "cloud_sun": 0xF6C4, "cloud_moon": 0xF6C3,
    "rain": 0xF73D, "snow": 0xF2DC, "storm": 0xF76C, "fog": 0xF75F, "umbrella": 0xF0E9, "mitten": 0xF7B5,
    "coat": 0xE085, "shirt": 0xF553, "football": 0xF1E3, "swim": 0xF5C4, "book": 0xF02D, "water": 0xE4C5,
    "apple": 0xF5D1, "pencil": 0xF303, "music": 0xF001, "palette": 0xF53F, "coins": 0xF51E, "bus": 0xF207,
    "gift": 0xF06B, "cake": 0xF1FD, "beach": 0xF5CA, "mosque": 0xF678, "heart": 0xF004, "run": 0xF70C,
    "bag": 0xF290, "masks": 0xF630, "school": 0xF549, "bed": 0xF236, "check": 0xF00C, "wifi": 0xF1EB,
    "warn": 0xF071, "smile": 0xF118, "dot": 0xF111,
}
TEXT = "0x20-0x7E,0xB0"  # ASCII and the degree sign
SIZES = (22, 30, 44)
BIG_ICONS = 80
CLOCK = 76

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
make(f"icons_{BIG_ICONS}", BIG_ICONS, ["--font", str(fa), "-r", codes])
make(f"clock_{CLOCK}", CLOCK, ["--font", str(montserrat), "--symbols", "0123456789:-"])


def utf8(cp: int) -> str:
    return "".join("\\x%02X" % b for b in chr(cp).encode())


h = ["// Made by tools/make_fonts.py: don't edit.", "#pragma once", "#include <lvgl.h>", ""]
h += [f"LV_FONT_DECLARE(font_{s});" for s in SIZES] + [f"LV_FONT_DECLARE(icons_{BIG_ICONS});", f"LV_FONT_DECLARE(clock_{CLOCK});", ""]
h += ["struct IconName { const char *name; const char *glyph; };", "static const IconName ICONS[] = {"]
h += [f'  {{"{n}", "{utf8(cp)}"}},' for n, cp in ICONS.items()]
h += ["};", ""]
h += [f'#define I_{n.upper()} "{utf8(cp)}"' for n, cp in ICONS.items()]
(here / "include/fonts.h").write_text("\n".join(h) + "\n")
print("fonts:", SIZES, "icons:", len(ICONS))
