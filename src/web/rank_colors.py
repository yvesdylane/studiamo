"""A colour for each rank: one hue per letter (F … S), light to dark from
level 1 to 5 (F1 lightest F, F5 darkest F). The text colour is chosen for
contrast on each shade. Templates: rank_style('C3') -> 'background:…;color:…'."""

from __future__ import annotations

import colorsys

from flask import Flask

# letter: (hue in degrees, saturation)
HUES = {"F": (28, 0.30), "E": (140, 0.55), "D": (180, 0.60), "C": (212, 0.65),
        "B": (270, 0.50), "A": (350, 0.65), "S": (44, 0.90)}
LIGHTNESS = {1: 0.74, 2: 0.64, 3: 0.54, 4: 0.42, 5: 0.32}


def _luminance(rgb) -> float:
    def channel(c):
        return c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4
    r, g, b = (channel(c) for c in rgb)
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def _contrast(a: float, b: float) -> float:
    hi, lo = max(a, b), min(a, b)
    return (hi + 0.05) / (lo + 0.05)


def rank_colors(label: str | None) -> dict:
    """{'bg': '#rrggbb', 'fg': '#rrggbb'} for 'F1' … 'S5' (unknown: the default purple).
    The text is white or near-black, whichever reads better; the shade is then nudged
    (darker under white, lighter under black) until the text has at least 4.5:1 contrast."""
    label = (label or "").strip().upper()
    if len(label) != 2 or label[0] not in HUES or not label[1].isdigit() or int(label[1]) not in LIGHTNESS:
        return {"bg": "#722e9a", "fg": "#ffffff"}
    hue, sat = HUES[label[0]]
    light = LIGHTNESS[int(label[1])]
    rgb = colorsys.hls_to_rgb(hue / 360, light, sat)
    dark_text = _luminance(rgb) > 0.18          # light shades take dark text
    black = _luminance((0x1a / 255,) * 3)
    for _ in range(60):
        rgb = colorsys.hls_to_rgb(hue / 360, light, sat)
        lum = _luminance(rgb)
        if _contrast(lum, black if dark_text else 1.0) >= 4.5:
            break
        light = min(0.97, light + 0.01) if dark_text else max(0.05, light - 0.01)
    bg = "#" + "".join(f"{round(c * 255):02x}" for c in rgb)
    return {"bg": bg, "fg": "#1a1a1a" if dark_text else "#ffffff"}


def rank_style(label: str | None) -> str:
    c = rank_colors(label)
    return f"background:{c['bg']};color:{c['fg']};border-color:{c['bg']}"


def init_app(app: Flask) -> None:
    app.jinja_env.globals.update(rank_style=rank_style, rank_colors=rank_colors)
