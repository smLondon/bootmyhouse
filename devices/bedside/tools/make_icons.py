"""Makes the bedside display's fonts, and include/icons.h:

- src/dos_16.c, dos_20.c, dos_32.c: the IBM PC's DOS fonts, which all its text is in. VGA 8x16
  (16), XGA 12x20 (20) and VGA with every pixel doubled (32); with the DOS line-drawing
  characters too. From VileR's Oldschool PC Font Pack (https://int10h.org/oldschool-pc-fonts/,
  CC BY-SA 4.0: these files are conversions of it, under the same licence).
- src/icons_*.c: the Font Awesome (free, solid) icons it uses, as LVGL fonts that fall back to
  the DOS fonts, so a label can mix icons and text.

    npm install lv_font_conv@1.5.2 @fortawesome/fontawesome-free@6.7.2   (anywhere)
    python3 tools/make_icons.py <that folder's node_modules> "<the font pack's 'ttf - Px (pixel outline)' folder>"
"""

import re
import subprocess
import sys
from pathlib import Path

ICONS = {  # name: Font Awesome 6 code point
    "HOUSE": 0xF015, "BULB": 0xF0EB, "FIRE": 0xF06D, "MOSQUE": 0xF678, "CALENDAR": 0xF073,
    "SHIELD": 0xF3ED, "MOON": 0xF186, "THERMO": 0xF2C9, "DROP": 0xF043, "BOLT": 0xF0E7,
    "POWER": 0xF011, "CLOCK": 0xF017, "PLUS": 0xF067, "MINUS": 0xF068, "SUN": 0xF185,
    "WARN": 0xF071, "WIFI": 0xF1EB, "BELL": 0xF0F3, "BATTERY": 0xF243, "SOAP": 0xE06E, "SHIRT": 0xF553,
    "SENSOR": 0xF519, "CLOUD": 0xF0C2, "INFO": 0xF05A, "XMARK": 0xF00D, "CHEVRON": 0xF054,
}
SIZES = (14, 16, 20, 48)  # 48: the big one on an urgent alert
# Each icon size's text: the DOS font nearest in size (they only come in their own pixel sizes).
TEXT_FOR = {14: "dos_16", 16: "dos_16", 20: "dos_20", 48: "dos_32"}
DOS = {"dos_16": ("PxPlus_IBM_VGA_8x16.ttf", 16), "dos_20": ("PxPlus_IBM_XGA-AI_12x20.ttf", 20), "dos_32": ("PxPlus_IBM_VGA_8x16.ttf", 32)}
# Plain letters, the degree sign, and DOS's lines, blocks and shading.
DOS_RANGES = ["0x20-0x7E", "0xB0", "0x2500-0x257F", "0x2580-0x259F"]

modules = Path(sys.argv[1])
pack = Path(sys.argv[2])
here = Path(__file__).resolve().parent.parent
ttf = modules / "@fortawesome/fontawesome-free/webfonts/fa-solid-900.ttf"
conv = modules / ".bin/lv_font_conv"
codes = ",".join(hex(c) for c in ICONS.values())
for name, (ttf_name, size) in DOS.items():
    out = here / f"src/{name}.c"
    args = [str(conv), "--font", str(pack / ttf_name)]
    for r in DOS_RANGES:
        args += ["-r", r]
    subprocess.run(args + ["--size", str(size), "--bpp", "1", "--format", "lvgl", "--no-compress", "--lv-include", "lvgl.h",
                           "-o", str(out)], check=True)
    out.write_text(f"// Made by tools/make_icons.py from VileR's Oldschool PC Font Pack (CC BY-SA 4.0): don't edit.\n{out.read_text()}")

for size in SIZES:
    out = here / f"src/icons_{size}.c"
    subprocess.run([str(conv), "--font", str(ttf), "-r", codes, "--size", str(size), "--bpp", "4",
                    "--format", "lvgl", "--no-compress", "--lv-include", "lvgl.h", "-o", str(out)], check=True)
    c = out.read_text()
    # Text it hasn't got (letters, digits) comes from the DOS font nearest in size.
    c, n = re.subn(r"(\n\s*)\.dsc = &font_dsc", rf"\1.fallback = &{TEXT_FOR[size]},\1.dsc = &font_dsc", c)
    assert n == 1, "lv_font_conv's output changed"
    # ...declared before it's used.
    c, n = re.subn(r"\n#if LV_VERSION_CHECK\(8, 0, 0\)\nconst lv_font_t icons_", f"\nLV_FONT_DECLARE({TEXT_FOR[size]});\n#if LV_VERSION_CHECK(8, 0, 0)\nconst lv_font_t icons_", c)
    assert n == 1, "lv_font_conv's output changed"
    out.write_text(f"// Made by tools/make_icons.py: don't edit.\n{c}")

h = ["// Made by tools/make_icons.py: don't edit.", "#pragma once", "#include <lvgl.h>", ""]
h += [f"LV_FONT_DECLARE(icons_{s});" for s in SIZES] + [f"LV_FONT_DECLARE({n});" for n in DOS] + [""]
def utf8(cp: int) -> str:
    return "".join("\\x%02X" % b for b in chr(cp).encode())


h += [f'#define I_{name} "{utf8(cp)}"' for name, cp in ICONS.items()]
(here / "include/icons.h").write_text("\n".join(h) + "\n")
print("icons:", ", ".join(ICONS), "at", SIZES)
