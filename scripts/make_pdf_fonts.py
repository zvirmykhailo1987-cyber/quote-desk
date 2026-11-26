# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Mykhailo Zvir
"""Static TTF cuts for the PDF, made from the variable web fonts in static/fonts (one-off, needs fonttools + brotli).

The OFL reserves the name "Plex" for unmodified files, so the static cuts carry another internal family name.
"""

from pathlib import Path

from fontTools.ttLib import TTFont
from fontTools.varLib import instancer

FONTS = Path(__file__).resolve().parents[1] / "src" / "quotedesk" / "static" / "fonts"
for source, weight, out in (("ibm-plex-sans", 400, "qd-sans-400"), ("ibm-plex-sans", 600, "qd-sans-600")):
    font = TTFont(FONTS / f"{source}.woff2")
    axes = {a.axisTag: (weight if a.axisTag == "wght" else 100) for a in font["fvar"].axes}
    static = instancer.instantiateVariableFont(font, axes, inplace=False)
    static.flavor = None
    for rec in static["name"].names:
        if rec.nameID in (1, 3, 4, 6, 16, 25):
            rec.string = f"QuoteDeskSans{weight}"
    static.save(FONTS / f"{out}.ttf")
    print(out, (FONTS / f"{out}.ttf").stat().st_size)
