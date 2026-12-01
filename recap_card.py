"""Draws the shareable recap card as a PNG with Pillow. Same layout as the mobile app's RecapCard
(360 points wide, drawn at 3x so the file is 1080 px wide).

BoardGameGeek's XML API terms require the "Powered by BGG" logo and a credit to BGG on any
public-facing use of its data, which includes this image once it is shared, so both are always in
the footer. Cover art is shown whole (fitted inside its cell), never cropped."""
from __future__ import annotations

import sys
from pathlib import Path
from typing import Optional

from PIL import Image, ImageDraw, ImageFont

from recap_stats import Recap

S = 3
W = 360 * S
PAD = 14 * S
GAP = 6 * S
INNER = W - PAD * 2

THEME = {   # the "Ocean" palette the website and mobile app use by default
    "hdr": "#12527E", "stripe": "#5A5CE2", "bg": "#F3F7F9", "surface": "#FFFFFF",
    "line": "#D6DCE1", "ink": "#16202B", "ink2": "#51606E", "ink3": "#6B7785", "bar": "#4D5ACB",
}

_FONT_DIRS = ["C:/Windows/Fonts", "/System/Library/Fonts", "/System/Library/Fonts/Supplemental",
              "/Library/Fonts", "/usr/share/fonts/truetype/dejavu"]
_REGULAR = ["segoeui.ttf", "Arial.ttf", "arial.ttf", "Helvetica.ttc", "DejaVuSans.ttf"]
_BOLD = ["segoeuib.ttf", "Arial Bold.ttf", "arialbd.ttf", "Helvetica.ttc", "DejaVuSans-Bold.ttf"]
_BLACK = ["seguibl.ttf", "segoeuib.ttf", "Arial Bold.ttf", "arialbd.ttf", "Helvetica.ttc", "DejaVuSans-Bold.ttf"]


def _font(names: list[str], size: int) -> ImageFont.ImageFont:
    for name in names:
        for d in _FONT_DIRS:
            p = Path(d) / name
            if p.exists():
                try:
                    return ImageFont.truetype(str(p), size)
                except OSError:
                    pass
    try:
        return ImageFont.load_default(size)
    except TypeError:
        return ImageFont.load_default()


def _text_w(draw, text, font) -> int:
    b = draw.textbbox((0, 0), text, font=font)
    return b[2] - b[0]


def _fit(draw, text, font, max_w) -> str:
    if _text_w(draw, text, font) <= max_w:
        return text
    while text and _text_w(draw, text + "...", font) > max_w:
        text = text[:-1]
    return text.rstrip() + "..."


def _center(draw, box, text, font, fill):
    x0, y0, x1, y1 = box
    b = draw.textbbox((0, 0), text, font=font)
    draw.text(((x0 + x1) / 2 - (b[0] + b[2]) / 2, (y0 + y1) / 2 - (b[1] + b[3]) / 2), text, font=font, fill=fill)


def _cover(canvas, x, y, w, h, game, rank_font_px):
    """One cover cell: dark rounded tile, the art fitted inside it, and a play-count badge."""
    d = ImageDraw.Draw(canvas)
    tile = Image.new("RGB", (w, h), "#1B2530")
    path = game.get("image_path")
    drew = False
    if path and Path(path).exists():
        try:
            with Image.open(path) as im:
                im = im.convert("RGB")
                scale = min(w / im.width, h / im.height)
                im = im.resize((max(1, int(im.width * scale)), max(1, int(im.height * scale))), Image.LANCZOS)
                tile.paste(im, ((w - im.width) // 2, (h - im.height) // 2))
                drew = True
        except OSError:
            pass
    mask = Image.new("L", (w, h), 0)
    ImageDraw.Draw(mask).rounded_rectangle((0, 0, w - 1, h - 1), radius=8 * S, fill=255)
    canvas.paste(tile, (x, y), mask)
    if not drew:
        f = _font(_BOLD, 11 * S)
        words, lines, cur = game["name"].split(), [], ""
        for wd in words:
            t = (cur + " " + wd).strip()
            if _text_w(d, t, f) <= w - 12 * S or not cur:
                cur = t
            else:
                lines.append(cur)
                cur = wd
        lines.append(cur)
        lh = 14 * S
        top = y + (h - lh * min(len(lines), 4)) // 2
        for i, line in enumerate(lines[:4]):
            _center(d, (x, top + i * lh, x + w, top + (i + 1) * lh), _fit(d, line, f, w - 12 * S), f, "#FFFFFF")
    badge = (34 if w >= 150 * S else 28 if w >= 100 * S else 22) * S
    bx, by = x + 5 * S, y + h - 5 * S - badge
    d.ellipse((bx, by, bx + badge, by + badge), fill="#000000", outline="#C8C8C8", width=S)
    _center(d, (bx, by, bx + badge, by + badge), str(game["count"]), _font(_BLACK, int(badge * 0.5)), "#FFFFFF")


def render_recap(recap: Recap, logo_path: str, icon_path: Optional[str] = None, theme: Optional[dict] = None,
                 layout: Optional[dict] = None) -> Image.Image:
    """Draw the card. If `layout` is given it receives {"tiles": [(x0, y0, x1, y1, label), ...]} in
    pixels of the returned image, so a preview can tell which number tile was clicked."""
    t = {**THEME, **(theme or {})}
    canvas = Image.new("RGB", (W, 8000), t["bg"])
    d = ImageDraw.Draw(canvas)

    # Header
    hh = 76 * S
    d.rectangle((0, 0, W, hh), fill=t["hdr"])
    d.rectangle((0, hh - 4 * S, W, hh), fill=t["stripe"])
    tx = PAD
    if icon_path and Path(icon_path).exists():
        ic = Image.open(icon_path).convert("RGBA").resize((44 * S, 44 * S), Image.LANCZOS)
        m = Image.new("L", ic.size, 0)
        ImageDraw.Draw(m).rounded_rectangle((0, 0, ic.width - 1, ic.height - 1), radius=10 * S, fill=255)
        canvas.paste(Image.alpha_composite(Image.new("RGBA", ic.size, "#FFFFFF"), ic).convert("RGB"), (PAD, 14 * S), m)
        tx = PAD + 44 * S + 12 * S
    d.text((tx, 16 * S), "Board Game Library", font=_font(_BOLD, 12 * S), fill="#CCDDE8")
    d.text((tx, 30 * S), f"{recap.title} recap", font=_font(_BLACK, 24 * S), fill="#FFFFFF")

    y = hh + PAD

    # Tiles, three per row. A tile with no data (hours nobody logged) is left out rather than shown
    # empty, and the tiles in a row share its width.
    tiles = [(str(recap.plays), "PLAYS"), (str(recap.games), "GAMES"), (str(recap.players), "PLAYERS"),
             (str(recap.new_games), "NEW"), (str(recap.h_index), "H-INDEX")]
    if recap.hours is not None:
        tiles.append((f"{recap.hours:g}", "HOURS"))
    th = 62 * S
    for r, start in enumerate(range(0, len(tiles), 3)):
        row = tiles[start:start + 3]
        tw = (INNER - GAP * (len(row) - 1)) // len(row)
        ty = y + r * (th + GAP)
        for i, (num, lbl) in enumerate(row):
            x = PAD + i * (tw + GAP)
            if layout is not None:
                layout.setdefault("tiles", []).append((x, ty, x + tw, ty + th, lbl))
            d.rounded_rectangle((x, ty, x + tw, ty + th), radius=12 * S, fill=t["surface"], outline=t["line"], width=S)
            _center(d, (x, ty + 6 * S, x + tw, ty + 38 * S), num, _font(_BLACK, 24 * S), t["ink"])
            _center(d, (x, ty + 38 * S, x + tw, ty + 54 * S), lbl, _font(_BOLD, 10 * S), t["ink2"])
    n_rows = (len(tiles) + 2) // 3
    y += th * n_rows + GAP * (n_rows - 1)

    # Most played
    if recap.top_games:
        y += 16 * S
        d.text((PAD, y), "MOST PLAYED", font=_font(_BOLD, 11 * S), fill=t["ink2"])
        y += 22 * S
        first, *others = recap.top_games
        hero = round((INNER - GAP) * 0.62)
        side = INNER - GAP - hero
        side_h = round((hero - GAP) / 2)
        _cover(canvas, PAD, y, hero, hero, first, 0)
        if len(others) > 0:
            _cover(canvas, PAD + hero + GAP, y, side, side_h, others[0], 0)
        if len(others) > 1:
            _cover(canvas, PAD + hero + GAP, y + side_h + GAP, side, side_h, others[1], 0)
        y += hero
        rest = others[2:]
        small = (INNER - GAP * 3) // 4
        for i in range(0, len(rest), 4):
            y += GAP
            for j, g in enumerate(rest[i:i + 4]):
                _cover(canvas, PAD + j * (small + GAP), y, small, small, g, 0)
            y += small
    else:
        y += 24 * S
        _center(d, (0, y, W, y + 24 * S), "No plays logged in this period.", _font(_REGULAR, 14 * S), t["ink3"])
        y += 40 * S

    # Plays per day / month
    if recap.plays > 0:
        y += 12 * S
        ph = 104 * S
        d.rounded_rectangle((PAD, y, W - PAD, y + ph), radius=12 * S, fill=t["surface"], outline=t["line"], width=S)
        d.text((PAD + 12 * S, y + 10 * S), recap.bars_title, font=_font(_BOLD, 13 * S), fill=t["ink"])
        peak = max([b["count"] for b in recap.bars] + [1])
        cx0, cx1 = PAD + 12 * S, W - PAD - 12 * S
        base = y + ph - 22 * S
        slot = (cx1 - cx0) / len(recap.bars)
        for i, b in enumerate(recap.bars):
            bh = max(3 * S if b["count"] else S, round(b["count"] / peak * 56 * S))
            x0 = cx0 + i * slot + slot * 0.1
            d.rectangle((x0, base - bh, x0 + slot * 0.8, base), fill=t["bar"] if b["count"] else t["line"])
        af = _font(_REGULAR, 10 * S)
        if len(recap.bars) > 12:
            d.text((cx0, base + 4 * S), "1", font=af, fill=t["ink3"])
            last = str(len(recap.bars))
            d.text((cx1 - _text_w(d, last, af), base + 4 * S), last, font=af, fill=t["ink3"])
        else:
            for i, b in enumerate(recap.bars):
                _center(d, (cx0 + i * slot, base + 4 * S, cx0 + (i + 1) * slot, base + 16 * S), b["label"][0], af, t["ink3"])
        y += ph

    # Categories
    if recap.categories:
        y += 12 * S
        rows = len(recap.categories)
        ph = (10 + 20 + rows * 20 + 24) * S
        d.rounded_rectangle((PAD, y, W - PAD, y + ph), radius=12 * S, fill=t["surface"], outline=t["line"], width=S)
        n = recap.category_count
        d.text((PAD + 12 * S, y + 10 * S), f"{n} categor{'y' if n == 1 else 'ies'}", font=_font(_BOLD, 13 * S), fill=t["ink"])
        rf, pf = _font(_REGULAR, 14 * S), _font(_BOLD, 14 * S)
        for i, c in enumerate(recap.categories):
            ry = y + (34 + i * 20) * S
            d.text((PAD + 12 * S, ry), _fit(d, c["name"], rf, INNER - 70 * S), font=rf, fill=t["ink"])
            pct = f"{c['pct']}%"
            d.text((W - PAD - 12 * S - _text_w(d, pct, pf), ry), pct, font=pf, fill=t["ink"])
        d.text((PAD + 12 * S, y + ph - 18 * S), "Share of the games played", font=_font(_REGULAR, 10 * S), fill=t["ink3"])
        y += ph

    # Footer: Powered by BGG logo + credit
    y += PAD
    fh = 53 * S
    d.rectangle((0, y, W, y + fh), fill="#FFFFFF")
    d.line((0, y, W, y), fill=t["line"], width=S)
    logo = Image.open(logo_path).convert("RGBA")
    lh = 33 * S
    logo = logo.resize((round(logo.width * lh / logo.height), lh), Image.LANCZOS)
    canvas.paste(logo, (PAD, y + (fh - lh) // 2), logo)
    cf = _font(_REGULAR, 10 * S)
    cx = PAD + logo.width + 10 * S
    text = "Game data and cover art from BoardGameGeek. Made with Board Game Library."
    words, lines, cur = text.split(), [], ""
    for wd in words:
        trial = (cur + " " + wd).strip()
        if _text_w(d, trial, cf) <= W - PAD - cx:
            cur = trial
        else:
            lines.append(cur)
            cur = wd
    lines.append(cur)
    top = y + (fh - len(lines) * 13 * S) // 2
    for i, line in enumerate(lines):
        d.text((cx, top + i * 13 * S), line, font=cf, fill=t["ink2"])
    y += fh

    return canvas.crop((0, 0, W, y))
