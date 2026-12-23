"""Board Game Library — Tkinter GUI."""
from __future__ import annotations

import math
import os
import random
import re
import shutil
import sys
import threading
import time
import tkinter as tk
import traceback
from datetime import datetime
from pathlib import Path
from tkinter import filedialog, messagebox, simpledialog, ttk
from tkinter import font as tkfont
try:
    from tkcalendar import DateEntry as _DateEntry
    _HAVE_CAL = True
except ImportError:
    _HAVE_CAL = False
from typing import Optional

from PIL import Image, ImageDraw, ImageFont, ImageTk

import bgg
import config
import db
import play_stats
import recap_card
import recap_stats

# ── Secure credential storage ─────────────────────────────────────────────────
# Layered approach:
#   1. Windows DPAPI via ctypes  — no external libs, works in any .exe build
#   2. keyring (if installed)    — also uses DPAPI under the hood on Windows
# The DPAPI-encrypted blob is stored in DATA_DIR/creds so it survives restarts.

def _dpapi_encrypt(text: str) -> Optional[str]:
    """Encrypt *text* with Windows DPAPI (user-scoped). Returns base64 string."""
    try:
        import ctypes, ctypes.wintypes, base64 as _b64  # noqa: PLC0415
        class _BLOB(ctypes.Structure):
            _fields_ = [("cbData", ctypes.wintypes.DWORD),
                        ("pbData", ctypes.POINTER(ctypes.c_char))]
        raw   = text.encode("utf-8")
        inp   = _BLOB(len(raw), ctypes.cast(ctypes.c_char_p(raw),
                                             ctypes.POINTER(ctypes.c_char)))
        out   = _BLOB()
        ok    = ctypes.windll.Crypt32.CryptProtectData(
                    ctypes.byref(inp), None, None, None, None, 0, ctypes.byref(out))
        if ok:
            result = ctypes.string_at(out.pbData, out.cbData)
            ctypes.windll.Kernel32.LocalFree(out.pbData)
            return _b64.b64encode(result).decode()
    except Exception:
        pass
    return None

def _dpapi_decrypt(blob: str) -> Optional[str]:
    """Decrypt a DPAPI blob produced by _dpapi_encrypt."""
    try:
        import ctypes, ctypes.wintypes, base64 as _b64  # noqa: PLC0415
        class _BLOB(ctypes.Structure):
            _fields_ = [("cbData", ctypes.wintypes.DWORD),
                        ("pbData", ctypes.POINTER(ctypes.c_char))]
        raw   = _b64.b64decode(blob)
        inp   = _BLOB(len(raw), ctypes.cast(ctypes.c_char_p(raw),
                                             ctypes.POINTER(ctypes.c_char)))
        out   = _BLOB()
        ok    = ctypes.windll.Crypt32.CryptUnprotectData(
                    ctypes.byref(inp), None, None, None, None, 0, ctypes.byref(out))
        if ok:
            result = ctypes.string_at(out.pbData, out.cbData).decode("utf-8")
            ctypes.windll.Kernel32.LocalFree(out.pbData)
            return result
    except Exception:
        pass
    return None

# Path for the DPAPI-encrypted credential file
_CREDS_PATH: Optional[Path] = None  # set after paths module is loaded

def _creds_file() -> Optional[Path]:
    global _CREDS_PATH
    if _CREDS_PATH is None:
        try:
            from paths import DATA_DIR  # noqa: PLC0415
            _CREDS_PATH = DATA_DIR / "creds"
        except Exception:
            pass
    return _CREDS_PATH

def _kr_get_password() -> str:
    """Read the BGG password from the DPAPI-encrypted credential file."""
    try:
        cf = _creds_file()
        if cf and cf.exists():
            blob = cf.read_text(encoding="utf-8").strip()
            pwd  = _dpapi_decrypt(blob)
            if pwd:
                return pwd
    except Exception:
        pass
    # Fallback: try keyring if available
    try:
        import keyring as _kr  # noqa: PLC0415
        return _kr.get_password("BoardGameLibrary", "bgg_password") or ""
    except Exception:
        pass
    return ""

def _kr_set_password(pwd: str) -> None:
    """Write the BGG password to the DPAPI-encrypted credential file."""
    try:
        cf = _creds_file()
        if cf is not None:
            if pwd:
                blob = _dpapi_encrypt(pwd)
                if blob:
                    cf.write_text(blob, encoding="utf-8")
                    return
            else:
                if cf.exists():
                    cf.unlink()
                return
    except Exception:
        pass
    # Fallback: keyring
    try:
        import keyring as _kr  # noqa: PLC0415
        if pwd:
            _kr.set_password("BoardGameLibrary", "bgg_password", pwd)
        else:
            try: _kr.delete_password("BoardGameLibrary", "bgg_password")
            except Exception: pass
    except Exception:
        pass
from paths import DATA_DIR, DB_PATH, CONFIG_PATH, IMAGES_DIR
from version import __version__ as APP_VERSION


def _resource_path(name: str) -> str:
    """Path to a bundled resource (works in dev and in a PyInstaller bundle)."""
    base = getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__)))
    return os.path.join(base, name)

THUMB_SIZE = (240, 240)
# Card size presets: card_w, cover_h, title font pt, sub-text font pt, wrap px
_CARD_SIZES = {
    "sm": {"card_w": 180, "cover_h": 120, "title": 12, "sub": 10, "wrap": 155},
    "md": {"card_w": 260, "cover_h": 200, "title": 16, "sub": 13, "wrap": 210},
    "lg": {"card_w": 340, "cover_h": 260, "title": 18, "sub": 14, "wrap": 285},
}
PLACEHOLDER_BG = "#EAEEF2"  # C_LINE_100 — defined before color tokens
APP_CREATED   = "May 5, 2026"
APP_AUTHOR    = "Ballewcifer"
APP_CONTACT   = "ballewcifer@gmail.com"



def _open_url(url: str) -> None:
    """Open a URL in the system default browser.

    Uses os.startfile on Windows (most reliable from a PyInstaller bundle),
    'open' on macOS, and 'xdg-open' on Linux.
    """
    try:
        if sys.platform == "win32":
            os.startfile(url)
        elif sys.platform == "darwin":
            import subprocess
            subprocess.Popen(["open", url])
        else:
            import subprocess
            subprocess.Popen(["xdg-open", url])
    except Exception:
        pass

# ── Collection status filter (BGG's own/wishlist/fortrade/etc. flags) ────────
# "All" is the default view so newly synced wishlist / for-trade items aren't
# hidden (matches the mobile app). "Owned" narrows to own=1 only. The rest map
# 1:1 to bgg.STATUS_FLAGS via their label.
_COLLECTION_STATUS_LABELS = ["All", "Owned"] + [
    bgg.STATUS_LABELS[f] for f in bgg.STATUS_FLAGS if f != "own"
]
_COLLECTION_STATUS_LABEL_TO_FLAG = {v: k for k, v in bgg.STATUS_LABELS.items()}


def _collection_status_params(labels) -> Optional[list[str]]:
    """Map a set of _COLLECTION_STATUS_LABELS selections to db.list_games()'s
    `status` kwarg (a list — see db._status_where() for the combining rules)."""
    if not labels:
        return None   # no selection — db.list_games() falls back to owned_only=True
    out = []
    for label in labels:
        if label == "Owned":
            out.append("owned")
        elif label == "All":
            out.append("all")
        else:
            flag = _COLLECTION_STATUS_LABEL_TO_FLAG.get(label)
            if flag:
                out.append(flag)
    return out or None

# ── Design system tokens (design-tokens.json) ────────────────────────────────
# Brand / navy
C_NAVY_900 = "#0E2A47"   # header / top bar
C_NAVY_800 = "#13395F"   # tab strip
C_NAVY_700 = "#1B4B79"
# Action blue
C_BLUE_600 = "#1366C9"   # primary buttons, links, focus ring
C_BLUE_700 = "#0F52A3"   # hover
C_BLUE_800 = "#0B3F80"   # pressed
C_BLUE_050 = "#E7F0FB"   # tints / selected row bg
# Neutrals
C_INK_900  = "#16202B"   # primary text
C_INK_600  = "#51606E"   # secondary text
C_INK_500  = "#6B7785"   # muted / icons
C_LINE_200 = "#D9E0E7"   # borders
C_LINE_100 = "#EAEEF2"   # hairlines
C_SURFACE  = "#FFFFFF"   # card surface
C_BG       = "#F4F6F8"   # app canvas
# Status
C_OK_TEXT  = "#1E6E32";  C_OK_BG  = "#E6F4EA";  C_OK_SOLID  = "#2E7D32"
C_WN_TEXT  = "#8A5300";  C_WN_BG  = "#FFF3E0";  C_WN_SOLID  = "#B26A00"
C_DR_TEXT  = "#B3261E";  C_DR_BG  = "#FCEBEA";  C_DR_SOLID  = "#C62828"
# Star / favorite
C_STAR_TEXT = "#B07A00"; C_STAR_FILL = "#F2A900"

# Aliases so existing code that references the old names keeps working
C_NAVY  = C_NAVY_900
C_BLUE  = C_BLUE_600
C_SKY   = C_BLUE_050
C_PALE  = C_LINE_100
C_WHITE = C_SURFACE
C_TEXT  = C_INK_900
C_GOLD  = C_STAR_FILL

# ── UI colour themes ─────────────────────────────────────────────────────────
# Each theme overrides only the brand family (dark app-bar/tab base + accent);
# neutrals, status, and star colours stay constant so contrast is preserved.
THEMES: dict = {
    "Classic Navy": {"navy900": "#0E2A47", "navy800": "#13395F", "navy700": "#1B4B79",
                     "blue600": "#1366C9", "blue700": "#0F52A3", "blue800": "#0B3F80", "blue050": "#E7F0FB"},
    "Ocean":        {"navy900": "#0A2A43", "navy800": "#0E3D5F", "navy700": "#12527E",
                     "blue600": "#1070AF", "blue700": "#0D5C90", "blue800": "#0A4A74", "blue050": "#E4F1FB"},
    "Teal":         {"navy900": "#0B2E33", "navy800": "#10464D", "navy700": "#155E67",
                     "blue600": "#0C7782", "blue700": "#095F68", "blue800": "#074A51", "blue050": "#E4F4F5"},
    "Forest":       {"navy900": "#10331F", "navy800": "#16492C", "navy700": "#1C5E39",
                     "blue600": "#1C7C44", "blue700": "#166235", "blue800": "#114C29", "blue050": "#E6F4EA"},
    "Slate":        {"navy900": "#1C2530", "navy800": "#2A3744", "navy700": "#384857",
                     "blue600": "#3D6FA5", "blue700": "#305885", "blue800": "#244468", "blue050": "#E9EFF6"},
    "Indigo":       {"navy900": "#1A1F4E", "navy800": "#262C6E", "navy700": "#33398E",
                     "blue600": "#3D47C4", "blue700": "#30389B", "blue800": "#252C79", "blue050": "#E9EAF9"},
    "Purple":       {"navy900": "#2A1240", "navy800": "#3E1B5E", "navy700": "#52247B",
                     "blue600": "#7A33C9", "blue700": "#5F28A0", "blue800": "#491E7C", "blue050": "#F0E9FB"},
    "Burgundy":     {"navy900": "#3A1220", "navy800": "#561B2F", "navy700": "#73243E",
                     "blue600": "#B3264C", "blue700": "#8E1E3D", "blue800": "#6E172F", "blue050": "#FBE9EE"},
    "Crimson":      {"navy900": "#3F0F15", "navy800": "#5E171F", "navy700": "#7D202B",
                     "blue600": "#C62434", "blue700": "#9C1C29", "blue800": "#79151F", "blue050": "#FBE8EA"},
    "Bronze":       {"navy900": "#3A2A0E", "navy800": "#574016", "navy700": "#74561E",
                     "blue600": "#8B6520", "blue700": "#70501A", "blue800": "#563F14", "blue050": "#F7EFDF"},
    # Accessible: maximum contrast (black bar + vivid blue accent)
    "High Contrast":     {"navy900": "#000000", "navy800": "#1A1A1A", "navy700": "#333333",
                          "blue600": "#0B57D0", "blue700": "#0842A0", "blue800": "#063078", "blue050": "#E8F0FE"},
    # Accessible: Okabe-Ito blue — distinguishable for common colour blindness
    "Colour-blind Safe": {"navy900": "#00344A", "navy800": "#004C6B", "navy700": "#00638C",
                          "blue600": "#0072B2", "blue700": "#005B8F", "blue800": "#00466E", "blue050": "#E1F0F8"},
}

# Per-theme extras (identical values on mobile): header/tab-strip/status bars use the
# theme's own mid-tone, four dashboard card colours from a neighbouring-hue family, an accent
# stripe under the header, and a canvas/border tint from the theme hue.
THEME_EXTRA: dict = {
    "Classic Navy": {"hdr": "#1B4B79", "ftr": "#1B4B79", "cards": ("#1B4B79", "#5B55CD", "#226F72", "#8D3EC6"),
                    "stripe": "#6C5AE2", "bg": "#F3F6F9", "line100": "#EAEDF0", "line200": "#D6DBE1"},
    "Ocean": {"hdr": "#12527E", "ftr": "#12527E", "cards": ("#12527E", "#4D5ACB", "#21726A", "#7F46C9"),
             "stripe": "#5A5CE2", "bg": "#F3F7F9", "line100": "#EAEEF0", "line200": "#D6DCE1"},
    "Teal": {"hdr": "#155E67", "ftr": "#155E67", "cards": ("#155E67", "#3467B2", "#217352", "#6455CE"),
            "stripe": "#5A86E2", "bg": "#F3F8F9", "line100": "#EAF0F0", "line200": "#D6E0E1"},
    "Forest": {"hdr": "#1C5E39", "ftr": "#1C5E39", "cards": ("#1C5E39", "#2E706B", "#357430", "#3B6A91"),
              "stripe": "#5AE1E2", "bg": "#F3F9F6", "line100": "#EAF0ED", "line200": "#D6E1DA"},
    "Slate": {"hdr": "#384857", "ftr": "#384857", "cards": ("#384857", "#5E5CB2", "#346E6F", "#8250AA"),
             "stripe": "#685AE2", "bg": "#F3F6F9", "line100": "#EAEDF0", "line200": "#D6DBE1"},
    "Indigo": {"hdr": "#33398E", "ftr": "#33398E", "cards": ("#33398E", "#7952AD", "#416B8B", "#954899"),
              "stripe": "#9F5AE2", "bg": "#F3F4F9", "line100": "#EAEAF0", "line200": "#D6D6E1"},
    "Purple": {"hdr": "#52247B", "ftr": "#52247B", "cards": ("#52247B", "#9A449C", "#5C5EB8", "#A34775"),
              "stripe": "#E25ADA", "bg": "#F6F3F9", "line100": "#EDEAF0", "line200": "#DBD6E1"},
    "Burgundy": {"hdr": "#73243E", "ftr": "#73243E", "cards": ("#73243E", "#99523D", "#A4428D", "#75642F"),
                "stripe": "#E2855A", "bg": "#F9F3F5", "line100": "#F0EAEC", "line200": "#E1D6D9"},
    "Crimson": {"hdr": "#7D202B", "ftr": "#7D202B", "cards": ("#7D202B", "#915A36", "#A73E7D", "#6C6728"),
               "stripe": "#E29C5A", "bg": "#F9F3F4", "line100": "#F0EAEB", "line200": "#E1D6D7"},
    "Bronze": {"hdr": "#74561E", "ftr": "#74561E", "cards": ("#74561E", "#636C2D", "#9E4F42", "#44702F"),
              "stripe": "#C4E25A", "bg": "#F9F7F3", "line100": "#F0EEEA", "line200": "#E1DDD6"},
    "High Contrast": {"hdr": "#333333", "ftr": "#333333", "cards": ("#000000", "#1C5F4D", "#5F1C48", "#824517"),
                     "stripe": "#FFD54F", "bg": "#F5F5F5", "line100": "#E6E6E6", "line200": "#BDBDBD"},
    "Colour-blind Safe": {"hdr": "#00638C", "ftr": "#00638C", "cards": ("#004C6B", "#26826A", "#D02597", "#5F391C"),
                         "stripe": "#5A62E2", "bg": "#F3F7F9", "line100": "#EAEEF0", "line200": "#D6DDE1"},
}

C_HDR = "#1B4B79"; C_FTR = "#1B4B79"; C_STRIPE = "#6C5AE2"
DATE_SAMPLE = "12/31/2026"   # widest date as shown in tables, for sizing date columns
C_CARDS = ("#1B4B79", "#5B55CD", "#226F72", "#8D3EC6")


def _mix(hex_a: str, hex_b: str, t: float) -> str:
    """Blend hex_a toward hex_b by t (0..1)."""
    a = [int(hex_a[i:i + 2], 16) for i in (1, 3, 5)]
    b = [int(hex_b[i:i + 2], 16) for i in (1, 3, 5)]
    return "#%02X%02X%02X" % tuple(round(x + (y - x) * t) for x, y in zip(a, b))


def apply_theme(name: str) -> None:
    """Override the brand-colour globals with the named theme (default Classic Navy)."""
    global C_NAVY_900, C_NAVY_800, C_NAVY_700
    global C_BLUE_600, C_BLUE_700, C_BLUE_800, C_BLUE_050
    global C_NAVY, C_BLUE, C_SKY
    global C_HDR, C_FTR, C_STRIPE, C_CARDS, C_BG, C_LINE_100, C_LINE_200, C_PALE
    t = THEMES.get(name) or THEMES["Classic Navy"]
    C_NAVY_900, C_NAVY_800, C_NAVY_700 = t["navy900"], t["navy800"], t["navy700"]
    C_BLUE_600, C_BLUE_700, C_BLUE_800, C_BLUE_050 = (
        t["blue600"], t["blue700"], t["blue800"], t["blue050"])
    C_NAVY, C_BLUE, C_SKY = C_NAVY_900, C_BLUE_600, C_BLUE_050
    x = THEME_EXTRA.get(name) or THEME_EXTRA["Classic Navy"]
    C_HDR, C_FTR, C_STRIPE, C_CARDS = x["hdr"], x["ftr"], x["stripe"], x["cards"]
    C_BG, C_LINE_100, C_LINE_200 = x["bg"], x["line100"], x["line200"]
    C_PALE = C_LINE_100


_ORDINALS = {
    "First": "1st", "Second": "2nd", "Third": "3rd", "Fourth": "4th",
    "Fifth": "5th", "Sixth": "6th", "Seventh": "7th", "Eighth": "8th",
    "first": "1st", "second": "2nd", "third": "3rd", "fourth": "4th",
    "fifth": "5th", "sixth": "6th", "seventh": "7th", "eighth": "8th",
}
_ORDINAL_RE = re.compile(r"\b(" + "|".join(_ORDINALS) + r")\b")


def _shorten(text: str) -> str:
    """Replace spelled-out ordinals with compact numeral forms to save card space."""
    return _ORDINAL_RE.sub(lambda m: _ORDINALS[m.group()], text)


def fmt_players(min_p: Optional[int], max_p: Optional[int]) -> str:
    if not min_p and not max_p:
        return "?"
    if min_p == max_p or not max_p:
        return f"{min_p}"
    if not min_p:
        return f"up to {max_p}"
    return f"{min_p}–{max_p}"


def fmt_time(minp: Optional[int], maxp: Optional[int], avg: Optional[int]) -> str:
    if minp and maxp and minp != maxp:
        return f"{minp}–{maxp} min"
    if avg:
        return f"{avg} min"
    if minp:
        return f"{minp} min"
    return "?"


def days_between(start: str, end: str):
    """Whole days from one ISO date or timestamp to another, or "" if unknown."""
    try:
        return (datetime.fromisoformat(end[:10]) - datetime.fromisoformat(start[:10])).days
    except (TypeError, ValueError):
        return ""


def fmt_date(iso: Optional[str]) -> str:
    if not iso:
        return ""
    try:
        return datetime.fromisoformat(iso).strftime("%m/%d/%Y")
    except ValueError:
        return iso


def play_summary_text(count: int, first: Optional[str], last: Optional[str],
                      compact: bool = False) -> str:
    """Human line for a game's play history (see db.play_summary)."""
    if not count:
        return "Not played yet"
    times = f"Played {count} time{'s' if count != 1 else ''}"
    if compact:
        return f"{times} · last {fmt_date(last)}"
    return f"{times} · last {fmt_date(last)} · first {fmt_date(first)}"


class _AutocompleteEntry(ttk.Entry):
    """Entry widget that shows a dropdown of suggestions as the user types.

    Supports comma-separated values: pressing a suggestion replaces only the
    *last* comma-delimited token, so Players can be entered as
    "Alice, Bob, ..." with autocomplete on each name.
    """

    _MAX_VISIBLE = 12  # rows shown in the dropdown before it stops growing

    def __init__(self, parent, suggestions: list[str], on_select=None, multi: bool = False, **kwargs):
        self._suggestions = suggestions
        self._on_select = on_select
        self._multi = multi  # checkbox multi-pick (e.g. Players) instead of type-and-replace
        self._check_vars: dict[str, tk.BooleanVar] = {}
        self._check_frame: Optional[tk.Frame] = None
        self._var: tk.StringVar = kwargs.pop("textvariable", tk.StringVar())
        super().__init__(parent, textvariable=self._var, **kwargs)
        self._popup: Optional[tk.Toplevel] = None
        self._lb:    Optional[tk.Listbox]  = None
        self._var.trace_add("write", self._on_change)
        self.bind("<FocusOut>", lambda e: self.after(150, self._hide))
        self.bind("<Escape>",   lambda e: self._hide())
        self.bind("<Down>",     self._focus_lb)
        self.bind("<Return>",   self._commit)
        if self._multi:
            # Clicking (or tabbing) in always shows every name as a checklist — not just when
            # the field is empty — so you can review/add/remove picks, not just append.
            self.bind("<FocusIn>",  lambda e: self._show_checklist())
            self.bind("<Button-1>", lambda e: self._show_checklist())
            # A click on blank dialog space doesn't move keyboard focus in Tk (there's no
            # widget there to take it), so <FocusOut> never fires and the checklist stays
            # open. Catch it explicitly: any click in the dialog that lands outside the entry
            # and the popup itself closes the checklist.
            self.winfo_toplevel().bind("<Button-1>", self._on_toplevel_click, add="+")
        else:
            # Clicking into (or tabbing into) an empty field shows every option, like a picker —
            # not just once you start typing.
            self.bind("<FocusIn>",  self._show_all_if_empty)
            self.bind("<Button-1>", self._show_all_if_empty)

    @property
    def var(self) -> tk.StringVar:
        return self._var

    def set_suggestions(self, suggestions: list[str]) -> None:
        self._suggestions = suggestions

    def _last_token(self) -> str:
        text = self._var.get()
        return text.rsplit(",", 1)[-1].strip()

    def _on_change(self, *_) -> None:
        if self._multi:
            # The checklist manages the popup itself (see _apply_checklist); typing here is
            # just direct text editing (e.g. adding someone not in the list) and shouldn't
            # pop up the single-pick listbox on top of/instead of the checklist.
            return
        token = self._last_token()
        if not token:
            self._hide()
            return
        # A common short query (e.g. one letter) can substring-match most of the list; without
        # ranking, whichever 12 happened to sort first alphabetically won — often not what was
        # actually being typed. Names/titles starting with the query come first.
        token_l = token.lower()
        starts = sorted(s for s in self._suggestions if s.lower().startswith(token_l))
        contains = sorted(
            s for s in self._suggestions
            if token_l in s.lower() and not s.lower().startswith(token_l))
        matches = starts + contains
        if matches:
            self._show(matches)
        else:
            self._hide()

    def _show(self, matches: list[str]) -> None:
        if self._popup is None:
            self._popup = tk.Toplevel(self)
            self._popup.wm_overrideredirect(True)
            self._popup.wm_attributes("-topmost", True)
            frame = tk.Frame(self._popup, relief="solid", borderwidth=1)
            frame.pack(fill="both", expand=True)
            self._lb = tk.Listbox(
                frame, selectmode="single",
                font=("Segoe UI", 9), activestyle="none",
                selectbackground=C_BLUE, selectforeground=C_WHITE,
                relief="flat", borderwidth=0, highlightthickness=0,
            )
            sb = ttk.Scrollbar(frame, orient="vertical", command=self._lb.yview)
            self._lb.configure(yscrollcommand=sb.set)
            self._lb.pack(side="left", fill="both", expand=True)
            sb.pack(side="right", fill="y")
            self._lb.bind("<ButtonRelease-1>", self._pick)
            self._lb.bind("<Return>",          self._pick)
            self._lb.bind("<FocusOut>",        lambda e: self.after(150, self._hide))

        self._lb.delete(0, "end")
        # Every match is inserted, even past what's visible at once — the window below only
        # caps the *visible height* at _MAX_VISIBLE rows; the rest are reachable by scrolling
        # or the arrow keys, not silently dropped (which is what capped-at-insert used to do).
        for m in matches:
            self._lb.insert("end", m)

        count = min(len(matches), self._MAX_VISIBLE)
        x = self.winfo_rootx()
        y = self.winfo_rooty() + self.winfo_height()
        w = max(self.winfo_width(), 200)
        # 24px/row (not 22) plus a few px of slack for the popup's own border — at exactly
        # 22px/row a single match had no room left and the text clipped at the bottom.
        self._popup.wm_geometry(f"{w}x{count * 24 + 4}+{x}+{y}")
        self._popup.deiconify()
        self._popup.lift()

    def _hide(self, *_) -> None:
        if self._popup:
            self._popup.withdraw()

    def _focus_lb(self, event=None) -> None:
        if self._lb and self._lb.size():
            self._lb.focus_set()
            self._lb.selection_set(0)

    def _pick(self, event=None) -> None:
        if not self._lb:
            return
        sel = self._lb.curselection()
        if not sel:
            return
        picked = self._lb.get(sel[0])
        current = self._var.get()
        if "," in current:
            prefix = current.rsplit(",", 1)[0].rstrip() + ", "
        else:
            prefix = ""
        self._var.set(prefix + picked)
        self.icursor("end")
        self._hide()
        self.focus_set()
        if self._on_select:
            self._on_select()

    def _commit(self, event=None) -> None:
        """Enter pressed in the entry itself (not the dropdown) — e.g. a name/game was
        typed out in full rather than picked from the list."""
        self._hide()
        if self._on_select:
            self._on_select()

    def _show_all_if_empty(self, event=None) -> None:
        if not self._last_token() and self._suggestions:
            self._show(self._suggestions)

    def _on_toplevel_click(self, event) -> None:
        if self._popup is None or not self._popup.winfo_exists():
            return
        w = event.widget
        # A click on the entry itself, or anywhere inside the checklist popup, isn't "outside".
        if w is self:
            return
        try:
            if str(w).startswith(str(self._popup)):
                return
        except tk.TclError:
            pass
        self._hide()

    def _show_checklist(self) -> None:
        """Multi-select popup: every suggestion as a checkbox, pre-checked from whoever's
        already in the comma-separated text. Stays open across multiple picks — it's only
        closed by clicking away, Escape, or the Done button."""
        if not self._suggestions:
            return
        current = {p.strip().lower() for p in self._var.get().split(",") if p.strip()}

        if self._popup is None:
            self._popup = tk.Toplevel(self)
            self._popup.wm_overrideredirect(True)
            self._popup.wm_attributes("-topmost", True)
            outer = tk.Frame(self._popup, bg=C_WHITE, relief="solid", borderwidth=1)
            outer.pack(fill="both", expand=True)
            ttk.Button(outer, text="Done", command=self._hide).pack(side="bottom", fill="x")
            # A Frame of Checkbuttons can't scroll on its own — put it in a Canvas, the usual
            # Tk way to get a scrollable region — so a long friends/tags list beyond
            # _MAX_VISIBLE rows is reachable, not silently cut off.
            check_canvas = tk.Canvas(outer, bg=C_WHITE, highlightthickness=0)
            sb = ttk.Scrollbar(outer, orient="vertical", command=check_canvas.yview)
            check_canvas.configure(yscrollcommand=sb.set)
            sb.pack(side="right", fill="y")
            check_canvas.pack(side="left", fill="both", expand=True)
            self._check_canvas = check_canvas
            self._check_frame = tk.Frame(check_canvas, bg=C_WHITE)
            check_win = check_canvas.create_window((0, 0), window=self._check_frame, anchor="nw")
            self._check_frame.bind("<Configure>",
                lambda e: check_canvas.configure(scrollregion=check_canvas.bbox("all")))
            check_canvas.bind("<Configure>",
                lambda e: check_canvas.itemconfigure(check_win, width=e.width))
            check_canvas.bind("<MouseWheel>",
                lambda e: check_canvas.yview_scroll(int(-e.delta / 120), "units"))

        for w in self._check_frame.winfo_children():
            w.destroy()
        self._check_vars = {}
        rows = self._suggestions
        for name in rows:
            var = tk.BooleanVar(value=name.strip().lower() in current)
            self._check_vars[name] = var
            cb = tk.Checkbutton(
                self._check_frame, text=name, variable=var, anchor="w",
                font=("Segoe UI", 9), bg=C_WHITE, activebackground=C_WHITE,
                highlightthickness=0, command=self._apply_checklist,
            )
            cb.pack(fill="x")
            # Same reason as the game-card fix: the canvas's own MouseWheel binding only
            # fires with the pointer directly over it, not over a Checkbutton filling the row.
            cb.bind("<MouseWheel>",
                    lambda e: self._check_canvas.yview_scroll(int(-e.delta / 120), "units"))

        count = min(len(rows), self._MAX_VISIBLE)
        x = self.winfo_rootx()
        y = self.winfo_rooty() + self.winfo_height()
        w = max(self.winfo_width(), 220)
        # Same 24px/row fix as the plain listbox popup — a Checkbutton row needs a bit more
        # room than 22px too, or the last row's text clips at the bottom. Capped at
        # _MAX_VISIBLE rows tall regardless of how many there are — the rest scroll into view.
        self._popup.wm_geometry(f"{w}x{count * 24 + 34}+{x}+{y}")
        self._popup.deiconify()
        self._popup.lift()

    def _apply_checklist(self) -> None:
        picked = [name for name in self._suggestions if self._check_vars.get(name) and self._check_vars[name].get()]
        self._var.set(", ".join(picked))
        self.icursor("end")
        if self._on_select:
            self._on_select()


def _date_entry(parent, textvariable: tk.StringVar, width: int = 12, **kw):
    """Return a tkcalendar DateEntry if available, else a plain ttk.Entry.

    Either way the widget reads/writes YYYY-MM-DD through *textvariable*.
    NOTE: Do NOT pass textvariable to DateEntry — it confuses the internal
    date parser. Instead we initialise via set_date() and keep the var in
    sync through event bindings.
    """
    if _HAVE_CAL:
        from datetime import date as _date

        de = _DateEntry(parent, date_pattern="mm/dd/yyyy", width=width, **kw)

        # Initialise from the StringVar's current value
        initial = textvariable.get()
        try:
            y, m, d = map(int, initial.split("-"))
            de.set_date(_date(y, m, d))
        except Exception:
            pass  # Leave as today's date

        # Keep StringVar in sync whenever the user picks a date or leaves the field
        def _sync(*_):
            try:
                textvariable.set(de.get_date().strftime("%Y-%m-%d"))
            except Exception:
                pass

        de.bind("<<DateEntrySelected>>", _sync)
        de.bind("<FocusOut>", _sync)

        # A dialog with a date field is usually opened with grab_set() (true modal — clicks on
        # the main window behind it are blocked). tkcalendar's drop-down calendar is its own
        # separate Toplevel popup, and under someone ELSE's active grab its month-navigation
        # arrows can misread a click on them as "focus left the calendar" and close the whole
        # thing instead of turning the page — this was never exercised before, since the
        # calendar silently never worked pre-tkcalendar-bundling. Release the dialog's grab
        # for exactly as long as the calendar is open, then restore it once it closes.
        top = parent.winfo_toplevel()
        _orig_drop_down = de.drop_down
        def _drop_down_without_grab_conflict():
            had_grab = top.grab_current() is top
            if had_grab:
                top.grab_release()
            _orig_drop_down()
            if had_grab:
                def _restore_grab(event=None):
                    try:
                        if top.winfo_exists():
                            top.grab_set()
                    except tk.TclError:
                        pass
                de._top_cal.bind("<Unmap>", _restore_grab, add="+")
        de.drop_down = _drop_down_without_grab_conflict
        return de
    else:
        return ttk.Entry(parent, textvariable=textvariable, width=width, **kw)


class App(tk.Tk):
    # ── Design-system type ramp (Tkinter pt sizes, tuned per Implementation Notes) ──
    FONT_FAMILY = "Segoe UI"
    FONTS = {
        "display":     ("Segoe UI", 22, "bold"),   # app header
        "title":       ("Segoe UI", 19, "bold"),   # section / dialog titles (prototype: 19px)
        "card_title":  ("Segoe UI", 16, "bold"),   # game name on a card (prototype: 16px)
        "card_year":   ("Segoe UI", 13),           # year below card title (prototype: 13px)
        "card_specs":  ("Segoe UI", 13),           # players/time specs (prototype: 13.5→13 in Tk)
        "card_bestat": ("Segoe UI", 13, "bold"),   # best-at line
        "body":        ("Segoe UI", 11),           # general body text
        "body_strong": ("Segoe UI", 11, "bold"),
        "control":     ("Segoe UI", 11, "bold"),   # button text
        "label":       ("Segoe UI", 12, "bold"),   # UPPERCASE filter labels (prototype: 12px)
        "chip":        ("Segoe UI", 13, "bold"),   # active-filter chips (prototype: 13px)
        "meta":        ("Segoe UI", 14),           # count / sort row (prototype: 14px)
    }

    # Gradient palette for cover placeholders (inspired by prototype game colours)
    _COVER_PALETTES = [
        ("#7B341E", "#C05621"),  # rust-orange
        ("#553C9A", "#9F7AEA"),  # purple
        ("#975A16", "#D69E2E"),  # amber-gold
        ("#1A365D", "#4299E1"),  # deep blue
        ("#276749", "#48BB78"),  # forest green
        ("#822727", "#E53E3E"),  # crimson
        ("#285E61", "#38B2AC"),  # teal
        ("#322659", "#6B46C1"),  # indigo
        ("#0E2A47", "#1B4B79"),  # navy (design-system)
        ("#7B2D00", "#C05621"),  # burnt sienna
        ("#1A202C", "#4A5568"),  # charcoal
        ("#3C1A54", "#805AD5"),  # violet
    ]
    # ── Spacing scale — multiples of 4 (design-tokens.json) ──
    SP = {"xs": 4, "sm": 8, "md": 12, "lg": 16, "xl": 24}

    def __init__(self) -> None:
        super().__init__()
        self.title("Board Game Library")

        # ── DPI scaling ───────────────────────────────────────────────────────
        # The process is marked DPI-aware (see __main__), so the display now
        # reports its true DPI. Scale Tk's point→pixel factor and our fixed
        # pixel dimensions to that DPI so the whole UI renders crisp and at the
        # right physical size (instead of being bitmap-stretched and blurry).
        try:
            self._ui_scale = max(1.0, self.winfo_fpixels("1i") / 96.0)
        except Exception:
            self._ui_scale = 1.0
        try:
            self.tk.call("tk", "scaling", self.winfo_fpixels("1i") / 72.0)
        except Exception:
            pass
        if self._ui_scale > 1.01:
            self._scale_ui_constants(self._ui_scale)

        sc = self._ui_scale
        # Open at the scaled default size, but never larger than the screen.
        w = min(round(1280 * sc), self.winfo_screenwidth()  - 40)
        h = min(round(720 * sc),  self.winfo_screenheight() - 80)
        self.geometry(f"{w}x{h}")
        self.minsize(min(round(980 * sc), w), min(round(560 * sc), h))

        # Window / title-bar icon (also inherited by Toplevel dialogs via
        # default=…). iconbitmap covers the title bar; the taskbar icon is set
        # separately below with a DPI-correct size because Tk hands Windows a
        # fixed ~32px icon that gets upscaled (blurry) on high-DPI taskbars.
        try:
            if sys.platform == "win32":
                self.iconbitmap(default=_resource_path("icon.ico"))
        except Exception:
            pass
        # Set a crisp, DPI-sized taskbar icon via the Win32 API once the
        # top-level window actually exists (deferred to the event loop).
        if sys.platform == "win32":
            self.after(400, self._apply_win_taskbar_icon)

        db.snapshot_before_upgrade(APP_VERSION)     # keep a copy of the library before a new version touches it
        db.init_db()
        IMAGES_DIR.mkdir(parents=True, exist_ok=True)
        self.settings = config.load()
        # Migrate any plaintext password left by older versions — move to keychain
        if _stale_pwd := self.settings.pop("bgg_password", None):
            _kr_set_password(_stale_pwd)
            config.save(self.settings)
        # Backfill: an existing single-collection library becomes one named collection
        with db.connect() as c:
            db.ensure_collection_migration(
                c,
                default_username=self.settings.get("bgg_username", ""),
                default_name=self.settings.get("bgg_username", "") or "My Collection",
            )
            # One-time: the old claimed_member_id (a Friend) becomes
            # claimed_bgg_username (the BGG username of the claimed collection).
            if db.migrate_claimed_member(c, self.settings):
                config.save(self.settings)
        self._image_cache:    dict[str, ImageTk.PhotoImage] = {}
        self._gradient_cache: dict[int, ImageTk.PhotoImage] = {}  # palette_idx → gradient
        self._placeholder_img: Optional[ImageTk.PhotoImage] = None
        self._search_after_id: Optional[str] = None
        self._view_mode: str = self.settings.get("view_mode", "cards")
        self._card_size: str = self.settings.get("card_size", "md")
        self._sort_col: Optional[str] = None
        self._sort_rev: bool = False
        self._tv_sort_state: dict = {}   # id(treeview) -> (col, reverse) for _make_sortable()
        self._tv_rawdata: dict = {}      # id(treeview) -> {iid: {col: real_sort_key}}, for columns
                                          # whose displayed text isn't itself sortable (e.g. a
                                          # combined "First Last" column sorted by last name, or a
                                          # US-format date column sorted by its underlying ISO value)
        self._table_games: list = []
        self._card_games: list = []      # full ordered list backing the card view
        self._cards_rendered: int = 0    # how many card widgets are built (batched)
        self._card_open_loans: dict = {}
        self._card_play_counts: dict = {}
        self._lazy_generation: int = 0   # incremented each refresh to cancel stale loaders
        # ── multi-collection state ──
        self._active_collection: Optional[int] = None   # None = "All"
        self._compare_mode: str = "off"                 # off | shared | only | diff
        self._compare_other: Optional[int] = None
        self._collections: list = []                    # cached collection rows
        self._gc_map: dict = {}                          # {game_id: {collection_id,...}}
        self._claimed_collection_id = None               # collection id of claimed_bgg_username (None = no claim)
        self._collection_sig = None                     # rebuild guard for the tab bar

        apply_theme(self.settings.get("ui_theme", "Classic Navy"))
        self.configure(bg=C_BG)          # grey canvas so white cards separate visually
        self._apply_style()
        self._build_menubar()
        self._build_header()
        self._build_tabs()   # toolbar now built inside _build_games_tab()
        self._build_status_bar()

        self.refresh_all()

        # Show first-run setup guide if this is a fresh install
        if not self.settings.get("welcome_shown"):
            self.after(300, self._show_welcome_dialog)

        # BGG sync is manual — use Library → Sync from BGG…

    # ---------- first-run welcome ----------

    def _show_welcome_dialog(self) -> None:
        win = tk.Toplevel(self)
        win.title("Welcome to Board Game Library")
        win.resizable(False, False)
        win.transient(self)
        win.configure(bg=C_BG)

        # ── header ────────────────────────────────────────────────────────────
        hdr = tk.Frame(win, bg=C_NAVY, pady=16)
        hdr.pack(fill="x")
        tk.Label(hdr, text="\U0001f3b2", bg=C_NAVY, fg=C_WHITE,
                 font=("Segoe UI", 28)).pack()
        tk.Label(hdr, text="Welcome to Board Game Library!",
                 bg=C_NAVY, fg=C_WHITE,
                 font=("Segoe UI", 14, "bold")).pack(pady=(2, 0))
        tk.Label(hdr, text="Let's get your collection set up.",
                 bg=C_NAVY, fg=C_SKY,
                 font=("Segoe UI", 10)).pack(pady=(2, 0))

        # ── body ──────────────────────────────────────────────────────────────
        body = tk.Frame(win, bg=C_BG, padx=28, pady=16)
        body.pack(fill="both", expand=True)

        def section(parent, number: str, title: str, color=C_NAVY):
            row = tk.Frame(parent, bg=C_BG)
            row.pack(fill="x", pady=(10, 2))
            tk.Label(row, text=number, bg=C_BLUE, fg=C_WHITE,
                     font=("Segoe UI", 10, "bold"),
                     width=3, pady=2).pack(side="left", anchor="n")
            tk.Label(row, text=f"  {title}", bg=C_BG, fg=color,
                     font=("Segoe UI", 10, "bold")).pack(side="left", anchor="w")

        def bullet(parent, text: str):
            row = tk.Frame(parent, bg=C_BG)
            row.pack(fill="x")
            tk.Label(row, text="    •", bg=C_BG, fg=C_TEXT,
                     font=("Segoe UI", 9)).pack(side="left", anchor="n")
            tk.Label(row, text=f"  {text}", bg=C_BG, fg=C_TEXT,
                     font=("Segoe UI", 9), justify="left",
                     wraplength=400).pack(side="left", anchor="w")

        def link_btn(parent, text: str, url: str):
            tk.Button(
                parent, text=f"    ↗  {text}",
                bg=C_BG, fg=C_BLUE, relief="flat", cursor="hand2",
                font=("Segoe UI", 9, "underline"), anchor="w",
                command=lambda u=url: _open_url(u),
            ).pack(anchor="w", padx=(16, 0))

        # ── Step 1 ────────────────────────────────────────────────────────────
        section(body, "1", "Import from BGG  (easiest)")
        bullet(body, 'Use File → Import from BGG… and enter your BGG username.')
        bullet(body, "Your BGG collection must be set to public.")
        link_btn(body, "boardgamegeek.com/collection/user/YOUR_USERNAME",
                 "https://boardgamegeek.com/collection")

        # divider
        tk.Frame(body, bg=C_PALE, height=1).pack(fill="x", pady=(14, 0))
        tk.Label(body, text="  — OR —",
                 bg=C_BG, fg=C_INK_500, font=("Segoe UI", 9, "italic")).pack(anchor="w")
        tk.Frame(body, bg=C_PALE, height=1).pack(fill="x", pady=(0, 4))

        # ── Step 1 alt ────────────────────────────────────────────────────────
        section(body, "1b", "Export your collection as a CSV")
        bullet(body, "Log into BoardGameGeek and open your collection.")
        bullet(body, 'Click the export / download icon → choose CSV format.')
        bullet(body, 'Use File → Import collection CSV… to load it.')
        bullet(body, "Note: your CSV may not include image URLs — use File → Download Images after importing.")

        # ── Step 2 ────────────────────────────────────────────────────────────
        section(body, "2", "You're done!")
        bullet(body, "Browse your games, check them out to members, and log plays.")
        bullet(body, 'Use Library → Add Game… to manually add games not on BGG.')

        # ── footer ────────────────────────────────────────────────────────────
        tk.Frame(win, bg=C_BLUE, height=1).pack(fill="x")
        footer = tk.Frame(win, bg=C_PALE, pady=10, padx=28)
        footer.pack(fill="x")

        def close() -> None:
            self.settings["welcome_shown"] = True
            config.save(self.settings)
            win.destroy()

        tk.Button(
            footer, text="Get Started",
            bg=C_BLUE_600, fg=C_SURFACE,
            activebackground=C_BLUE_700, activeforeground=C_SURFACE,
            relief="flat", font=("Segoe UI", 9, "bold"),
            padx=14, pady=5, cursor="hand2",
            command=close,
        ).pack(side="right")

        win.bind("<Escape>", lambda *_: win.destroy())
        win.grab_set()

    # ---------- style / theme ----------

    def _apply_style(self) -> None:
        """Map the design tokens to ttk.Style.

        Built from scratch off design-tokens.json + the Implementation Notes:
          • clam theme (only theme that honours colour overrides everywhere)
          • type ramp:  Display 22 / Title 15 / Card-title 13 / Body 11 / Label 9-bold
          • spacing scale: 4 / 8 / 12 / 16 / 24
          • one filled primary button; everything else is Ghost / Quiet
        """
        s = ttk.Style(self)
        s.theme_use("clam")   # clam respects colour overrides on all platforms

        FONT = self.FONT_FAMILY

        # ── Global defaults ────────────────────────────────────────────────────
        s.configure(".",
            background=C_BG, foreground=C_INK_900,
            font=self.FONTS["body"])

        # ── Frames ─────────────────────────────────────────────────────────────
        s.configure("TFrame",      background=C_BG)
        s.configure("Card.TFrame",    background=C_SURFACE)
        s.configure("TLabelframe",    background=C_BG)
        s.configure("TLabelframe.Label", background=C_BG, foreground=C_NAVY_900,
                    font=self.FONTS["body_strong"])

        # ── Labels ─────────────────────────────────────────────────────────────
        s.configure("TLabel", background=C_BG, foreground=C_INK_900,
                    font=self.FONTS["body"])
        s.configure("Muted.TLabel",  background=C_BG, foreground=C_INK_500,
                    font=self.FONTS["body"])
        s.configure("Section.TLabel", background=C_BG, foreground=C_NAVY_900,
                    font=self.FONTS["title"])

        # ── Buttons — Primary (the single filled action per context) ───────────
        s.configure("TButton",
            background=C_BLUE_600, foreground=C_SURFACE,
            font=self.FONTS["control"],
            padding=[self.SP["lg"], self.SP["xs"] + 2],
            relief="flat", borderwidth=0,
            focusthickness=3, focuscolor=C_BLUE_700)
        s.map("TButton",
            background=[("pressed", C_BLUE_800), ("active", C_BLUE_700),
                        ("disabled", C_LINE_200)],
            foreground=[("disabled", C_INK_500),
                        ("pressed", C_SURFACE), ("active", C_SURFACE)])

        # ── Buttons — Ghost (outline / secondary) ──────────────────────────────
        s.configure("Ghost.TButton",
            background=C_SURFACE, foreground=C_INK_900,
            font=self.FONTS["body"],
            padding=[self.SP["lg"], self.SP["xs"] + 2],
            relief="solid", borderwidth=1)
        s.map("Ghost.TButton",
            background=[("pressed", C_BG), ("active", C_BG)],
            foreground=[("pressed", C_INK_900), ("active", C_INK_900)],
            bordercolor=[("active", C_INK_500), ("!disabled", C_LINE_200)])

        # ── Buttons — Quiet (text-only) ────────────────────────────────────────
        s.configure("Quiet.TButton",
            background=C_BG, foreground=C_BLUE_700,
            font=self.FONTS["body"],
            padding=[self.SP["sm"], self.SP["xs"]],
            relief="flat", borderwidth=0)
        s.map("Quiet.TButton",
            background=[("active", C_BLUE_050)],
            foreground=[("active", C_BLUE_700)])

        # ── Buttons — Danger ───────────────────────────────────────────────────
        s.configure("Danger.TButton",
            background=C_DR_SOLID, foreground=C_SURFACE,
            font=self.FONTS["control"],
            padding=[self.SP["lg"], self.SP["xs"] + 2],
            relief="flat", borderwidth=0)
        s.map("Danger.TButton",
            background=[("active", "#a01e18")])

        # ── Notebook tabs (navy-800 strip) ─────────────────────────────────────
        s.configure("TNotebook", background=C_FTR, borderwidth=0,
                    tabmargins=[2, 6, 2, 0])
        s.configure("TNotebook.Tab",
            background=C_FTR, foreground="#DCE6F0",
            font=("Segoe UI", 9),
            padding=[self.SP["sm"], self.SP["xs"] + 2],
            focuscolor="")
        s.map("TNotebook.Tab",
            background=[("selected", C_BG), ("active", _mix(C_FTR, "#FFFFFF", 0.14))],
            foreground=[("selected", C_HDR), ("active", C_SURFACE)],
            font=[("selected", self.FONTS["control"])],
            padding=[("selected", [self.SP["xl"], self.SP["sm"] + 1])],
            expand=[("selected", [1, 3, 1, 0])])

        # ── Entry / Combobox ───────────────────────────────────────────────────
        s.configure("TEntry",
            fieldbackground=C_SURFACE, foreground=C_INK_900,
            insertcolor=C_BLUE_600, bordercolor=C_LINE_200,
            padding=[self.SP["sm"], self.SP["xs"] + 2])
        s.map("TEntry", bordercolor=[("focus", C_BLUE_600)])
        s.configure("TCombobox",
            fieldbackground=C_SURFACE, foreground=C_INK_900,
            selectbackground=C_BLUE_600, selectforeground=C_SURFACE,
            bordercolor=C_LINE_200, arrowcolor=C_INK_500,
            padding=[self.SP["sm"], self.SP["xs"] + 1])
        s.map("TCombobox",
            fieldbackground=[("readonly", C_SURFACE), ("focus", C_BLUE_050)],
            bordercolor=[("focus", C_BLUE_600)])

        # ── Checkbutton / Radiobutton ──────────────────────────────────────────
        s.configure("TCheckbutton", background=C_BG, foreground=C_INK_900,
                    font=self.FONTS["body"])
        s.map("TCheckbutton", background=[("active", C_BG)])
        s.configure("TRadiobutton", background=C_BG, foreground=C_INK_900,
                    font=self.FONTS["body"])
        s.map("TRadiobutton", background=[("active", C_BG)])

        # ── Treeview (table view) ──────────────────────────────────────────────
        s.configure("Treeview",
            background=C_SURFACE, fieldbackground=C_SURFACE,
            foreground=C_INK_900, rowheight=self._table_row_height(), borderwidth=0,
            font=self.FONTS["body"])
        s.configure("Treeview.Heading",
            background=C_HDR, foreground=C_SURFACE,
            font=self.FONTS["label"], relief="flat", padding=[self.SP["sm"], 6])
        s.map("Treeview.Heading", background=[("active", C_NAVY_800)])
        s.map("Treeview",
            background=[("selected", C_BLUE_050)],
            foreground=[("selected", C_INK_900)])

        # ── Scrollbar ──────────────────────────────────────────────────────────
        s.configure("TScrollbar",
            background=C_LINE_100, troughcolor=C_BG,
            arrowcolor=C_INK_500, borderwidth=0)

        # ── Separator ──────────────────────────────────────────────────────────
        s.configure("TSeparator", background=C_LINE_200)

        # ── Toolbar / filter bar helpers ───────────────────────────────────────
        s.configure("Filter.TFrame", background=C_BG)
        s.configure("Filter.TLabel", background=C_BG, foreground=C_INK_600,
                    font=self.FONTS["label"], padding=(0, 0, 2, 0))
        s.configure("Count.TLabel",  background=C_BG, foreground=C_INK_600,
                    font=self.FONTS["meta"])
        s.configure("Filter.TCheckbutton", background=C_BG, foreground=C_INK_900,
                    font=self.FONTS["body"])
        s.map("Filter.TCheckbutton", background=[("active", C_BG)])
        s.configure("Count.TLabel", background=C_BG, foreground=C_INK_600,
                    font=self.FONTS["body"])

        # ── Status bar (navy-900) ──────────────────────────────────────────────
        s.configure("Status.TFrame", background=C_FTR)
        s.configure("Status.TLabel", background=C_FTR, foreground=C_SURFACE,
                    font=self.FONTS["body"])
        # Determinate progress bar shown in the status strip during long tasks.
        s.configure("Status.Horizontal.TProgressbar",
                    troughcolor=_mix(C_FTR, "#000000", 0.25), background=C_STRIPE,
                    bordercolor=_mix(C_FTR, "#000000", 0.25), lightcolor=C_STRIPE,
                    darkcolor=C_STRIPE, thickness=10)

    # ---------- layout ----------

    def _build_menubar(self) -> None:
        """OS-native menu bar: File | Library | Help."""
        self.option_add("*tearOff", False)
        menubar = tk.Menu(self)

        # ── File ──────────────────────────────────────────────────────────────
        file_menu = tk.Menu(menubar)
        menubar.add_cascade(label="File", menu=file_menu)
        file_menu.add_command(label="Import from BGG…",       command=self.on_import_from_bgg)
        file_menu.add_command(label="Import collection CSV…", command=self.on_import_csv)
        file_menu.add_separator()
        file_menu.add_command(label="Download Images",        command=self.on_download_images)
        file_menu.add_command(label="Upgrade Image Quality…", command=self.on_upgrade_images)
        file_menu.add_separator()
        file_menu.add_command(label="Export Library…",        command=self.on_export_data)
        file_menu.add_command(label="Import Library…",        command=self.on_import_data)
        file_menu.add_command(label="Export for Mobile…",     command=self.on_export_for_mobile)
        file_menu.add_separator()
        file_menu.add_command(label="Export Plays to CSV…",       command=self.on_export_plays_csv)
        file_menu.add_command(label="Export Loan History to CSV…", command=self.on_export_loans_csv)
        file_menu.add_separator()
        file_menu.add_command(label="Import BGG Play History…",    command=self.on_import_bgg_plays)
        file_menu.add_separator()
        file_menu.add_command(label="Settings…",             command=self.on_open_settings)
        file_menu.add_separator()
        file_menu.add_command(label="Exit",                   command=self.destroy)

        # ── Library ───────────────────────────────────────────────────────────
        lib_menu = tk.Menu(menubar)
        menubar.add_cascade(label="Library", menu=lib_menu)
        lib_menu.add_command(label="Sync from BGG…", command=self.on_import_from_bgg)
        lib_menu.add_separator()
        lib_menu.add_command(label="Add Game from BGG…", command=self.on_add_game)
        lib_menu.add_command(label="Add Game Manually…", command=self.on_add_game_manual)
        lib_menu.add_command(label="Game Picker…", command=self.on_random_game)
        lib_menu.add_command(label="Compare Collections Side by Side…", command=self.on_compare_side_by_side)

        # ── View ──────────────────────────────────────────────────────────────
        view_menu = tk.Menu(menubar)
        menubar.add_cascade(label="View", menu=view_menu)
        theme_menu = tk.Menu(view_menu)
        view_menu.add_cascade(label="Colour Theme", menu=theme_menu)
        self._theme_var = tk.StringVar(value=self.settings.get("ui_theme", "Classic Navy"))
        for _name in THEMES:
            theme_menu.add_radiobutton(
                label=_name, value=_name, variable=self._theme_var,
                command=lambda n=_name: self.on_set_theme(n))

        # ── Help ──────────────────────────────────────────────────────────────
        help_menu = tk.Menu(menubar)
        menubar.add_cascade(label="Help", menu=help_menu)
        help_menu.add_command(label="About…", command=self.on_about)

        self.config(menu=menubar)

    def on_set_theme(self, name: str) -> None:
        """Switch the UI colour theme live and remember the choice."""
        self.settings["ui_theme"] = name
        config.save(self.settings)
        old_tints = [C_BG, C_LINE_100, C_LINE_200]
        apply_theme(name)
        old_tints = dict(zip(old_tints, [C_BG, C_LINE_100, C_LINE_200]))
        if hasattr(self, "_theme_var"):
            self._theme_var.set(name)
        # ttk styles repaint all styled widgets; reconfigure the tk header band
        # and repaint the cards/chips/dashboard with the new colours.
        self._apply_style()
        if hasattr(self, "_hdr"):
            self._hdr.configure(bg=C_HDR)
            self._hdr_inner.configure(bg=C_HDR)
            self._hdr_logo.configure(bg=C_HDR)
            self._hdr_title.configure(bg=C_HDR)
            self._hdr_stripe.configure(bg=C_STRIPE)
        self._recolor_tk(old_tints)
        self._collection_sig = None      # force the collection tab bar to recolour
        self.refresh_games()
        self.refresh_dashboard()
        # Re-shade the other tables in the new theme's tint.
        for t in (self.members_tree, self.plays_tree, self.history_tree):
            self._stripe_rows(t)
        self.status(f"Theme: {name}")

    def _recolor_tk(self, mapping: dict) -> None:
        """Remap the old canvas/hairline tints to the new theme's on every existing tk widget
        (ttk widgets follow _apply_style; plain tk ones keep the colour they were built with)."""
        mapping = {o.upper(): n for o, n in mapping.items() if o.upper() != n.upper()}
        self.configure(bg=C_BG)
        if not mapping:
            return

        def walk(w):
            for opt in ("bg", "highlightbackground"):
                try:
                    new = mapping.get(str(w.cget(opt)).upper())
                    if new:
                        w.configure(**{opt: new})
                except tk.TclError:
                    pass
            for c in w.winfo_children():
                walk(c)
        walk(self)

    def _build_header(self) -> None:
        """Theme-coloured app bar: white logo chip + title on its own band (kept compact)."""
        self._hdr = tk.Frame(self, bg=C_HDR)
        self._hdr.pack(side="top", fill="x")

        self._hdr_inner = tk.Frame(self._hdr, bg=C_HDR)
        self._hdr_inner.pack(side="left", padx=self.SP["lg"], pady=self.SP["xs"])

        # Logo chip — the actual program icon in a white square (falls back to a
        # die glyph if the icon can't be loaded).
        try:
            _logo_im = Image.open(_resource_path("icon.ico")).convert("RGBA").resize((28, 28), Image.LANCZOS)
            self._hdr_logo_img = ImageTk.PhotoImage(_logo_im)
            self._hdr_logo = tk.Label(self._hdr_inner, image=self._hdr_logo_img,
                                      bg=C_HDR, bd=0, padx=0, pady=0)
        except Exception:
            self._hdr_logo = tk.Label(
                self._hdr_inner, text="\U0001f3b2",
                bg=C_HDR, fg=C_SURFACE,
                font=("Segoe UI", 14, "bold"), padx=2, pady=1,
            )
        self._hdr_logo.pack(side="left", padx=(0, self.SP["sm"]))

        self._hdr_title = tk.Label(
            self._hdr_inner, text="Board Game Library",
            bg=C_HDR, fg=C_SURFACE,
            font=("Segoe UI", 15, "bold"),
        )
        self._hdr_title.pack(side="left")

        # The accent stripe under the app bar was dropped in 7.7; the frame is kept (unpacked)
        # because theme switching still recolours it.
        self._hdr_stripe = tk.Frame(self, bg=C_STRIPE, height=4)

    def _build_toolbar(self, parent=None) -> None:
        """Toolbar (search + segmented view toggle), filter bar, and chips row.

        Built from the prototype's .toolbar / .filters / .chips structure:
          • search-first: one wide labelled input + a Quiet "Clear"
          • one segmented Grid/Table toggle with a clear pressed state
          • each filter = an UPPERCASE label sitting above its control
          • a Quiet "Reset filters" and a live game count
        """
        parent = parent or self
        SP = self.SP

        # ── toolbar row: search field (expands) + segmented view toggle ─────────
        bar = ttk.Frame(parent, padding=(SP["lg"], SP["md"], SP["lg"], SP["xs"]))
        bar.pack(side="top", fill="x")

        search_field = ttk.Frame(bar, style="Filter.TFrame")
        search_field.pack(side="left", fill="x", expand=True, padx=(0, SP["md"]))
        ttk.Label(search_field, text="SEARCH", style="Filter.TLabel").pack(anchor="w")

        self.search_var = tk.StringVar()
        def _on_search_changed(*_):
            if self._search_after_id:
                self.after_cancel(self._search_after_id)
            self._search_after_id = self.after(250, self.refresh_games)
        self.search_var.trace_add("write", _on_search_changed)

        search_row = ttk.Frame(search_field, style="Filter.TFrame")
        search_row.pack(fill="x")
        search_entry = ttk.Entry(search_row, textvariable=self.search_var)
        search_entry.pack(side="left", fill="x", expand=True)
        self.search_entry = search_entry
        ttk.Button(search_row, text="Clear", style="Quiet.TButton",
                   command=lambda: self.search_var.set("")).pack(side="left", padx=(SP["xs"], 0))

        # Add Game — a persistent, always-visible primary action (was
        # previously reachable only via Library → Add Game…; mobile
        # surfaces it as a standing button, so the desktop toolbar
        # should too rather than relying on the menu bar alone).
        # Same width, bottom-aligned with the dropdowns beside them, and flush
        # with the bar's right edge so they line up with the Sort control
        # in the filter row below.
        ttk.Button(bar, text="+ Add Game Manually", width=20, command=self.on_add_game_manual
                   ).pack(side="right", anchor="s")
        ttk.Button(bar, text="+ Add Game from BGG", width=20, command=self.on_add_game
                   ).pack(side="right", anchor="s", padx=(0, SP["md"]))

        # VIEW dropdown — a full gap before the buttons so they don't touch.
        view_field = ttk.Frame(bar, style="Filter.TFrame")
        view_field.pack(side="right", padx=(0, SP["lg"]), anchor="s")
        ttk.Label(view_field, text="VIEW", style="Filter.TLabel").pack(anchor="w")
        # Shelf = covers only (like looking at a shelf), as on the phone.
        _VIEW_LABELS = {"cards": "Cards", "shelf": "Shelf", "table": "Table"}
        self._view_var = tk.StringVar(value=_VIEW_LABELS.get(self._view_mode, "Cards"))
        view_cb = ttk.Combobox(view_field, textvariable=self._view_var,
                               values=list(_VIEW_LABELS.values()), state="readonly", width=7)
        view_cb.pack()
        view_cb.bind("<<ComboboxSelected>>",
                     lambda e: self._set_view(
                         {v: k for k, v in _VIEW_LABELS.items()}[self._view_var.get()]))

        # SIZE dropdown — only visible in card view
        self._size_field = ttk.Frame(bar, style="Filter.TFrame")
        if self._view_mode in ("cards", "shelf"):
            self._size_field.pack(side="right", padx=(0, SP["md"]), anchor="s")
        ttk.Label(self._size_field, text="SIZE", style="Filter.TLabel").pack(anchor="w")
        _sz_labels = {"sm": "Small", "md": "Medium", "lg": "Large"}
        _sz_keys   = {"Small": "sm", "Medium": "md", "Large": "lg"}
        self._size_var = tk.StringVar(value=_sz_labels[self._card_size])
        size_cb = ttk.Combobox(self._size_field, textvariable=self._size_var,
                               values=["Small", "Medium", "Large"], state="readonly", width=8)
        size_cb.pack()
        size_cb.bind("<<ComboboxSelected>>",
                     lambda e: self._set_card_size(_sz_keys[self._size_var.get()]))

        # ── filter bar: labelled groups, bottom-aligned ────────────────────────
        fbar = ttk.Frame(parent, style="Filter.TFrame",
                         padding=(SP["lg"], SP["xs"], SP["lg"], SP["sm"]))
        fbar.pack(side="top", fill="x")

        def fgroup(label_text, widget_factory):
            frame = ttk.Frame(fbar, style="Filter.TFrame")
            frame.pack(side="left", padx=(0, SP["md"]), anchor="s")
            ttk.Label(frame, text=label_text, style="Filter.TLabel").pack(anchor="w")
            w = widget_factory(frame)
            w.pack(fill="x")
            return w

        def fcheck(text, var):
            """A checkbox bottom-aligned to sit level with the combobox controls."""
            frame = ttk.Frame(fbar, style="Filter.TFrame")
            frame.pack(side="left", padx=(0, SP["md"]), anchor="s")
            ttk.Label(frame, text=" ", style="Filter.TLabel").pack(anchor="w")  # spacer
            ttk.Checkbutton(frame, text=text, variable=var,
                            command=self.refresh_games,
                            style="Filter.TCheckbutton").pack(anchor="w", pady=(0, 3))

        self.players_var = tk.StringVar(value="Any")
        fgroup("PLAYERS", lambda p: ttk.Combobox(
            p, textvariable=self.players_var, width=7, state="readonly",
            values=["Any", "1", "2", "3", "4", "5", "6", "7", "8+"],
        )).bind("<<ComboboxSelected>>", lambda *_: self.refresh_games())

        self.exact_players_var = tk.BooleanVar(value=False)
        fcheck("Exact count", self.exact_players_var)

        self.best_at_var = tk.StringVar(value="Any")
        fgroup("BEST AT", lambda p: ttk.Combobox(
            p, textvariable=self.best_at_var, width=7, state="readonly",
            values=["Any", "1", "2", "3", "4", "5", "6", "7", "8+"],
        )).bind("<<ComboboxSelected>>", lambda *_: self.refresh_games())

        self.time_var = tk.StringVar(value="Any")
        fgroup("PLAY TIME", lambda p: ttk.Combobox(
            p, textvariable=self.time_var, width=12, state="readonly",
            values=["Any", "≤ 30 min", "31–60 min", "61–90 min", "91–120 min", "121+ min"],
        )).bind("<<ComboboxSelected>>", lambda *_: self.refresh_games())

        self.weight_var = tk.StringVar(value="Any")
        fgroup("COMPLEXITY", lambda p: ttk.Combobox(
            p, textvariable=self.weight_var, width=12, state="readonly",
            values=["Any", "Light (1–2)", "Medium (2–3)", "Heavy (3–5)"],
        )).bind("<<ComboboxSelected>>", lambda *_: self.refresh_games())

        self.status_filter_var = tk.StringVar(value="Any")
        fgroup("STATUS", lambda p: ttk.Combobox(
            p, textvariable=self.status_filter_var, width=12, state="readonly",
            values=["Any", "Available", "Checked out", "Favorites"],
        )).bind("<<ComboboxSelected>>", lambda *_: self.refresh_games())

        self.tag_filter_var = tk.StringVar(value="Any")
        self.tag_filter_cb = fgroup("TAG", lambda p: ttk.Combobox(
            p, textvariable=self.tag_filter_var, width=12, state="readonly",
            values=["Any"],
        ))
        self.tag_filter_cb.bind("<<ComboboxSelected>>", lambda *_: self.refresh_games())

        self.unplayed_filter_var = tk.BooleanVar(value=False)
        fcheck("Not played yet", self.unplayed_filter_var)

        self.coop_filter_var = tk.StringVar(value="Any")
        fgroup("TYPE", lambda p: ttk.Combobox(
            p, textvariable=self.coop_filter_var, width=12, state="readonly",
            values=["Any", "Cooperative", "Competitive"],
        )).bind("<<ComboboxSelected>>", lambda *_: self.refresh_games())

        # Multi-select: any combination of "Owned" + the real BGG statuses,
        # or just {"All"} (the default). A plain set, not a Tk variable — every mutation
        # path (the popup's checkboxes, an active-filter-chip removal, the
        # full reset) calls refresh_games() directly afterward, which also
        # keeps this button's own text/color in sync via _update_collection_
        # filter_button(), the same way it already refreshes the chips row.
        self.collection_status_labels: set[str] = {"All"}

        def _collection_status_colors(label: str):
            if label == "All":
                return None
            flag = _COLLECTION_STATUS_LABEL_TO_FLAG.get(label, "own")
            return bgg.STATUS_COLORS.get(flag, bgg.STATUS_COLORS["own"])

        def _make_collection_filter(p):
            # A plain button, not a Menubutton/Combobox — clicking it opens
            # our own popup (a real checklist that stays open across
            # multiple toggles) rather than a tk.Menu or ttk.Combobox
            # dropdown, both of which close/collapse after a single pick.
            btn = tk.Button(
                p, text="All", relief="raised", bd=1, width=12,
                anchor="w", padx=6, font=("Segoe UI", 9),
                command=lambda: self._open_collection_status_picker(btn),
            )
            self._collection_filter_btn = btn
            self._collection_filter_default_colors = (btn.cget("bg"), btn.cget("fg"))
            self._update_collection_filter_button()
            return btn

        self._collection_status_colors_for = _collection_status_colors
        fgroup("COLLECTION", _make_collection_filter)

        # The collection button is a plain tk.Button, a few pixels shorter than
        # the ttk comboboxes beside it, which left its label sitting lower than
        # the other filter labels. Pad it to the comboboxes' height once real
        # sizes are known (measured, so it holds at any display scaling).
        def _match_collection_button_height():
            try:
                want = self.tag_filter_cb.winfo_reqheight()
                have = self._collection_filter_btn.winfo_reqheight()
                if want > have:
                    self._collection_filter_btn.pack_configure(ipady=(want - have + 1) // 2)
            except tk.TclError:
                pass
        self.after_idle(_match_collection_button_height)

        reset_frame = ttk.Frame(fbar, style="Filter.TFrame")
        reset_frame.pack(side="left", padx=(SP["xs"], SP["lg"]), anchor="s")
        ttk.Label(reset_frame, text=" ", style="Filter.TLabel").pack(anchor="w")
        ttk.Button(reset_frame, text="Reset filters", style="Quiet.TButton",
                   command=self._reset_filters).pack(anchor="w", pady=(0, 3))

        # ── Sort by + game count — right side of the same filter bar row ─────────
        sort_rhs = ttk.Frame(fbar, style="Filter.TFrame")
        sort_rhs.pack(side="right", anchor="s", pady=(0, 3))
        self._sort_var = tk.StringVar(value="Title (A–Z)")
        sort_cb = ttk.Combobox(sort_rhs, textvariable=self._sort_var, state="readonly",
                               width=13,
                               values=["Title (A–Z)", "Year (newest)", "Most played",
                                       "Complexity ↑", "Complexity ↓"])
        sort_cb.pack(side="right")
        ttk.Label(sort_rhs, text="Sort by", style="Count.TLabel").pack(side="right",
                                                                        padx=(SP["md"], SP["xs"]))
        self._count_label = ttk.Label(sort_rhs, text="", style="Count.TLabel")
        self._count_label.pack(side="right", padx=(0, SP["lg"]))
        sort_cb.bind("<<ComboboxSelected>>", lambda *_: self.refresh_games())

        # ── active-filter chips row — always packed here so it stays in the
        # correct position above the card grid; children are added/removed by
        # _refresh_chips() without ever re-packing the frame itself.
        self._chips_frame = ttk.Frame(parent, style="Filter.TFrame",
                                      padding=(SP["lg"], 0, SP["lg"], SP["xs"]))
        self._chips_frame.pack(side="top", fill="x")

    def _refresh_chips(self) -> None:
        """Rebuild the active-filter chips row below the filter bar."""
        for w in self._chips_frame.winfo_children():
            w.destroy()

        active: list[tuple] = []
        if self.search_var.get():
            v = self.search_var.get()
            active.append(("Search", v, lambda: self.search_var.set("")))
        if self.players_var.get() != "Any":
            v = self.players_var.get()
            active.append(("Players", v, lambda _v=v: self.players_var.set("Any")))
        if self.exact_players_var.get():
            active.append(("Exact", "on", lambda: self.exact_players_var.set(False)))
        if self.best_at_var.get() != "Any":
            v = self.best_at_var.get()
            active.append(("Best at", v, lambda _v=v: self.best_at_var.set("Any")))
        if self.time_var.get() != "Any":
            v = self.time_var.get()
            active.append(("Time", v, lambda _v=v: self.time_var.set("Any")))
        if self.weight_var.get() != "Any":
            v = self.weight_var.get()
            active.append(("Complexity", v, lambda _v=v: self.weight_var.set("Any")))
        if self.status_filter_var.get() != "Any":
            v = self.status_filter_var.get()
            active.append(("Status", v, lambda _v=v: self.status_filter_var.set("Any")))
        if self.tag_filter_var.get() != "Any":
            v = self.tag_filter_var.get()
            active.append(("Tag", v, lambda _v=v: self.tag_filter_var.set("Any")))
        if self.unplayed_filter_var.get():
            active.append(("Not played yet", "on", lambda: self.unplayed_filter_var.set(False)))
        if self.coop_filter_var.get() != "Any":
            v = self.coop_filter_var.get()
            active.append(("Type", v, lambda: self.coop_filter_var.set("Any")))
        if self.collection_status_labels != {"All"}:
            v = (next(iter(self.collection_status_labels))
                 if len(self.collection_status_labels) == 1
                 else f"{len(self.collection_status_labels)} selected")
            active.append(("Collection", v, self._reset_collection_filter))

        # Never re-pack the frame — it's already in the correct position above
        # the card grid. Just populate or clear its children.
        for label, value, clear_fn in active:
            chip = tk.Frame(self._chips_frame, bg=C_BLUE_050)
            chip.pack(side="left", padx=(0, self.SP["sm"]), pady=(0, 2))
            tk.Label(chip, text=f"{label}: {value}",
                     bg=C_BLUE_050, fg=C_BLUE_800,
                     font=self.FONTS["chip"],
                     padx=self.SP["md"], pady=self.SP["xs"]).pack(side="left")

            def _make_dismiss(fn):
                def _dismiss():
                    fn()
                    self.refresh_games()
                return _dismiss

            tk.Button(chip, text="×",
                      bg=C_BLUE_050, fg=C_BLUE_700,
                      activebackground=C_SURFACE, activeforeground=C_BLUE_700,
                      font=("Segoe UI", 11, "bold"),
                      relief="flat", bd=0, padx=self.SP["sm"], pady=self.SP["xs"],
                      cursor="hand2",
                      command=_make_dismiss(clear_fn)).pack(side="left")

    def _reset_collection_filter(self) -> None:
        self.collection_status_labels.clear()
        self.collection_status_labels.add("All")

    def _update_collection_filter_button(self) -> None:
        """Keep the COLLECTION filter button's text/color in sync with
        self.collection_status_labels — called from refresh_games() so every
        mutation path (the popup, an active-filter-chip removal, the full
        reset) picks it up, not just a direct pick from the popup itself."""
        btn = getattr(self, "_collection_filter_btn", None)
        if btn is None:
            return
        labels = self.collection_status_labels
        if len(labels) == 1:
            text = next(iter(labels))
        else:
            text = f"{len(labels)} selected"
        btn.configure(text=text)
        color = (self._collection_status_colors_for(next(iter(labels)))
                 if len(labels) == 1 else None)
        if color:
            btn.configure(bg=color["bg"], fg=color["text"],
                           activebackground=color["bg"], activeforeground=color["text"])
        else:
            _bg, _fg = self._collection_filter_default_colors
            btn.configure(bg=_bg, fg=_fg, activebackground=_bg, activeforeground=_fg)

    def _open_collection_status_picker(self, anchor_widget) -> None:
        """Popup checklist for the COLLECTION filter — stays open across
        multiple toggles (unlike a tk.Menu, which closes after each pick),
        with each status colored the same way as its badge elsewhere."""
        win = tk.Toplevel(self)
        win.title("Filter by Collection Status")
        win.transient(self)
        win.resizable(False, False)
        win.configure(bg=C_BG)
        x = anchor_widget.winfo_rootx()
        y = anchor_widget.winfo_rooty() + anchor_widget.winfo_height()
        win.geometry(f"+{x}+{y}")

        frame = ttk.Frame(win, padding=12)
        frame.pack(fill="both", expand=True)
        ttk.Label(frame, text="Select any combination",
                  font=("Segoe UI", 9, "bold")).pack(anchor="w", pady=(0, 6))

        vars_by_label: dict[str, tk.BooleanVar] = {}

        def _on_toggle(label: str) -> None:
            checked = vars_by_label[label].get()
            if label == "All":
                if checked:
                    self.collection_status_labels.clear()
                    self.collection_status_labels.add("All")
                    for lbl, v in vars_by_label.items():
                        v.set(lbl == "All")
                else:
                    # "All" is exclusive and is the fallback — unchecking it
                    # leaves nothing else selected, so it just stays on.
                    vars_by_label["All"].set(True)
            else:
                self.collection_status_labels.discard("All")
                vars_by_label["All"].set(False)
                if checked:
                    self.collection_status_labels.add(label)
                else:
                    self.collection_status_labels.discard(label)
                if not self.collection_status_labels:
                    self._reset_collection_filter()
                    vars_by_label["All"].set(True)
            self.refresh_games()

        for lbl in _COLLECTION_STATUS_LABELS:
            v = tk.BooleanVar(value=lbl in self.collection_status_labels)
            vars_by_label[lbl] = v
            c = self._collection_status_colors_for(lbl)
            cb = tk.Checkbutton(
                frame, text=lbl, variable=v, anchor="w",
                font=("Segoe UI", 9), command=lambda l=lbl: _on_toggle(l),
            )
            if c:
                cb.configure(bg=c["bg"], fg=c["text"], selectcolor=c["bg"],
                              activebackground=c["bg"], activeforeground=c["text"])
            cb.pack(anchor="w", fill="x", pady=1)

        ttk.Button(frame, text="Done", command=win.destroy).pack(anchor="e", pady=(8, 0))
        win.bind("<Escape>", lambda *_: win.destroy())
        win.grab_set()

    def _build_tabs(self) -> None:
        self.nb = ttk.Notebook(self)
        self.nb.pack(side="top", fill="both", expand=True)

        self.games_tab = ttk.Frame(self.nb)
        self.members_tab = ttk.Frame(self.nb)
        self.history_tab = ttk.Frame(self.nb)
        self.plays_tab = ttk.Frame(self.nb)
        self.dashboard_tab = ttk.Frame(self.nb)

        # Tab order matches the mobile app: Dashboard, Games, Friends, Plays, History
        self.nb.add(self.dashboard_tab, text="Dashboard")
        self.nb.add(self.games_tab, text="Games")
        self.nb.add(self.members_tab, text="Friends")
        self.nb.add(self.plays_tab, text="Plays")
        self.nb.add(self.history_tab, text="Lending")

        self._build_games_tab()
        self._build_members_tab()
        self._build_history_tab()
        self._build_plays_tab()
        self._build_dashboard_tab()

        self.bind_all("<MouseWheel>", self._on_scroll)

    def _scale_ui_constants(self, sc: float) -> None:
        """Scale the app's fixed *pixel* dimensions by the DPI factor so the UI
        keeps the same physical size while rendering crisp. Font point sizes are
        left alone — Tk's scaling factor handles those."""
        # Spacing scale (class dict → shadow with a scaled per-instance copy).
        self.SP = {k: max(1, round(v * sc)) for k, v in App.SP.items()}
        # Card-size presets: scale pixel fields only (not the 'title'/'sub' pts).
        for preset in _CARD_SIZES.values():
            for key in ("card_w", "cover_h", "wrap"):
                if key in preset:
                    preset[key] = round(preset[key] * sc)

    def _apply_win_taskbar_icon(self) -> None:
        """Reinforce the taskbar button icon at the exact DPI size from
        icon.ico, so the running window's big icon is as crisp as Windows can
        render it at the current display scaling."""
        if sys.platform != "win32":
            return
        try:
            import ctypes
            from ctypes import wintypes
            user32 = ctypes.windll.user32

            IMAGE_ICON      = 1
            LR_LOADFROMFILE = 0x0010
            WM_SETICON      = 0x0080
            ICON_SMALL      = 0
            ICON_BIG        = 1
            SM_CXICON       = 11
            SM_CXSMICON     = 49

            user32.LoadImageW.restype  = wintypes.HANDLE
            user32.LoadImageW.argtypes = [wintypes.HINSTANCE, wintypes.LPCWSTR,
                                          wintypes.UINT, ctypes.c_int, ctypes.c_int,
                                          wintypes.UINT]
            user32.SendMessageW.argtypes = [wintypes.HWND, wintypes.UINT,
                                            wintypes.WPARAM, wintypes.LPARAM]

            hwnd = user32.GetParent(self.winfo_id()) or self.winfo_id()
            try:
                dpi = user32.GetDpiForWindow(hwnd) or 96
            except Exception:
                dpi = 96

            # Ask Windows for the exact icon metrics at this DPI so LoadImageW can
            # return the native .ico frame (16/20/24/32/40/48/64…) untouched,
            # rather than us handing it 32px that the taskbar then downscales.
            def _metric(idx, fallback):
                try:
                    return user32.GetSystemMetricsForDpi(idx, dpi) or fallback
                except Exception:
                    return fallback

            big   = max(16, _metric(SM_CXICON,   round(32 * dpi / 96)))
            small = max(16, _metric(SM_CXSMICON, round(16 * dpi / 96)))

            path = _resource_path("icon.ico")
            self._hicon_big = user32.LoadImageW(
                None, path, IMAGE_ICON, big, big, LR_LOADFROMFILE)
            self._hicon_small = user32.LoadImageW(
                None, path, IMAGE_ICON, small, small, LR_LOADFROMFILE)
            if self._hicon_big:
                user32.SendMessageW(hwnd, WM_SETICON, ICON_BIG, self._hicon_big)
            if self._hicon_small:
                user32.SendMessageW(hwnd, WM_SETICON, ICON_SMALL, self._hicon_small)
        except Exception:
            pass

    def _build_status_bar(self) -> None:
        """Navy-900 status strip pinned to the bottom edge, with a progress bar
        and an "X of N" count that appear during long tasks (sync / downloads)."""
        self.status_var = tk.StringVar(value="Ready.")
        self._progress_var = tk.StringVar(value="")
        bar = ttk.Frame(self, style="Status.TFrame")
        bar.pack(side="bottom", fill="x")
        ttk.Label(
            bar, textvariable=self.status_var, anchor="w",
            style="Status.TLabel", padding=(self.SP["md"], self.SP["xs"] + 1),
        ).pack(side="left", fill="x", expand=True)

        # Right side: "34 of 269" + determinate progress bar (hidden when idle).
        self._progress_count = ttk.Label(
            bar, textvariable=self._progress_var, anchor="e",
            style="Status.TLabel", padding=(self.SP["sm"], self.SP["xs"] + 1),
        )
        self._progress_bar = ttk.Progressbar(
            bar, style="Status.Horizontal.TProgressbar",
            orient="horizontal", mode="determinate", length=160,
        )
        # Not packed yet — _set_progress() packs them when a task is running.
        self._progress_active = False

    # ---------- dashboard tab ----------

    def _build_dashboard_tab(self) -> None:
        outer = ttk.Frame(self.dashboard_tab, padding=self.SP["xl"])
        outer.pack(fill="both", expand=True)

        # Scrollable canvas so the dashboard works at any window height
        vsb = ttk.Scrollbar(outer, orient="vertical")
        vsb.pack(side="right", fill="y")
        canvas = tk.Canvas(outer, highlightthickness=0, bg=C_BG, yscrollcommand=vsb.set)
        canvas.pack(side="left", fill="both", expand=True)
        vsb.configure(command=canvas.yview)
        inner = ttk.Frame(canvas)
        _win = canvas.create_window(0, 0, anchor="nw", window=inner)

        def _on_resize(e):
            canvas.itemconfigure(_win, width=e.width)
        canvas.bind("<Configure>", _on_resize)
        inner.bind("<Configure>", lambda e: canvas.configure(scrollregion=canvas.bbox("all")))

        self._dashboard_canvas = canvas
        self._dashboard_inner  = inner

        self.refresh_dashboard()

    def refresh_dashboard(self) -> None:
        inner = self._dashboard_inner
        for w in inner.winfo_children():
            w.destroy()
        self._dashboard_canvas.yview_moveto(0)   # always start at the top

        with db.connect() as c:
            summary      = db.stats_summary(c)
            checked_out  = db.currently_checked_out(c)
            recent       = db.recent_plays(c, limit=8)
            top_games    = db.top_games_by_plays(c, limit=5)
            top_wins     = db.top_winners(c, limit=5)

        today = datetime.now().date()

        def section(parent, title):
            ttk.Label(parent, text=title,
                      font=self.FONTS["card_title"], foreground=C_NAVY_900,
                      background=C_BG).pack(anchor="w", pady=(self.SP["lg"], self.SP["xs"]))
            ttk.Separator(parent, orient="horizontal").pack(fill="x", pady=(0, self.SP["sm"]))

        def stat_card(parent, label, value, color=None, tab=None):
            # Solid coloured stat tile (theme card colours)
            color = color or C_CARDS[0]
            f = tk.Frame(parent, bg=color, padx=self.SP["lg"], pady=self.SP["md"],
                         highlightbackground=color, highlightthickness=1,
                         cursor="hand2" if tab else "")
            f.pack(side="left", expand=True, fill="both", padx=(0, self.SP["sm"]))
            val_lbl = tk.Label(f, text=str(value), bg=color, fg=C_SURFACE,
                               font=self.FONTS["display"])
            val_lbl.pack()
            txt_lbl = tk.Label(f, text=label, bg=color, fg=C_SURFACE,
                               font=self.FONTS["label"])
            txt_lbl.pack()
            if tab is not None:
                _jump = lambda e, t=tab: self.nb.select(t)
                for w in (f, val_lbl, txt_lbl):
                    w.bind("<Button-1>", _jump)
                f.bind("<Enter>", lambda e, fr=f: fr.configure(highlightbackground=C_SURFACE))
                f.bind("<Leave>", lambda e, fr=f, cc=color: fr.configure(highlightbackground=cc))

        # ── stat cards row ────────────────────────────────────────────────────
        cards_row = tk.Frame(inner, bg=C_BG)
        cards_row.pack(fill="x", pady=(0, self.SP["xs"]))
        stat_card(cards_row, "Games",       summary["total_games"],   C_CARDS[0], tab=self.games_tab)
        stat_card(cards_row, "Total Plays", summary["total_plays"],   C_CARDS[1], tab=self.plays_tab)
        stat_card(cards_row, "Friends",     summary["total_members"], C_CARDS[2], tab=self.members_tab)
        stat_card(cards_row, "Checked Out", summary["checked_out"],   C_CARDS[3], tab=self.history_tab)

        # ── quick actions ────────────────────────────────────────────────────
        section(inner, "Quick actions")
        qa = tk.Frame(inner, bg=C_BG)
        qa.pack(fill="x")
        _actions = [
            ("🏆  Log a play",   lambda: self.on_log_play(None)),
            ("🎲  Game Picker",  self.on_random_game),
            ("🔁  Lending",      self.on_quick_lending),
            ("➕  Add a game",   self.on_add_game),
            ("👤  Add a friend", self.on_add_member),
        ]
        if summary["total_plays"]:
            _actions.append(("📅  Recap", self._open_recap_dialog))
        for _txt, _cmd in _actions:
            ttk.Button(qa, text=_txt, style="Ghost.TButton", command=_cmd).pack(
                side="left", padx=(0, self.SP["sm"]))

        # ── currently checked out ────────────────────────────────────────────
        section(inner, "Currently Checked Out")
        if not checked_out:
            ttk.Label(inner, text="All games are available.",
                      style="Muted.TLabel").pack(anchor="w")
        else:
            cols = ("Game", "Borrower", "Since", "Due")
            tree = ttk.Treeview(inner, columns=cols, show="headings", height=min(len(checked_out), 6))
            for col in cols:
                tree.heading(col, text=col, anchor="center")
            tree.column("Game",     width=220, anchor="center")
            tree.column("Borrower", width=160, anchor="center")
            tree.column("Since",    width=100, anchor="center")
            tree.column("Due",      width=130, anchor="center")
            tree.tag_configure("overdue", foreground=C_DR_TEXT,
                               font=self.FONTS["body_strong"])
            for row in checked_out:
                since = fmt_date(row["checked_out_at"])
                due_fmt = fmt_date(row["due_date"]) or "—"
                borrower = f"{row['first_name']} {row['last_name']}".strip()
                overdue = (row["due_date"] and row["due_date"] < str(today))
                # Overdue is also tinted/bolded via the "overdue" tag below, but that's
                # color/weight alone — spell it out too so it doesn't rely on color to read.
                due = f"{due_fmt} (Overdue)" if overdue else due_fmt
                tree.insert("", "end", iid=str(row["bgg_id"]),
                            values=(row["game_name"], borrower, since, due),
                            tags=("overdue",) if overdue else ())
            self._tidy_table(tree, left=("Game", "Borrower"),
                             fit={"Since": DATE_SAMPLE, "Due": DATE_SAMPLE + " (Overdue)"})
            self._stripe_rows(tree)
            tree.pack(fill="x")

            def _check_in_from_dashboard(event) -> None:
                row_iid = tree.identify_row(event.y)
                if not row_iid:
                    return
                game_name = tree.set(row_iid, "Game")
                self.on_check_in({"bgg_id": int(row_iid), "name": game_name})
            tree.bind("<Double-1>", _check_in_from_dashboard)
            ttk.Label(inner, text="Double-click a game to check it in.",
                      style="Muted.TLabel").pack(anchor="w", pady=(2, 0))

        # ── two-column lower section ─────────────────────────────────────────
        lower = tk.Frame(inner, bg=C_BG)
        lower.pack(fill="both", expand=True, pady=(self.SP["sm"], 0))
        lower.columnconfigure(0, weight=1)
        lower.columnconfigure(1, weight=1)

        # Recent plays (left)
        lf = ttk.Frame(lower)
        lf.grid(row=0, column=0, sticky="nsew", padx=(0, self.SP["sm"]))
        section(lf, "Recent Plays")
        if not recent:
            ttk.Label(lf, text="No plays logged yet.", style="Muted.TLabel").pack(anchor="w")
        else:
            for r in recent:
                date = r["played_at"][:10]
                meta = date + (f"  ·  🏆 {r['winner']}" if r["winner"] else "")
                row = tk.Frame(lf, bg=C_BG)
                row.pack(fill="x", pady=(0, self.SP["xs"]))
                ttk.Label(row, text=r["game_name"], font=self.FONTS["body_strong"]).pack(anchor="w")
                ttk.Label(row, text=meta, style="Muted.TLabel").pack(anchor="w")

        # Top games + top winners (right)
        rf = ttk.Frame(lower)
        rf.grid(row=0, column=1, sticky="nsew")
        section(rf, "Most Played")
        if not top_games:
            ttk.Label(rf, text="No plays yet.", style="Muted.TLabel").pack(anchor="w")
        else:
            for i, r in enumerate(top_games, 1):
                row = tk.Frame(rf, bg=C_BG)
                row.pack(fill="x", pady=1)
                tk.Label(row, text=f"{i}.", bg=C_BG, font=self.FONTS["body_strong"],
                         foreground=C_INK_500, width=3).pack(side="left", padx=(0, self.SP["sm"] - 2))
                plays = r["play_count"]
                ttk.Label(row, text=f"{r['name']}  ({plays} play{'s' if plays != 1 else ''})",
                          font=self.FONTS["body"]).pack(side="left")

        section(rf, "Top Winners")
        if not top_wins:
            ttk.Label(rf, text="No winners recorded yet.", style="Muted.TLabel").pack(anchor="w")
        else:
            for i, r in enumerate(top_wins):
                row = tk.Frame(rf, bg=C_BG)
                row.pack(fill="x", pady=1)
                rank = i  # 0-based
                if rank < 3:
                    key = (rank, 38)
                    if not hasattr(self, '_ribbon_photos'):
                        self._ribbon_photos = {}
                    if key not in self._ribbon_photos:
                        self._ribbon_photos[key] = self._make_ribbon_photo(rank, 38)
                    ph = self._ribbon_photos[key]
                    tk.Label(row, image=ph, bg=C_BG).pack(side="left", padx=(0, self.SP["sm"] - 2))
                else:
                    tk.Label(row, text=f"{i + 1}.", bg=C_BG,
                             font=self.FONTS["body_strong"],
                             foreground=C_INK_500, width=3).pack(side="left", padx=(0, self.SP["sm"] - 2))
                wins = r['win_count']
                ttk.Label(row, text=f"{r['winner']}  ({wins} win{'s' if wins != 1 else ''})",
                          font=self.FONTS["body"]).pack(side="left")

    # ---------- games tab ----------

    def _build_games_tab(self) -> None:
        # Search bar, view toggle, and filter bar — live inside the Games tab
        self._build_toolbar(parent=self.games_tab)

        # Collection tabs + comparison — only populated when ≥2 collections exist.
        self._collection_bar = ttk.Frame(self.games_tab, style="Filter.TFrame")
        self._collection_bar.pack(side="top", fill="x")

        wrapper = ttk.Frame(self.games_tab)
        wrapper.pack(fill="both", expand=True)

        # ── card grid ─────────────────────────────────────────────────────────
        self._card_frame = ttk.Frame(wrapper)

        # A–Z jump bar — rightmost strip (pack right-to-left so canvas gets remainder)
        self._alpha_bar = tk.Frame(self._card_frame, bg=C_BG, width=22)
        self._alpha_bar.pack(side="right", fill="y")
        self._alpha_bar.pack_propagate(False)

        scroll = ttk.Scrollbar(self._card_frame, orient="vertical")
        scroll.pack(side="right", fill="y")
        self._card_scroll = scroll

        self.games_canvas = tk.Canvas(self._card_frame, highlightthickness=0, background=C_BG,
                                      yscrollcommand=self._card_yscroll)
        scroll.configure(command=self.games_canvas.yview)
        self.games_canvas.pack(side="left", fill="both", expand=True)

        self.games_inner = ttk.Frame(self.games_canvas)
        self.games_window_id = self.games_canvas.create_window((0, 0), window=self.games_inner, anchor="nw")
        self.games_inner.bind("<Configure>", lambda e: self.games_canvas.configure(scrollregion=self.games_canvas.bbox("all")))
        self.games_canvas.bind("<Configure>", self._reflow_games)

        # ── table view ────────────────────────────────────────────────────────
        self._table_frame = ttk.Frame(wrapper)
        self._build_table_widget(self._table_frame)

        self._cards: list[ttk.Frame] = []

        # Show whichever view was last used
        if self._view_mode == "table":
            self._table_frame.pack(fill="both", expand=True)
        else:
            self._card_frame.pack(fill="both", expand=True)

    def _build_table_widget(self, parent: ttk.Frame) -> None:
        cols = ("fav", "insert", "unplayed", "name", "year", "players", "time", "weight", "rating", "best", "status", "plays")
        self.games_tree = ttk.Treeview(parent, columns=cols, show="headings", selectmode="extended")

        col_defs = [
            ("fav",     "★",           34,  "center"),
            ("insert",  "Insert",      56,  "center"),
            ("unplayed", "Unplayed",    92,  "center"),
            ("name",    "Name",        260, "center"),
            ("year",    "Year",         56, "center"),
            ("players", "Players",      88, "center"),
            ("time",    "Time",         92, "center"),
            ("weight",  "Complexity",  104, "center"),
            ("rating",  "BGG ★",        66, "center"),
            ("best",    "Best At",      80, "center"),
            ("status",  "Status",      120, "center"),
            ("plays",   "Plays",        64, "center"),
        ]
        # Fixed-width columns stay put; the "name" column has stretch=True so
        # Tkinter hands all spare horizontal space to it — the table stays
        # adaptive to the window width with no manual bookkeeping.
        for cid, heading, width, anchor in col_defs:
            self.games_tree.heading(cid, text=heading, anchor="center",
                                    command=lambda c=cid: self._sort_table(c))
            self.games_tree.column(cid, width=width, anchor=anchor,
                                   stretch=(cid == "name"),
                                   minwidth=30 if cid != "name" else 120)

        vsb = ttk.Scrollbar(parent, orient="vertical", command=self.games_tree.yview)
        self.games_tree.configure(yscrollcommand=vsb.set)
        self.games_tree.pack(side="left", fill="both", expand=True)
        vsb.pack(side="right", fill="y")

        self.games_tree.bind("<Double-1>",  self._on_table_double_click)
        self.games_tree.bind("<Return>",    self._on_table_return)
        self.games_tree.bind("<Button-3>",  self._on_table_right_click)
        self._add_column_chooser(self.games_tree, "games", keep=("name",))
        self._tidy_table(self.games_tree, left=("name", "status"))
        # Keyboard equivalent of right-click, for users who can't/don't use a mouse.
        self.games_tree.bind("<App>",       self._on_table_menu_key)
        self.games_tree.bind("<Shift-F10>", self._on_table_menu_key)

        # Row colour tags. ttk.Treeview resolves two tags both setting the same option (here,
        # "background") in favor of whichever tag was CONFIGURED FIRST via tag_configure() —
        # this is what actually decides priority, not the order tags are listed in a given
        # item's own tags=(...) tuple (which doesn't affect it at all, despite how that reads
        # everywhere else this is documented/discussed). So "status_*" must be configured
        # before "expansion" for the status tint to win over it.
        self.games_tree.tag_configure("out",       background=C_WN_BG)
        self.games_tree.tag_configure("favorite",  foreground=C_GOLD)
        # One row-tint tag per non-"own" BGG status — a Treeview can't color
        # individual cells, so the whole row is tinted instead.
        for _status, _colors in bgg.STATUS_COLORS.items():
            if _status != "own":
                self.games_tree.tag_configure(f"status_{_status}", background=_colors["bg"])
        # Neutral gray, not a pastel — every BGG status color above is some shade of pink/
        # purple/blue/orange/teal, and the old lavender expansion tint (#f3e5f5) was too close
        # to "wanttobuy" (#FCE7F3) to tell apart at a glance even with the right one winning.
        self.games_tree.tag_configure("expansion", background="#ECECEC")
        # Per-game actions live on the row right-click menu (no bulk toolbar).

    def _set_view(self, mode: str) -> None:
        if mode == self._view_mode:
            return
        was_table = self._view_mode == "table"
        self._view_mode = mode
        self.settings["view_mode"] = mode
        config.save(self.settings)
        self._view_var.set({"cards": "Cards", "shelf": "Shelf", "table": "Table"}[mode])
        if mode == "table":
            self._size_field.pack_forget()
            self._card_frame.pack_forget()
            self._table_frame.pack(fill="both", expand=True)
        elif was_table:
            self._size_field.pack(side="right", padx=(0, self.SP["md"]), anchor="s")
            self._table_frame.pack_forget()
            self._card_frame.pack(fill="both", expand=True)
        self.refresh_games()

    def _set_card_size(self, size: str) -> None:
        if size == self._card_size:
            return
        self._card_size = size
        self.settings["card_size"] = size
        config.save(self.settings)
        self._size_var.set({"sm": "Small", "md": "Medium", "lg": "Large"}[size])
        self.refresh_games()

    def _on_scroll(self, event: tk.Event) -> None:
        if event.widget.winfo_toplevel() is not self:
            return  # don't scroll the main window while a dialog is open
        delta = int(-event.delta / 120)
        tab = self.nb.index(self.nb.select())
        if tab == 0:
            self._dashboard_canvas.yview_scroll(delta, "units")
        elif tab == 1:
            if self._view_mode in ("cards", "shelf"):
                self.games_canvas.yview_scroll(delta, "units")
            else:
                self.games_tree.yview_scroll(delta, "units")
        elif tab == 2:
            self.members_tree.yview_scroll(delta, "units")
        elif tab == 3:
            self.plays_tree.yview_scroll(delta, "units")
        elif tab == 4:
            self.history_tree.yview_scroll(delta, "units")

    def _bind_wheel_recursive(self, widget) -> None:
        """Bind MouseWheel on *widget* and every descendant to _on_scroll.

        bind_all("<MouseWheel>") is registered once at startup and should in
        theory cover every widget via Tk's "all" bindtag, but in practice
        deeply-nested card widgets (buttons, labels, canvases) can end up not
        forwarding wheel events reliably. Binding explicitly per-widget makes
        scrolling work no matter where over a card the pointer sits.
        """
        widget.bind("<MouseWheel>", self._on_scroll, add="+")
        for child in widget.winfo_children():
            self._bind_wheel_recursive(child)

    def _reflow_games(self, event: tk.Event) -> None:
        self.games_canvas.itemconfigure(self.games_window_id, width=event.width)
        self._layout_cards(event.width)

    def _layout_cards(self, container_width: int) -> None:
        if not self._cards:
            return
        card_w = _CARD_SIZES[self._card_size]["card_w"]
        gap = 16
        cols = max(1, (container_width - gap) // (card_w + gap))
        rows_used = 0
        for i, card in enumerate(self._cards):
            r, c = divmod(i, cols)
            rows_used = max(rows_used, r + 1)
            card.grid(row=r, column=c, padx=gap // 2, pady=gap // 2, sticky="nsew")
        for c in range(cols):
            self.games_inner.grid_columnconfigure(c, weight=1)
        # weight=1 makes every row expand to the tallest card in that row,
        # so all cards share the same height and buttons line up at the bottom.
        for r in range(rows_used):
            self.games_inner.grid_rowconfigure(r, weight=1)

    # ── multi-collection: tab bar + comparison ──────────────────────────────

    _COMPARE_LABELS = [
        ("off",    "Compare: Off"),
        ("shared", "Shared by all"),
        ("only",   "Only in this one"),
        ("diff",   "In this, not in…"),
    ]

    def _collection_pass(self, bgg_id: int) -> bool:
        """Whether a game passes the active collection tab + comparison filter."""
        cols = self._collections
        if len(cols) < 2:
            return True
        member = self._gc_map.get(bgg_id, set())
        active = self._active_collection
        mode = self._compare_mode
        if mode == "shared":
            return {col["id"] for col in cols} <= member
        if mode == "only":
            return active is not None and member == {active}
        if mode == "diff":
            if active is None or self._compare_other is None:
                return True
            return active in member and self._compare_other not in member
        # mode == "off"
        if active is None:
            return True
        return active in member

    def _refresh_collection_bar(self) -> None:
        cols = self._collections
        ids = {col["id"] for col in cols}
        if self._active_collection not in ids:
            self._active_collection = None
        if self._compare_other not in ids:
            self._compare_other = None

        sig = tuple((col["id"], col["name"], col["game_count"],
                     col["owner_user_id"]) for col in cols)
        multi = len(cols) >= 2
        # Map owner id → first name for the claim indicator on each tab.
        owner_name = {}
        if any(col["owner_user_id"] for col in cols):
            with db.connect() as c:
                owner_name = {u["id"]: u["first_name"] for u in db.list_users(c)}

        if sig != self._collection_sig:
            self._collection_sig = sig
            for w in self._collection_bar.winfo_children():
                w.destroy()
            self._tab_widgets = {}
            self._other_cb = None
            if not multi:
                self._collection_bar.configure(padding=0)
                self._active_collection = None
                self._compare_mode = "off"
                self._compare_other = None
                return
            self._collection_bar.configure(
                padding=(self.SP["lg"], self.SP["sm"], self.SP["lg"], self.SP["sm"]))
            ttk.Label(self._collection_bar, text="Library:",
                      style="Filter.TLabel").pack(side="left", padx=(0, self.SP["sm"]))
            self._make_collection_tab("All", None)
            for col in cols:
                label = f"{col['name']} ({col['game_count']})"
                if col["owner_user_id"] and col["owner_user_id"] in owner_name:
                    label += f"  👤 {owner_name[col['owner_user_id']]}"
                self._make_collection_tab(label, col["id"])
            # Comparison controls (right-aligned)
            self._other_cb = ttk.Combobox(self._collection_bar, state="readonly",
                                          width=16, values=[])
            self._other_cb.bind("<<ComboboxSelected>>", self._on_other_change)
            self._compare_cb = ttk.Combobox(
                self._collection_bar, state="readonly", width=18,
                values=[lbl for _m, lbl in self._COMPARE_LABELS])
            self._compare_cb.bind("<<ComboboxSelected>>", self._on_compare_change)
            self._compare_cb.pack(side="right")
            ttk.Label(self._collection_bar, text="Compare:",
                      style="Filter.TLabel").pack(side="right", padx=(self.SP["md"], self.SP["xs"]))
            ttk.Label(self._collection_bar,
                      text="Compare collections to see which games are shared, or unique to one.",
                      foreground=C_INK_500, font=("Segoe UI", 8)
                      ).pack(side="right", padx=(self.SP["md"], self.SP["xs"]))

        if not multi:
            return
        self._update_collection_highlight()
        self._compare_cb.set(dict(self._COMPARE_LABELS).get(self._compare_mode, "Compare: Off"))
        self._sync_other_combobox()

    def _make_collection_tab(self, text: str, col_id: Optional[int]) -> None:
        lbl = tk.Label(self._collection_bar, text=text, padx=10, pady=3,
                       cursor="hand2", font=("Segoe UI", 9, "bold"),
                       takefocus=1, highlightthickness=2, highlightcolor=C_BLUE_700)
        lbl.pack(side="left", padx=(0, self.SP["xs"]))
        _select = lambda *_e, cid=col_id: self._on_select_collection(cid)
        lbl.bind("<Button-1>", _select)
        lbl.bind("<Return>", _select)
        lbl.bind("<space>", _select)
        if col_id is not None:
            lbl.bind("<Button-3>", lambda e, cid=col_id: self._collection_menu(e, cid))
            # Keyboard equivalent of right-click (rename/claim/remove menu).
            def _menu_key(e, cid=col_id, w=lbl):
                self._collection_menu_at(w.winfo_rootx(), w.winfo_rooty() + w.winfo_height(), cid)
            lbl.bind("<App>", _menu_key)
            lbl.bind("<Shift-F10>", _menu_key)
        self._tab_widgets[col_id] = lbl

    def _update_collection_highlight(self) -> None:
        for cid, lbl in getattr(self, "_tab_widgets", {}).items():
            if cid == self._active_collection:
                lbl.configure(bg=C_BLUE_600, fg=C_SURFACE)
            else:
                lbl.configure(bg=C_LINE_100, fg=C_INK_900)

    def _on_select_collection(self, col_id: Optional[int]) -> None:
        self._active_collection = col_id
        if col_id is None and self._compare_mode in ("only", "diff"):
            self._compare_mode = "off"   # those modes need a specific library
        self.refresh_games()

    def _on_compare_change(self, *_e) -> None:
        lbl = self._compare_cb.get()
        self._compare_mode = next((m for m, l in self._COMPARE_LABELS if l == lbl), "off")
        if self._compare_mode in ("only", "diff") and self._active_collection is None:
            if self._collections:
                self._active_collection = self._collections[0]["id"]
        self.refresh_games()

    def _on_other_change(self, *_e) -> None:
        name = self._other_cb.get()
        self._compare_other = next(
            (col["id"] for col in self._collections if col["name"] == name), None)
        self.refresh_games()

    def _sync_other_combobox(self) -> None:
        if not self._other_cb:
            return
        if self._compare_mode == "diff":
            others = [col for col in self._collections if col["id"] != self._active_collection]
            self._other_cb.configure(values=[col["name"] for col in others])
            cur = next((col["name"] for col in others if col["id"] == self._compare_other), "")
            if not cur and others:
                self._compare_other = others[0]["id"]
                cur = others[0]["name"]
            self._other_cb.set(cur)
            self._other_cb.pack(side="right", padx=(0, self.SP["sm"]))
        else:
            self._other_cb.pack_forget()

    def _collection_menu(self, event, col_id: int) -> None:
        self._collection_menu_at(event.x_root, event.y_root, col_id)

    def _collection_menu_at(self, x_root: int, y_root: int, col_id: int) -> None:
        menu = tk.Menu(self, tearoff=0)
        menu.add_command(label="Rename…", command=lambda: self._rename_collection(col_id))
        owner = next((col["owner_user_id"] for col in self._collections
                      if col["id"] == col_id), None)
        menu.add_command(label="Claim for member…",
                         command=lambda: self._claim_collection(col_id))
        if owner:
            menu.add_command(label="Release claim",
                             command=lambda: self._claim_collection(col_id, clear=True))
        menu.add_separator()
        menu.add_command(label="Remove collection", command=lambda: self._delete_collection(col_id))
        menu.tk_popup(x_root, y_root)

    def _claim_collection(self, col_id: int, clear: bool = False) -> None:
        if clear:
            with db.connect() as c:
                db.claim_collection(c, col_id, None)
            self._collection_sig = None
            self.refresh_games()
            self.status("Collection claim released.")
            return
        with db.connect() as c:
            users = db.list_users(c)
        if not users:
            messagebox.showinfo(
                "No friends",
                "Add a friend on the Friends tab first, then claim the collection.")
            return
        win = tk.Toplevel(self)
        win.title("Claim Collection")
        win.transient(self)
        win.resizable(False, False)
        win.configure(bg=C_BG)
        name = next((col["name"] for col in self._collections if col["id"] == col_id), "")
        ttk.Label(win, text=f"Who owns “{name}”?", padding=(16, 14, 16, 6)).pack(anchor="w")
        ttk.Label(win, text="They'll be able to check out only games from this collection.",
                  foreground=C_INK_600, font=("Segoe UI", 8),
                  padding=(16, 0, 16, 8)).pack(anchor="w")
        member_names = [f"{u['first_name']} {u['last_name']}".strip() for u in users]
        var = tk.StringVar(value=member_names[0])
        ttk.Combobox(win, textvariable=var, values=member_names, state="readonly",
                     width=30).pack(padx=16, pady=(0, 10))

        def do_claim() -> None:
            uid = users[member_names.index(var.get())]["id"]
            with db.connect() as c:
                db.claim_collection(c, col_id, uid)
            win.destroy()
            self._collection_sig = None
            self.refresh_games()
            self.status(f"“{name}” claimed by {var.get()}.")

        row = ttk.Frame(win)
        row.pack(anchor="e", padx=16, pady=(0, 14))
        ttk.Button(row, text="Cancel", style="Ghost.TButton",
                   command=win.destroy).pack(side="left", padx=(0, 6))
        ttk.Button(row, text="Claim", command=do_claim).pack(side="left")
        win.bind("<Escape>", lambda *_: win.destroy())
        win.grab_set()

    def _rename_collection(self, col_id: int) -> None:
        cur = next((col["name"] for col in self._collections if col["id"] == col_id), "")
        new = simpledialog.askstring("Rename collection", "Collection name:",
                                     initialvalue=cur, parent=self)
        if new and new.strip():
            with db.connect() as c:
                db.rename_collection(c, col_id, new.strip())
            self._collection_sig = None
            self.refresh_games()

    def _delete_collection(self, col_id: int) -> None:
        name = next((col["name"] for col in self._collections if col["id"] == col_id), "")
        if not messagebox.askyesno(
            "Remove collection",
            f"Remove the collection “{name}”?\n\n"
            "The games themselves stay in your library; only this collection grouping "
            "is removed."):
            return
        with db.connect() as c:
            db.delete_collection(c, col_id)
        if self._active_collection == col_id:
            self._active_collection = None
        self._collection_sig = None
        self.refresh_games()

    def _reset_filters(self) -> None:
        self.players_var.set("Any")
        self.exact_players_var.set(False)
        self.best_at_var.set("Any")
        self.time_var.set("Any")
        self.weight_var.set("Any")
        self.status_filter_var.set("Any")
        self.tag_filter_var.set("Any")
        self.coop_filter_var.set("Any")
        self.unplayed_filter_var.set(False)
        self._reset_collection_filter()
        self._active_collection = None
        self._compare_mode = "off"
        self._compare_other = None
        self.search_var.set("")

    def _apply_filters(self, games: list, open_loans: dict) -> list:
        players_val = self.players_var.get()
        time_val = self.time_var.get()
        weight_val = self.weight_var.get()
        status_val = self.status_filter_var.get()

        best_at_val = self.best_at_var.get()
        exact_only = self.exact_players_var.get()

        out = []
        for g in games:
            # --- players filter ---
            if players_val != "Any":
                mn = g["min_players"]
                mx = g["max_players"]
                if exact_only:
                    # Only games where min == max == N (strictly N-player games)
                    if players_val == "8+":
                        if not (mn and mx and mn >= 8 and mn == mx):
                            continue
                    else:
                        n = int(players_val)
                        if not (mn == n and mx == n):
                            continue
                else:
                    # Games that support N players (min <= N <= max)
                    if players_val == "8+":
                        if not mx or mx < 8:
                            continue
                    else:
                        n = int(players_val)
                        lo = mn if mn else 1
                        hi = mx if mx else mn
                        if not hi or not (lo <= n <= hi):
                            continue

            # --- best-at filter ---
            if best_at_val != "Any":
                bp = g["best_players"] or ""
                if not bp:
                    continue   # no data — exclude when filtering
                # Match if any token in best_players covers the target count.
                target = best_at_val   # e.g. "3" or "8+"
                matched = False
                for token in re.split(r"[,\s]+", bp):
                    token = token.strip()
                    if not token:
                        continue
                    if "-" in token:
                        # range like "3-4"
                        parts = token.split("-", 1)
                        try:
                            lo, hi = int(parts[0]), int(parts[1])
                            if target == "8+":
                                if hi >= 8:
                                    matched = True
                            else:
                                if lo <= int(target) <= hi:
                                    matched = True
                        except ValueError:
                            pass
                    else:
                        try:
                            v = int(token)
                            if target == "8+":
                                if v >= 8:
                                    matched = True
                            elif int(target) == v:
                                matched = True
                        except ValueError:
                            pass
                if not matched:
                    continue

            # --- play time filter (use playing_time, fall back to max_playtime) ---
            if time_val != "Any":
                pt = g["playing_time"] or g["max_playtime"] or g["min_playtime"]
                if pt is None:
                    continue  # unknown time — exclude when filtering
                if time_val == "≤ 30 min" and pt > 30:
                    continue
                elif time_val == "31–60 min" and not (31 <= pt <= 60):
                    continue
                elif time_val == "61–90 min" and not (61 <= pt <= 90):
                    continue
                elif time_val == "91–120 min" and not (91 <= pt <= 120):
                    continue
                elif time_val == "121+ min" and pt < 121:
                    continue

            # --- complexity (weight) filter ---
            if weight_val != "Any":
                w = g["weight"]
                if w is None:
                    continue  # unknown weight — exclude when filtering
                if weight_val == "Light (1–2)" and not (1.0 <= w <= 2.0):
                    continue
                elif weight_val == "Medium (2–3)" and not (2.0 < w <= 3.0):
                    continue
                elif weight_val == "Heavy (3–5)" and not (w > 3.0):
                    continue

            # --- availability / favorites filter ---
            # Only owned games are ever loanable, so only they can be "Available".
            if status_val == "Available" and (g["own"] != 1 or g["bgg_id"] in open_loans):
                continue
            if status_val == "Checked out" and g["bgg_id"] not in open_loans:
                continue
            if status_val == "Favorites" and not g["is_favorite"]:
                continue

            # --- tag filter ---
            tag_val = self.tag_filter_var.get()
            if tag_val != "Any":
                game_tags = [t.strip() for t in (g["tags"] or "").split(",") if t.strip()]
                if tag_val not in game_tags:
                    continue

            # --- "not played yet" filter (owned + manually marked) ---
            if self.unplayed_filter_var.get() and not (g["own"] == 1 and g["is_unplayed"]):
                continue

            # --- cooperative/competitive filter ---
            coop_val = self.coop_filter_var.get()
            if coop_val == "Cooperative" and g["is_cooperative"] != 1:
                continue
            if coop_val == "Competitive" and g["is_cooperative"] != 0:
                continue

            # --- collection tab / comparison filter ---
            if not self._collection_pass(g["bgg_id"]):
                continue

            out.append(g)
        return out

    def refresh_games(self, preserve_scroll: bool = False) -> None:
        # A fresh search/filter should jump to the top of the results, but a
        # refresh triggered by saving an edit or toggling checkout should
        # leave the user where they were browsing.
        _prev_scroll = 0.0
        if preserve_scroll:
            try:
                _prev_scroll = (self.games_tree.yview()[0] if self._view_mode == "table"
                                 else self.games_canvas.yview()[0])
            except Exception:
                _prev_scroll = 0.0
        status_param = _collection_status_params(self.collection_status_labels)
        with db.connect() as c:
            games = db.list_games(c, self.search_var.get().strip(), status=status_param)
            total_count = db.count_games(c, status=status_param)
            self._total_games_unfiltered = db.count_games(c, status="all")
            open_loans = {
                row["game_id"]: row
                for row in c.execute(
                    """
                    SELECT loans.*, users.first_name, users.last_name
                    FROM loans JOIN users ON users.id = loans.user_id
                    WHERE loans.returned_at IS NULL
                    """
                )
            }
            play_counts = db.play_counts(c)
            all_tags = ["Any"] + db.all_tags(c)
            # Only show collections that still have games — an emptied collection
            # drops its tab automatically.
            self._collections = [r for r in db.list_collections(c) if r["game_count"] > 0]
            self._gc_map = db.game_collection_map(c)
            # The collection this device claimed as "mine", by BGG username.
            # None → no claim (or that collection is gone), so check-out is
            # offered for every game.
            _claimed = self.settings.get("claimed_bgg_username")
            self._claimed_collection_id = (
                db.collection_id_for_username(c, _claimed) if _claimed else None)

        # Grey out the search field when the library has no games at all —
        # re-evaluated on every refresh, not just at startup.
        if hasattr(self, "search_entry"):
            if self._total_games_unfiltered == 0:
                self.search_entry.state(["disabled"])
            else:
                self.search_entry.state(["!disabled"])

        # Refresh tag dropdown (preserve selection if tag still exists)
        cur_tag = self.tag_filter_var.get()
        self.tag_filter_cb["values"] = all_tags
        if cur_tag not in all_tags:
            self.tag_filter_var.set("Any")

        self._refresh_collection_bar()
        games = self._apply_filters(list(games), open_loans)
        self._refresh_chips()
        self._update_collection_filter_button()

        # Apply sort (card view and table view both respect this)
        sort_key = getattr(self, '_sort_var', None)
        sort_val  = sort_key.get() if sort_key else "Title (A–Z)"
        if sort_val == "Year (newest)":
            games = sorted(games, key=lambda g: g["year"] or 0, reverse=True)
        elif sort_val == "Most played":
            games = sorted(games, key=lambda g: play_counts.get(g["bgg_id"], 0), reverse=True)
        elif sort_val == "Complexity ↑":
            games = sorted(games, key=lambda g: g["weight"] or 0)
        elif sort_val == "Complexity ↓":
            games = sorted(games, key=lambda g: g["weight"] or 0, reverse=True)
        # Default "Title (A–Z)" is already the DB order

        # Update count label — "266 games" or "8 of 266 games" when filtered
        shown = len(games)
        if self._filters_active():
            self._count_label.configure(text=f"{shown} of {total_count} games")
        else:
            self._count_label.configure(text=f"{total_count} game{'s' if total_count != 1 else ''}")

        if self._view_mode == "table":
            self._refresh_table_view(games, open_loans, play_counts)
            self.games_tree.yview_moveto(_prev_scroll)
        else:
            self._refresh_card_view(games, open_loans, play_counts)
            if preserve_scroll:
                # Cards render lazily in batches of _CARD_BATCH as the user scrolls down —
                # right after a refresh, only the first batch exists, so the scrollregion
                # only reflects that partial content. Restoring a fractional position (e.g.
                # 0.4) against that much-shorter region lands nowhere near where 0.4 actually
                # was in the full list — usually right back at the top. Render every batch
                # first (same helper used before an A-Z jump), so the scrollregion matches
                # the full list before restoring a position within it.
                self._flush_card_batches()
            # games_inner's <Configure> handler is what recalculates games_canvas's
            # scrollregion, and that fires asynchronously after the card grid is rebuilt —
            # calling yview_moveto() here, synchronously, runs before it and gets the stale
            # (or default/zero) scrollregion, effectively landing back at the top. Defer it.
            self.after_idle(lambda: self.games_canvas.yview_moveto(_prev_scroll))

    def _filters_active(self) -> bool:
        return (
            any(v != "Any" for v in [self.players_var.get(), self.best_at_var.get(),
                                      self.time_var.get(), self.weight_var.get(),
                                      self.status_filter_var.get(),
                                      self.tag_filter_var.get(),
                                      self.coop_filter_var.get()])
            or self.collection_status_labels != {"All"}
            or self.exact_players_var.get()
            or self.unplayed_filter_var.get()
            or bool(self.search_var.get())
            or (len(self._collections) >= 2
                and (self._active_collection is not None or self._compare_mode != "off"))
        )

    # Cards are rendered in batches as the user scrolls, so a large library
    # opens fast instead of building every card widget up front.
    _CARD_BATCH = 60

    def _refresh_card_view(self, games, open_loans, play_counts) -> None:
        for card in self._cards:
            card.destroy()
        self._cards.clear()

        # Store the full set; _render_more_cards() builds it batch by batch.
        self._card_games = games
        self._card_open_loans = open_loans
        self._card_play_counts = play_counts
        self._cards_rendered = 0
        self._lazy_generation += 1   # cancel any in-flight loaders from a prior view

        if not games:
            msg = (
                "No games match your filters."
                if self._filters_active()
                else 'No games yet. Use File → Import from BGG… or Import collection CSV… to get started.'
            )
            empty = ttk.Label(self.games_inner, text=msg, style="Muted.TLabel",
                              padding=self.SP["xl"])
            empty.grid(row=0, column=0)
            self._cards.append(empty)
            self.after(80, lambda: self._update_alpha_bar([]))
            return

        self._render_more_cards()
        self.after(80, lambda g=games: self._update_alpha_bar(g))

    def _render_more_cards(self, _caller_manages_visibility: bool = False) -> None:
        """Build the next batch of card widgets (called initially and on scroll).

        _caller_manages_visibility=True skips hiding/showing the canvas around this one
        batch — _flush_card_batches() does that itself, once, around its whole run;
        toggling it per-batch here too would flicker the canvas hidden/visible between
        every batch instead of just staying hidden until everything is ready.
        """
        games = getattr(self, "_card_games", None)
        if not games:
            return
        start = self._cards_rendered
        if start >= len(games):
            return
        end = min(start + self._CARD_BATCH, len(games))

        if not _caller_manages_visibility:
            self.games_canvas.itemconfigure(self.games_window_id, state="hidden")
        lazy_queue: list[tuple] = []
        for game in games[start:end]:
            card, lazy = self._build_card(
                game, self._card_open_loans.get(game["bgg_id"]), self._card_play_counts)
            self._cards.append(card)
            lazy_queue.append(lazy)
        self._cards_rendered = end

        self._layout_cards(self.games_canvas.winfo_width())
        # Force Tk to fully process this batch's pending geometry — labels measured, text
        # actually placed — before anything can show it. A batch is up to 60 cards, each
        # with ~10 child widgets built back-to-back with nothing to yield to; without this,
        # a few could still be un-measured when the canvas becomes visible (they're built
        # correctly, just not yet actually laid out), showing as blank/missing title-and-
        # specs text until some unrelated later rebuild forces everything to be redone.
        # This is the real, universal fix — the earlier one only paused *between* batches
        # in the flush loop, which doesn't run at all for the very first (most common)
        # batch, so it could still happen browsing a freshly-opened or freshly-filtered list.
        self.update_idletasks()
        if not _caller_manages_visibility:
            self.games_canvas.itemconfigure(self.games_window_id, state="normal")

        threading.Thread(
            target=self._lazy_load_images,
            args=(lazy_queue, self._lazy_generation),
            daemon=True,
        ).start()

    def _update_single_card(self, bgg_id: int) -> bool:
        """Swap just one game's card in place — its badge, button, star, ribbons —
        instead of tearing down and rebuilding the whole Games list for a change that
        only affects one card. That's the actual fix for check-out/check-in (and
        favorite/insert/unplayed toggles) visibly resetting your scroll position: those
        all used to call refresh_games(), which destroys and rebuilds every card in the
        library — hundreds of widgets — to update one badge, and every scroll/geometry
        timing bug chased across the last several releases came from trying to make
        that huge, unnecessary rebuild happen reliably. Doing a single-card swap instead
        means there's no full rebuild to get the timing right on in the first place.

        Returns True if it handled it this way. Returns False when the caller should
        fall back to a full refresh_games(preserve_scroll=True) instead — because this
        game would now need to newly appear in, or disappear from, the current filtered/
        searched view (a status/favorite/unplayed filter is active and this change flips
        whether the game matches it), which is an insertion/removal, not a simple swap,
        or because it isn't currently showing as a card at all (e.g. Table view, or the
        action was taken from the Dashboard/History/a friend's popup while it wasn't
        rendered) so there's nothing to swap here.
        """
        if self._view_mode not in ("cards", "shelf"):
            self._last_single_card_fail_reason = "not card view"
            return False
        idx = next((i for i, c in enumerate(self._cards)
                    if getattr(c, "_bgg_id", None) == bgg_id), None)
        if idx is None:
            self._last_single_card_fail_reason = "card not found"
            return False

        with db.connect() as c:
            game = db.get_game(c, bgg_id)
            if game is None:
                self._last_single_card_fail_reason = "game not found"
                return False
            loan = db.open_loan_for_game(c, bgg_id)

        if not self._apply_filters([game], {bgg_id: loan} if loan else {}):
            self._last_single_card_fail_reason = "filtered out"
            return False   # would need to disappear from the current view

        old_card = self._cards[idx]
        old_card.destroy()
        new_card, lazy = self._build_card(game, loan, self._card_play_counts)
        self._cards[idx] = new_card

        # Same row/col math as _layout_cards() — lands in the exact cell the old card
        # occupied, since idx and the column count haven't changed.
        card_w = _CARD_SIZES[self._card_size]["card_w"]
        gap = 16
        cols = max(1, (self.games_canvas.winfo_width() - gap) // (card_w + gap))
        r, c = divmod(idx, cols)
        new_card.grid(row=r, column=c, padx=gap // 2, pady=gap // 2, sticky="nsew")
        self.update_idletasks()

        threading.Thread(
            target=self._lazy_load_images,
            args=([lazy], self._lazy_generation),
            daemon=True,
        ).start()
        return True

    def _refresh_after_game_change(self, bgg_ids) -> None:
        """After a check-out/check-in/favorite/insert/unplayed change to one or more
        specific games: update just those cards in place when possible, falling back to
        one full refresh_games(preserve_scroll=True) if any of them can't be (see
        _update_single_card) — covers every affected game either way.
        """
        self._last_single_card_fail_reason = None
        results = [self._update_single_card(bid) for bid in bgg_ids]
        if not all(results):
            self.refresh_games(preserve_scroll=True)

    def _flush_card_batches(self) -> None:
        """Render all remaining card batches now (used before an A–Z jump, and to
        restore scroll position after a refresh — see refresh_games)."""
        if self._cards_rendered >= len(getattr(self, "_card_games", [])):
            return
        # Hidden for the whole run, not toggled per-batch — otherwise the canvas visibly
        # flickers/blanks between every batch instead of one clean transition at the end.
        self.games_canvas.itemconfigure(self.games_window_id, state="hidden")
        while self._cards_rendered < len(getattr(self, "_card_games", [])):
            self._render_more_cards(_caller_manages_visibility=True)
            # The normal scroll-triggered path (_card_yscroll) defers each batch via
            # after_idle, which incidentally gives Tk's geometry manager a chance to
            # fully settle each batch's widgets before the next one starts. Looping
            # here with no pause at all skipped that — Tk could fall behind on laying
            # out the earliest batches' labels, which then rendered with zero size
            # (present, correctly built, just never actually measured/placed) until
            # some later, unrelated full rebuild forced everything to be redone.
            # update_idletasks() still processes that pending geometry work even while
            # the canvas item stays hidden, so this doesn't reintroduce the flicker.
            self.update_idletasks()
        self.games_canvas.itemconfigure(self.games_window_id, state="normal")

    def _card_yscroll(self, first: str, last: str) -> None:
        """Scrollbar callback: keep the bar in sync and load more cards as the
        bottom approaches."""
        self._card_scroll.set(first, last)
        try:
            if float(last) > 0.9 and self._cards_rendered < len(getattr(self, "_card_games", [])):
                self.after_idle(self._render_more_cards)
        except (ValueError, tk.TclError):
            pass

    # ---------- lazy image loading ----------

    def _lazy_load_images(self, items: list[tuple], generation: int) -> None:
        """Background thread: open PIL images and post each one back to the main thread.

        PhotoImage creation is intentionally left to the main thread so we never
        call Tkinter from a worker thread.
        """
        for canvas, img_id, game in items:
            if self._lazy_generation != generation:
                return   # a newer refresh has started — stop immediately

            path = game["image_path"]
            if not path or not Path(path).exists():
                continue  # no file on disk; placeholder is fine

            # Size the image to the actual canvas so it never overflows
            ch = getattr(canvas, "_card_height", 200)
            cw = getattr(canvas, "_card_width",  260)
            cache_key = (path, ch)

            # If already cached at this size, just reuse it
            if cache_key in self._image_cache:
                tk_img = self._image_cache[cache_key]
                self.after(0, lambda c=canvas, i=img_id, im=tk_img:
                           self._apply_lazy_image(c, i, im))
                continue

            # Disk I/O + PIL resize in the background
            try:
                pil_img = Image.open(path)
                pil_img.thumbnail((cw, ch))
            except (OSError, ValueError):
                continue

            self.after(0, lambda c=canvas, i=img_id, p=pil_img, ck=cache_key:
                       self._apply_lazy_image_from_pil(c, i, p, ck))

    def _apply_lazy_image(self, canvas: tk.Canvas, img_id: int,
                          tk_img: ImageTk.PhotoImage) -> None:
        """Main thread: update a card's canvas with an already-created PhotoImage."""
        try:
            if canvas.winfo_exists():
                canvas.itemconfigure(img_id, image=tk_img)
                canvas._card_img_ref = tk_img
                # Hide the cover-title text overlay now that a real image is showing
                tid = getattr(canvas, "_cover_title_id", None)
                if tid:
                    canvas.itemconfigure(tid, state="hidden")
        except tk.TclError:
            pass

    def _apply_lazy_image_from_pil(self, canvas: tk.Canvas, img_id: int,
                                    pil_img: "Image.Image", cache_key) -> None:
        """Main thread: convert a PIL Image → PhotoImage, cache it, show it."""
        try:
            if not canvas.winfo_exists():
                return
            tk_img = ImageTk.PhotoImage(pil_img)
            self._image_cache[cache_key] = tk_img
            canvas.itemconfigure(img_id, image=tk_img)
            canvas._card_img_ref = tk_img
            # Hide the cover-title text overlay now that a real image is showing
            tid = getattr(canvas, "_cover_title_id", None)
            if tid:
                canvas.itemconfigure(tid, state="hidden")
        except tk.TclError:
            pass

    # ---------- A–Z jump bar ----------

    def _update_alpha_bar(self, games: list) -> None:
        """Rebuild the vertical A–Z strip from the current ordered game list."""
        # Map letter → index of the first card starting with that letter
        letter_idx: dict[str, int] = {}
        for i, g in enumerate(games):
            first = (g["name"] or "#")[0].upper()
            if first.isalpha() and first not in letter_idx:
                letter_idx[first] = i

        for w in self._alpha_bar.winfo_children():
            w.destroy()

        # Top spacer so letters don't start flush with the very top edge
        tk.Frame(self._alpha_bar, bg=C_BG, height=4).pack()

        for letter in "ABCDEFGHIJKLMNOPQRSTUVWXYZ":
            idx = letter_idx.get(letter)
            active = idx is not None
            lbl = tk.Label(
                self._alpha_bar,
                text=letter,
                font=("Segoe UI", 9, "bold" if active else "normal"),
                fg=C_BLUE_600 if active else C_INK_600,
                bg=C_BG,
                cursor="hand2" if active else "",
                pady=1, padx=2,
            )
            lbl.pack(fill="x")
            if active:
                lbl.bind("<Button-1>",
                         lambda e, i=idx: self._scroll_to_card(i))
                lbl.bind("<Enter>", lambda e, lb=lbl: lb.configure(bg=C_PALE))
                lbl.bind("<Leave>", lambda e, lb=lbl: lb.configure(bg=C_BG))

    def _scroll_to_card(self, card_idx: int) -> None:
        """Scroll the card canvas so the card at card_idx is near the top."""
        # The target card may not be built yet (cards load in batches) — render
        # everything up to it first.
        if card_idx >= self._cards_rendered:
            self._flush_card_batches()
            self.update_idletasks()
        if card_idx >= len(self._cards):
            return
        card = self._cards[card_idx]
        try:
            if not card.winfo_exists():
                return
            y = card.winfo_y()
            total_h = self.games_inner.winfo_reqheight()
            canvas_h = self.games_canvas.winfo_height()
            if total_h > canvas_h:
                fraction = max(0.0, min(1.0, (y - 6) / total_h))
                self.games_canvas.yview_moveto(fraction)
        except tk.TclError:
            pass

    def _refresh_table_view(self, games, open_loans, play_counts) -> None:
        self.games_tree.delete(*self.games_tree.get_children())

        # Apply column sort
        if self._sort_col:
            def _key(g):
                c = self._sort_col
                if   c == "name":    return (g["name"] or "").lower()
                elif c == "year":    return g["year"] or 0
                elif c == "players": return g["min_players"] or 0
                elif c == "time":    return g["playing_time"] or g["max_playtime"] or g["min_playtime"] or 0
                elif c == "weight":  return g["weight"] or 0.0
                elif c == "rating":  return g["avg_rating"] or 0.0
                elif c == "best":    return g["best_players"] or ""
                elif c == "status":  return 0 if g["bgg_id"] in open_loans else 1
                elif c == "plays":   return play_counts.get(g["bgg_id"], 0)
                elif c == "fav":     return 0 if g["is_favorite"] else 1
                elif c == "insert":  return 0 if g["has_insert"] else 1
                elif c == "unplayed": return 0 if (g["own"] == 1 and g["is_unplayed"]) else 1
                return ""
            games = sorted(games, key=_key, reverse=self._sort_rev)

        self._table_games = list(games)

        if not games:
            # Nothing to insert — status bar already describes the state
            return

        for g in games:
            bgg_id  = g["bgg_id"]
            loan    = open_loans.get(bgg_id)
            n_plays = play_counts.get(bgg_id, 0)

            tags: list[str] = []
            # This order doesn't actually affect which color wins when a row has more than one
            # (that's decided by tag_configure() registration order, above) — kept status-first
            # anyway since it reads correctly and doesn't hurt.
            if g["own"] != 1 and g["bgg_status"] and g["bgg_status"] in bgg.STATUS_COLORS:
                tags.append(f"status_{g['bgg_status']}")
            if loan:
                tags.append("out")
            if g["is_favorite"]:
                tags.append("favorite")
            if g["is_expansion"]:
                tags.append("expansion")

            exp_prefix = "↳ " if g["is_expansion"] else ""
            self.games_tree.insert(
                "", "end", iid=str(bgg_id),
                tags=tags,
                values=(
                    "★" if g["is_favorite"] else "",
                    "✓" if g["has_insert"] else "",
                    "✓" if (g["own"] == 1 and g["is_unplayed"]) else "",
                    f"{exp_prefix}{g['name']}",
                    g["year"] or "—",
                    fmt_players(g["min_players"], g["max_players"]),
                    fmt_time(g["min_playtime"], g["max_playtime"], g["playing_time"]),
                    f"{g['weight']:.1f}" if g["weight"] else "—",
                    f"{g['avg_rating']:.1f}" if g["avg_rating"] else "—",
                    g["best_players"] or "—",
                    # Only owned games are ever loanable, so only they get an
                    # Out/Available status; other BGG statuses (Wishlist, For
                    # Trade, ...) show their status instead, with the row
                    # tinted per-status above so they stand apart.
                    (f"Out: {loan['first_name']} {loan['last_name']}".strip() if loan else "Available")
                    if g["own"] == 1 else bgg.STATUS_LABELS.get(g["bgg_status"], "—"),
                    n_plays if n_plays else "—",
                ),
            )
        self._stripe_rows(self.games_tree)

    def _sort_table(self, col: str) -> None:
        if self._sort_col == col:
            self._sort_rev = not self._sort_rev
        else:
            self._sort_col = col
            self._sort_rev = False

        _labels = {
            "fav": "★", "insert": "Insert", "unplayed": "Unplayed", "name": "Name", "year": "Year",
            "players": "Players", "time": "Time", "weight": "Complexity",
            "rating": "BGG ★", "best": "Best At", "status": "Status", "plays": "Plays",
        }
        for c, lbl in _labels.items():
            arrow = (" ▲" if not self._sort_rev else " ▼") if c == col else ""
            self.games_tree.heading(c, text=lbl + arrow)

    # ── Easier-to-read tables ─────────────────────────────────────────────
    def _table_row_height(self) -> int:
        """Comfortable row height for the body font at the current display scaling."""
        try:
            return max(32, int(tkfont.Font(font=self.FONTS["body"]).metrics("linespace") * 1.7))
        except Exception:
            return 36

    def _tidy_table(self, tree: ttk.Treeview, left=(), fit=None) -> None:
        """Left-align text columns (easier to scan down than centred text) and size the
        columns in `fit` ({col: widest sample text}) so their contents are never cut off."""
        f = tkfont.Font(font=self.FONTS["body"])
        for c in left:
            tree.column(c, anchor="w")
            tree.heading(c, anchor="w")
        for c, sample in (fit or {}).items():
            head = tree.heading(c, "text") + " ▼"
            w = max(f.measure(sample), tkfont.Font(font=self.FONTS["label"]).measure(head)) + 28
            tree.column(c, width=w, minwidth=w, stretch=False)

    def _stripe_rows(self, tree: ttk.Treeview) -> None:
        """Shade every other row so a long row is easy to follow across a wide window.
        Row tags that set their own background (status tints, checked out) still win,
        because they were configured first."""
        tree.tag_configure("odd_row", background=_mix(C_BG, C_LINE_100, 0.4))
        for i, iid in enumerate(tree.get_children("")):
            tags = [t for t in tree.item(iid, "tags") if t != "odd_row"]
            if i % 2:
                tags.append("odd_row")
            tree.item(iid, tags=tags)

    # ── Show / hide table columns ─────────────────────────────────────────
    def _add_column_chooser(self, tree: ttk.Treeview, key: str, keep: tuple = ("game",)) -> None:
        """Right-click any column heading of this table to show or hide columns. The choice
        is remembered in settings under hidden_columns[key]. Columns in `keep` (and the first
        column) can't be hidden, so a row always says what it is."""
        self._col_keep = getattr(self, "_col_keep", {})
        cols = list(tree["columns"])
        self._col_keep[key] = (set(keep) & set(cols)) | {cols[0]}
        hidden = set(self.settings.get("hidden_columns", {}).get(key, [])) - self._col_keep[key]
        tree.configure(displaycolumns=[c for c in cols if c not in hidden] or cols)

        def _on_heading_right_click(event):
            if tree.identify_region(event.x, event.y) == "heading":
                self._column_menu(tree, key, event.x_root, event.y_root)
                return "break"
        tree.bind("<Button-3>", _on_heading_right_click, add="+")

    def _column_menu(self, tree: ttk.Treeview, key: str, x: int, y: int) -> None:
        """Popup of checkboxes, one per column, plus Show all columns."""
        cols = list(tree["columns"])
        shown = [c for c in tree["displaycolumns"] if c != "#all"] or cols
        menu = tk.Menu(self, tearoff=0)
        menu.add_command(label="Show columns", state="disabled")
        menu._vars = []   # keep the BooleanVars alive while the menu is open
        for c in cols:
            label = tree.heading(c, "text").replace(" ▲", "").replace(" ▼", "").strip() or c.title()
            var = tk.BooleanVar(value=c in shown)
            menu._vars.append(var)
            menu.add_checkbutton(label=label, variable=var,
                                 state="disabled" if c in self._col_keep.get(key, ()) else "normal",
                                 command=lambda c=c, v=var: self._set_column_shown(tree, key, c, v.get()))
        menu.add_separator()
        menu.add_command(label="Show all columns",
                         command=lambda: self._set_column_shown(tree, key, None, True))
        try:
            menu.tk_popup(x, y)
        finally:
            menu.grab_release()

    def _set_column_shown(self, tree: ttk.Treeview, key: str, col, show: bool) -> None:
        cols = list(tree["columns"])
        all_hidden = self.settings.setdefault("hidden_columns", {})
        hidden = set(all_hidden.get(key, []))
        if col is None:
            hidden = set()
        elif show:
            hidden.discard(col)
        else:
            hidden.add(col)
        hidden -= self._col_keep.get(key, set())
        all_hidden[key] = sorted(hidden)
        config.save(self.settings)
        tree.configure(displaycolumns=[c for c in cols if c not in hidden] or cols)

    def _make_sortable(self, tree: ttk.Treeview, base_headings: dict) -> None:
        """Wire click-to-sort on every column heading of a Treeview. Sorts the
        already-populated rows in place, in-memory-and-DB-agnostic — works on
        any Treeview built with columns=(...). Call once after building the
        tree's headings; re-call after refreshing rows to keep the sort applied
        isn't necessary — call _reapply_sort(tree) instead if the row set changed."""
        for col in base_headings:
            tree.heading(col, command=lambda c=col: self._toggle_sort(tree, c, base_headings))

    def _toggle_sort(self, tree: ttk.Treeview, col: str, base_headings: dict) -> None:
        cur_col, cur_rev = self._tv_sort_state.get(id(tree), (None, False))
        reverse = (not cur_rev) if cur_col == col else False
        self._tv_sort_state[id(tree)] = (col, reverse)
        self._apply_sort(tree, col, reverse)
        for c, lbl in base_headings.items():
            arrow = (" ▲" if not reverse else " ▼") if c == col else ""
            tree.heading(c, text=lbl + arrow)

    def _apply_sort(self, tree: ttk.Treeview, col: str, reverse: bool) -> None:
        raw = self._tv_rawdata.get(id(tree), {})
        def keyfn(iid):
            row = raw.get(iid)
            if row is not None and col in row:
                return (0, row[col])
            v = tree.set(iid, col)
            try:
                return (0, float(v))
            except (ValueError, TypeError):
                return (1, v.lower())
        friends = tree is getattr(self, "members_tree", None)
        if friends:
            self._drop_friend_headings()
        items = list(tree.get_children(""))
        items.sort(key=keyfn, reverse=reverse)
        for index, iid in enumerate(items):
            tree.move(iid, "", index)
        if friends:
            self._group_friends()
        else:
            self._stripe_rows(tree)

    def _reapply_sort(self, tree: ttk.Treeview, base_headings: dict) -> None:
        """Re-apply the last sort for this tree after its rows were refreshed."""
        col, reverse = self._tv_sort_state.get(id(tree), (None, False))
        if col:
            self._apply_sort(tree, col, reverse)
        self._stripe_rows(tree)

    def _table_selected_game(self) -> Optional[dict]:
        sel = self.games_tree.selection()
        if not sel:
            return None
        bgg_id = int(sel[0])
        return next((g for g in self._table_games if g["bgg_id"] == bgg_id), None)

    def _on_table_double_click(self, event: tk.Event) -> None:
        row = self.games_tree.identify_row(event.y)
        if not row:
            return
        self.games_tree.selection_set(row)
        game = next((g for g in self._table_games if g["bgg_id"] == int(row)), None)
        if game:
            self._toggle_checkout(game)

    def _toggle_checkout(self, game) -> None:
        """Double-click quick action: check in if out, check out if available."""
        with db.connect() as c:
            loan = c.execute(
                "SELECT * FROM loans WHERE game_id = ? AND returned_at IS NULL",
                (game["bgg_id"],),
            ).fetchone()
        if loan:
            self.on_check_in(game)
        else:
            self.on_check_out(game)

    def _on_table_return(self, event: tk.Event) -> None:
        game = self._table_selected_game()
        if game:
            self.show_details(game)

    def _on_table_right_click(self, event: tk.Event) -> None:
        row = self.games_tree.identify_row(event.y)
        if not row:
            return
        self._show_table_context_menu(row, event.x_root, event.y_root)

    def _on_table_menu_key(self, event: tk.Event) -> None:
        """Keyboard equivalent of right-click (Menu key / Shift+F10) — opens the
        same context menu for the focused row, anchored under that row instead
        of the mouse cursor."""
        row = self.games_tree.focus() or (self.games_tree.selection() or (None,))[0]
        if not row:
            return
        bbox = self.games_tree.bbox(row)
        if not bbox:
            return
        x_root = self.games_tree.winfo_rootx() + bbox[0] + 20
        y_root = self.games_tree.winfo_rooty() + bbox[1] + bbox[3]
        self._show_table_context_menu(row, x_root, y_root)

    def _show_table_context_menu(self, row: str, x_root: int, y_root: int) -> None:
        # Right-clicking (or keyboard-menu-ing) a row that's already part of a
        # multi-row selection keeps that selection (so the bulk menu applies to
        # all of them); triggering outside it collapses the selection to just
        # that row.
        if row not in self.games_tree.selection():
            self.games_tree.selection_set(row)
        sel = self.games_tree.selection()

        if len(sel) > 1:
            games = [g for g in self._table_games if g["bgg_id"] in {int(s) for s in sel}]
            menu = tk.Menu(self, tearoff=0)
            menu.add_command(label=f"Mark {len(games)} Games as Has 3D Insert",
                              command=lambda: self._bulk_set_insert(games, True))
            menu.add_command(label=f"Clear 3D Insert on {len(games)} Games",
                              command=lambda: self._bulk_set_insert(games, False))
            menu.add_separator()
            # One toggle: when every selected game is already marked it clears
            # the mark instead (mirrors the mobile Unplayed / Played button).
            if all(g["is_unplayed"] for g in games):
                menu.add_command(label=f"Clear Not Played Yet on {len(games)} Games",
                                  command=lambda: self._bulk_set_unplayed(games, False))
            else:
                menu.add_command(label=f"Mark {len(games)} Games as Not Played Yet",
                                  command=lambda: self._bulk_set_unplayed(games, True))
            menu.tk_popup(x_root, y_root)
            return

        game = next((g for g in self._table_games if g["bgg_id"] == int(row)), None)
        if not game:
            return

        with db.connect() as c:
            loan = c.execute(
                "SELECT * FROM loans WHERE game_id = ? AND returned_at IS NULL",
                (game["bgg_id"],),
            ).fetchone()

        menu = tk.Menu(self, tearoff=0)
        # Only owned games are ever loanable — no Check In/Out for others.
        if loan:
            menu.add_command(label="Check In",  command=lambda: self.on_check_in(game))
        elif game["own"] == 1:
            menu.add_command(label="Check Out", command=lambda: self.on_check_out(game))
        menu.add_command(label="Log Play…",    command=lambda: self.on_log_play(game))
        menu.add_separator()
        menu.add_command(label="Details…",     command=lambda: self.show_details(game))
        menu.add_command(label="Edit Game…",   command=lambda: self.on_edit_game(game))
        menu.add_command(label="Set Image…",   command=lambda: self.on_set_image(game))
        self._add_unplayed_item(menu, game)

        fav_lbl = "Remove from Favorites" if game["is_favorite"] else "Add to Favorites"
        menu.add_command(label=fav_lbl,        command=lambda: self.on_toggle_favorite(game))
        self._add_collection_remove_item(menu, game)
        menu.add_separator()
        menu.add_command(label="Delete Game…", command=lambda: self.on_delete_game(game))
        menu.tk_popup(x_root, y_root)

    def _add_unplayed_item(self, menu: tk.Menu, game) -> None:
        """Right-click item to mark / clear "not played yet" on one game. Shown
        only when it applies (owned + no plays, or already marked)."""
        if game["is_unplayed"]:
            menu.add_command(label="Clear Not Played Yet",
                             command=lambda: self._bulk_set_unplayed([game], False))
        elif game["own"] == 1:
            with db.connect() as c:
                ok = db.unplayed_eligible(c, game["bgg_id"])
            if ok:
                menu.add_command(label="Mark as Not Played Yet",
                                 command=lambda: self._bulk_set_unplayed([game], True))

    def _bulk_set_unplayed(self, games: list, value: bool) -> None:
        with db.connect() as c:
            changed, skipped = db.set_unplayed(c, [g["bgg_id"] for g in games], value)
        self.refresh_games(preserve_scroll=True)
        if value and changed == 0:
            messagebox.showinfo("Not played yet", db.UNPLAYED_NONE_ELIGIBLE, parent=self)
        elif value:
            msg = f"Marked {changed} game{'s' if changed != 1 else ''} as not played yet."
            if skipped:
                msg += (f" Skipped {skipped} (games with a logged play, and games "
                        f"you don't own, can't be marked).")
            self.status(msg)
        else:
            self.status(f"Cleared the mark on {changed} game{'s' if changed != 1 else ''}.")

    def _bulk_set_insert(self, games: list, value: bool) -> None:
        with db.connect() as c:
            for game in games:
                db.set_insert(c, game["bgg_id"], value)
        self.refresh_games(preserve_scroll=True)

    def _build_card(self, game, loan, play_counts: dict) -> tuple:
        """Build one game card per the design-system .card spec.

        Layout, top → bottom:
          • full-width cover image (200px) with the favourite ★ overlaid on the
            cover's top-right corner, and an Expansion ribbon on the bottom-left
          • status badge  (● + word + colour — never colour alone)
          • optional loaned-to line
          • card title (13 bold) + year (11, ink-600)
          • specs row (players · time) and best-at (star colour)
          • insert / plays meta badges
          • ONE filled primary action, then a 2-col Ghost action grid
        """
        SP = self.SP
        out_to = None
        if loan is not None:
            out_to = f"{loan['first_name']} {loan['last_name']}".strip()

        bgg_id    = game["bgg_id"]
        is_fav    = bool(game["is_favorite"])
        has_insert = bool(game["has_insert"])
        n_plays   = play_counts.get(bgg_id, 0)
        due       = loan["due_date"] if loan else None

        # ── status badge (text + dot + colour) ──────────────────────────────
        # Only owned games are ever loanable, so only they get an Available/
        # Checked out/Overdue badge; every other BGG status (Wishlist, For
        # Trade, ...) gets its own colored badge instead, so the different
        # statuses stand apart at a glance.
        if game["own"] == 1:
            if out_to:
                overdue = bool(due and due < datetime.now().strftime("%Y-%m-%d"))
                if overdue:
                    badge_txt, badge_bg, badge_fg = "● Overdue", C_DR_BG, C_DR_TEXT
                else:
                    badge_txt, badge_bg, badge_fg = "● Checked out", C_WN_BG, C_WN_TEXT
            else:
                badge_txt, badge_bg, badge_fg = "● Available", C_OK_BG, C_OK_TEXT
        elif game["bgg_status"] and game["bgg_status"] in bgg.STATUS_COLORS:
            _sc = bgg.STATUS_COLORS[game["bgg_status"]]
            badge_txt = bgg.STATUS_LABELS.get(game["bgg_status"], game["bgg_status"])
            badge_bg, badge_fg = _sc["bg"], _sc["text"]
        else:
            badge_txt, badge_bg, badge_fg = "", C_SURFACE, C_INK_500

        overdue = bool(out_to and due and due < datetime.now().strftime("%Y-%m-%d"))

        # ── size config ───────────────────────────────────────────────────────
        _sz   = _CARD_SIZES[self._card_size]
        _IH   = _sz["cover_h"]
        _ts   = _sz["title"]                           # title font pt
        _ss   = _sz["sub"]                             # sub-text font pt
        _wrap = _sz["wrap"]
        _cf   = ("Segoe UI", max(11, _ts - 4), "bold") # cover name overlay font

        # ── card shell ────────────────────────────────────────────────────────
        card = tk.Frame(self.games_inner, bg=C_SURFACE,
                        highlightbackground=C_LINE_200, highlightthickness=1, bd=0)
        card._bgg_id = bgg_id   # looked up by _update_single_card() to swap just this one

        # ── cover: gradient placeholder + game-name overlay + star chip ───────
        # Store cover dimensions so the lazy loader can resize to fit exactly.
        img_canvas = tk.Canvas(card, height=_IH, highlightthickness=0, bd=0)
        img_canvas._card_height = _IH
        img_canvas._card_width  = _sz["card_w"]
        img_canvas.pack(fill="x")

        # Gradient placeholder image (replaced when real photo loads)
        ph = self._get_gradient_placeholder(bgg_id)
        _img_id = img_canvas.create_image(130, _IH // 2, anchor="center")
        img_canvas.itemconfigure(_img_id, image=ph)
        img_canvas._card_img_ref = ph

        # Game-name text overlay (uppercase, white, centered on cover)
        # Hidden once a real cover image is loaded
        cover_lines = self._cover_title_lines(game["name"])
        _title_id = img_canvas.create_text(
            130, _IH // 2,
            text="\n".join(cover_lines),
            fill="white", font=_cf,
            anchor="center", justify="center",
        )
        img_canvas._cover_title_id = _title_id  # lazy-loader hides this

        # Keep the cover image + title overlay centred on resize. (The favourite
        # star now lives in the card body, next to the status badge.)
        def _place_overlays(e=None, iid=_img_id, h=_IH):
            w = img_canvas.winfo_width()
            img_canvas.coords(iid, w // 2, h // 2)
            img_canvas.coords(_title_id, w // 2, h // 2)
        img_canvas.bind("<Configure>", _place_overlays)

        # Expansion ribbon — bottom-left of cover, sized to fit the label so it
        # never clips (the text width grows with DPI / card size).
        _stack_top = _IH   # y where the next bottom-left ribbon must end
        if game["is_expansion"]:
            _exp_id = img_canvas.create_text(
                SP["sm"], _IH - 12, anchor="w", text="Expansion",
                fill=C_BLUE_800, font=self.FONTS["label"])
            bb = img_canvas.bbox(_exp_id)
            x2 = (bb[2] + SP["sm"]) if bb else 90
            y1 = (bb[1] - 3) if bb else (_IH - 22)
            _exp_bg = img_canvas.create_rectangle(0, y1, x2, _IH,
                                                  fill=C_BLUE_050, outline="")
            img_canvas.tag_lower(_exp_bg, _exp_id)   # behind the text, above the image
            _stack_top = y1

        # "Not played yet" — a diagonal folded-corner ribbon across the bottom-left of the
        # cover, matching mobile exactly (same geometry, same theme colour C_CARDS[1], same
        # white/bold/uppercase label) rather than desktop's old plain horizontal bar. Fill is
        # the active theme's second card colour with white text; the label is text, so the
        # meaning never relies on colour alone.
        if game["own"] == 1 and game["is_unplayed"]:
            # Place the text first at a nominal spot, then measure its actual rendered
            # bounding box and shift so it's fully on-canvas — the label's real size
            # depends on font metrics/DPI that can't be predicted from fixed coordinates
            # (a hand-picked position clipped straight through the middle of the text
            # itself, not just the band's decorative tail, which is fine to clip).
            cx, cy = 24, _stack_top - 24
            _up_text_id = img_canvas.create_text(
                cx, cy, text="UNPLAYED", fill="#FFFFFF",
                font=("Segoe UI", 8, "bold"), angle=45)
            bb = img_canvas.bbox(_up_text_id)
            if bb:
                dx = max(0, -bb[0]) + 2          # push right if it ran off the left edge
                dy = min(0, _stack_top - bb[3]) - 2  # push up if it ran past the bottom
                if dx or dy:
                    cx, cy = cx + dx, cy + dy
                    img_canvas.coords(_up_text_id, cx, cy)

            # Band centre matches the (possibly nudged) text centre. Same proportions as
            # mobile's ribbon; nudged up above the Expansion bar (via _stack_top) when a
            # game happens to be both, so the two don't overlap.
            band_len, band_th = 108, 18
            angle = math.radians(45)
            cos_a, sin_a = math.cos(angle), math.sin(angle)
            def _rot(dx, dy):
                # Tk canvas y grows downward, so this rotation direction is what actually
                # renders as a band running from the lower-left up to the upper-right.
                return (cx + dx * cos_a + dy * sin_a, cy - dx * sin_a + dy * cos_a)
            half_l, half_t = band_len / 2, band_th / 2
            corners = [_rot(-half_l, -half_t), _rot(half_l, -half_t),
                       _rot(half_l, half_t), _rot(-half_l, half_t)]
            _up_bg = img_canvas.create_polygon(corners, fill=C_CARDS[1], outline="")
            img_canvas.tag_lower(_up_bg, _up_text_id)   # behind the text, above the image

        # ── card body ──────────────────────────────────────────────────────────
        _is_sm = self._card_size == "sm"
        body = tk.Frame(card, bg=C_SURFACE,
                        padx=SP["sm"] if _is_sm else SP["lg"], pady=SP["sm"])
        body.pack(fill="both", expand=True)

        # Status badge (left) + favourite star (right) on one row.
        status_row = tk.Frame(body, bg=C_SURFACE)
        status_row.pack(fill="x", pady=(0, SP["xs"]))
        tk.Label(status_row, text=badge_txt, bg=badge_bg, fg=badge_fg,
                 font=("Segoe UI", 12, "bold"), padx=10, pady=4).pack(side="left")
        _star_lbl = tk.Label(
            status_row, text="★" if is_fav else "☆",
            bg=C_SURFACE, fg=C_STAR_FILL if is_fav else C_INK_500,
            font=("Segoe UI", 17, "bold"), cursor="hand2", padx=SP["sm"],
            takefocus=1, highlightthickness=2, highlightbackground=C_SURFACE,
            highlightcolor=C_BLUE_600)
        _star_lbl.pack(side="right")
        _toggle_fav = lambda e=None, g=game: self.on_toggle_favorite(g)
        _star_lbl.bind("<Button-1>", _toggle_fav)
        _star_lbl.bind("<Return>", _toggle_fav)
        _star_lbl.bind("<space>", _toggle_fav)
        # tk.Label has no built-in focus ring — draw one ourselves so keyboard
        # users can see where focus is (the star is otherwise mouse-only-looking).
        _star_lbl.bind("<FocusIn>", lambda e, w=_star_lbl: w.configure(highlightbackground=C_BLUE_600))
        _star_lbl.bind("<FocusOut>", lambda e, w=_star_lbl: w.configure(highlightbackground=C_SURFACE))

        # Title (prototype: 16px bold) + year (prototype: 13px ink-600)
        tk.Label(body, text=_shorten(game["name"]),
                 bg=C_SURFACE, fg=C_INK_900, font=("Segoe UI", _ts, "bold"),
                 wraplength=_wrap, justify="left", anchor="w").pack(anchor="w")
        if game["year"]:
            tk.Label(body, text=str(game["year"]), bg=C_SURFACE, fg=C_INK_600,
                     font=("Segoe UI", _ss)).pack(anchor="w")

        # Specs row (prototype: 13.5px ink-600)
        info = (
            f"\U0001f465 {fmt_players(game['min_players'], game['max_players'])}  "
            f"⏱ {fmt_time(game['min_playtime'], game['max_playtime'], game['playing_time'])}"
        )
        tk.Label(body, text=info, bg=C_SURFACE, fg=C_INK_600,
                 font=("Segoe UI", _ss)).pack(anchor="w", pady=(SP["xs"], 0))

        # Best-at (prototype: 13px bold, star colour)
        if game["best_players"]:
            tk.Label(body, text=f"★ Best at {game['best_players']}",
                     bg=C_SURFACE, fg=C_STAR_TEXT,
                     font=("Segoe UI", _ss, "bold")).pack(anchor="w")

        # Meta badges: insert / plays
        if has_insert or n_plays:
            badge_row = tk.Frame(body, bg=C_SURFACE)
            badge_row.pack(anchor="w", pady=(SP["xs"], 0))
            if has_insert:
                tk.Label(badge_row, text="📦 Insert", bg=C_BLUE_050, fg=C_BLUE_700,
                         font=("Segoe UI", 9, "bold"), padx=SP["sm"] - 2, pady=1
                         ).pack(side="left", padx=(0, SP["xs"]))
            if n_plays:
                tk.Label(badge_row,
                         text=f"🎮 {n_plays} play{'s' if n_plays != 1 else ''}",
                         bg=C_OK_BG, fg=C_OK_TEXT,
                         font=("Segoe UI", 9, "bold"), padx=SP["sm"] - 2, pady=1
                         ).pack(side="left")

        # ── actions ────────────────────────────────────────────────────────────
        # Expanding spacer pushes buttons to the row's baseline
        tk.Frame(body, bg=C_SURFACE).pack(fill="both", expand=True)

        # Primary button — full width. When a collection has been claimed as
        # "mine", only games from my collection can be checked out, so the
        # Check Out button is hidden for games in other collections. Only
        # owned games are ever loanable at all, so non-owned games (Wishlist,
        # For Trade, ...) get no Check In/Out button or "Not in your
        # collection" label here — nothing loan-related applies to them.
        claimed_cid = getattr(self, "_claimed_collection_id", None)
        can_checkout = (claimed_cid is None) or (
            claimed_cid in self._gc_map.get(bgg_id, set()))
        if out_to:
            ttk.Button(body, text="Check In",
                       command=lambda g=game: self.on_check_in(g)
                       ).pack(fill="x", pady=(0, SP["xs"]))
        elif game["own"] != 1:
            pass
        elif can_checkout:
            ttk.Button(body, text="Check Out",
                       command=lambda g=game: self.on_check_out(g)
                       ).pack(fill="x", pady=(0, SP["xs"]))
        else:
            tk.Label(body, text="Not in your collection",
                     bg=C_SURFACE, fg=C_INK_500, font=("Segoe UI", 9),
                     pady=4).pack(fill="x", pady=(0, SP["xs"]))

        if not _is_sm:
            sec = tk.Frame(body, bg=C_SURFACE)
            sec.pack(fill="x")
            sec.columnconfigure(0, weight=1)
            sec.columnconfigure(1, weight=1)
            ttk.Button(sec, text="Details", style="Ghost.TButton",
                       command=lambda g=game: self.show_details(g)
                       ).grid(row=0, column=0, sticky="ew", padx=(0, 2))
            if overdue:
                ttk.Button(sec, text="Remind", style="Ghost.TButton",
                           command=lambda g=game: self._remind_borrower(g)
                           ).grid(row=0, column=1, sticky="ew", padx=(2, 0))
            else:
                ttk.Button(sec, text="Log Play", style="Ghost.TButton",
                           command=lambda g=game: self.on_log_play(g)
                           ).grid(row=0, column=1, sticky="ew", padx=(2, 0))

        # Shelf view: just the cover, with a coloured strip under it when the game is out
        # (amber) or overdue (red). Name, status and buttons are still on the Details window.
        if self._view_mode == "shelf":
            body.pack_forget()
            if out_to:
                tk.Frame(card, bg=C_DR_SOLID if overdue else C_WN_SOLID, height=6).pack(fill="x")

        # Hover: lift card border
        card.bind("<Enter>", lambda e: card.configure(highlightbackground=C_INK_500))
        card.bind("<Leave>", lambda e: card.configure(highlightbackground=C_LINE_200))

        # Right-click context menu; single click (on the card itself, not a button) opens
        # Details, like tapping a game on mobile; double-click = quick check-in/out toggle.
        # The single-click is delayed briefly so a double-click doesn't also open Details
        # right before it toggles checkout.
        def _card_right_click(event, g=game):
            self._show_card_context_menu(event, g)
        def _card_single_click(event, g=game, w=card):
            pending = getattr(w, "_click_after_id", None)
            if pending:
                w.after_cancel(pending)
            w._click_after_id = w.after(
                250, lambda: (setattr(w, "_click_after_id", None), self.show_details(g)))
        def _card_double_click(event, g=game, w=card):
            pending = getattr(w, "_click_after_id", None)
            if pending:
                w.after_cancel(pending)
                w._click_after_id = None
            self._toggle_checkout(g)
        _rc_targets = [card, img_canvas, body]
        if not _is_sm:
            _rc_targets.append(sec)
        for w in _rc_targets:
            w.bind("<Button-3>", _card_right_click)
            w.bind("<Button-1>", _card_single_click)
            w.bind("<Double-Button-1>", _card_double_click)

        # Explicit recursive MouseWheel binding — a global bind_all is also in
        # place, but per-widget binding avoids relying on Tk's event-routing
        # edge cases and guarantees scroll works no matter what part of the
        # card the pointer is over.
        self._bind_wheel_recursive(card)

        return card, (img_canvas, _img_id, game)

    # ---------- card cover helpers ----------

    def _get_gradient_placeholder(self, bgg_id: int) -> ImageTk.PhotoImage:
        """Return a cached PIL gradient image for this game's palette slot."""
        palette_idx = bgg_id % len(self._COVER_PALETTES)
        if palette_idx not in self._gradient_cache:
            c1, c2 = self._COVER_PALETTES[palette_idx]
            def _parse(h): return (int(h[1:3],16), int(h[3:5],16), int(h[5:7],16))
            r1,g1,b1 = _parse(c1);  r2,g2,b2 = _parse(c2)
            W, H = 300, 200
            # Build a 1-px-wide vertical gradient strip, then resize to full size
            strip = Image.new("RGB", (1, H))
            for y in range(H):
                t = y / (H - 1)
                strip.putpixel((0, y), (
                    int(r1 + (r2-r1)*t),
                    int(g1 + (g2-g1)*t),
                    int(b1 + (b2-b1)*t),
                ))
            img = strip.resize((W, H), Image.NEAREST)
            self._gradient_cache[palette_idx] = ImageTk.PhotoImage(img)
        return self._gradient_cache[palette_idx]

    def _cover_title_lines(self, name: str, max_chars: int = 14) -> list[str]:
        """Split a game name into short uppercase lines for the cover overlay."""
        words = name.upper().split()
        lines: list[str] = []
        current = ""
        for word in words:
            candidate = (current + " " + word).strip()
            if len(candidate) <= max_chars:
                current = candidate
            else:
                if current:
                    lines.append(current)
                current = word
        if current:
            lines.append(current)
        return lines[:4]   # cap at 4 lines so text stays readable

    def _remind_borrower(self, game) -> None:
        """Show a reminder dialog for an overdue game."""
        with db.connect() as c:
            loan = c.execute(
                """SELECT loans.*, users.first_name, users.last_name
                   FROM loans JOIN users ON users.id = loans.user_id
                   WHERE loans.game_id = ? AND loans.returned_at IS NULL""",
                (game["bgg_id"],),
            ).fetchone()
        if not loan:
            return
        name = f"{loan['first_name']} {loan['last_name']}".strip()
        due  = fmt_date(loan["due_date"]) or "no due date set"
        messagebox.showinfo(
            "Remind borrower",
            f"\"{game['name']}\" is overdue.\n\n"
            f"Borrower:  {name}\n"
            f"Due date:  {due}\n\n"
            "Contact them to arrange a return.",
        )

    def _show_card_context_menu(self, event: tk.Event, game) -> None:
        """Right-click context menu for a game card — mirrors the table-view menu."""
        with db.connect() as c:
            loan = c.execute(
                "SELECT * FROM loans WHERE game_id = ? AND returned_at IS NULL",
                (game["bgg_id"],),
            ).fetchone()

        menu = tk.Menu(self, tearoff=0)
        # Only owned games are ever loanable — no Check In/Out for others.
        if loan:
            menu.add_command(label="Check In",  command=lambda: self.on_check_in(game))
        elif game["own"] == 1:
            menu.add_command(label="Check Out", command=lambda: self.on_check_out(game))
        menu.add_command(label="Log Play…",     command=lambda: self.on_log_play(game))
        menu.add_separator()
        menu.add_command(label="Details…",      command=lambda: self.show_details(game))
        menu.add_command(label="Edit Game…",    command=lambda: self.on_edit_game(game))
        menu.add_command(label="Set Image…",    command=lambda: self.on_set_image(game))
        self._add_unplayed_item(menu, game)
        fav_lbl = "Remove from Favorites" if game["is_favorite"] else "Add to Favorites"
        menu.add_command(label=fav_lbl,         command=lambda: self.on_toggle_favorite(game))
        self._add_collection_remove_item(menu, game)
        menu.add_separator()
        menu.add_command(label="Delete Game…",  command=lambda: self.on_delete_game(game))
        menu.tk_popup(event.x_root, event.y_root)

    def _set_card_image(self, canvas: tk.Canvas, img_id: int, game) -> None:
        path = game["image_path"]
        img = None
        if path and Path(path).exists():
            img = self._load_thumb(path)
        if img is None:
            img = self._get_placeholder()
        canvas.itemconfigure(img_id, image=img)
        canvas._card_img_ref = img  # keep reference so Tkinter doesn't GC it

    def _load_thumb(self, path: str) -> Optional[ImageTk.PhotoImage]:
        if path in self._image_cache:
            return self._image_cache[path]
        try:
            img = Image.open(path)
            img.thumbnail(THUMB_SIZE)
            tk_img = ImageTk.PhotoImage(img)
        except (OSError, ValueError):
            return None
        self._image_cache[path] = tk_img
        return tk_img

    def _get_placeholder(self) -> ImageTk.PhotoImage:
        if self._placeholder_img is None:
            img = Image.new("RGB", THUMB_SIZE, PLACEHOLDER_BG)
            self._placeholder_img = ImageTk.PhotoImage(img)
        return self._placeholder_img

    # ---------- members tab ----------

    def _build_members_tab(self) -> None:
        SP = self.SP
        frame = ttk.Frame(self.members_tab, padding=SP["lg"])
        frame.pack(fill="both", expand=True)

        ttk.Label(frame, text="Friends", style="Section.TLabel").pack(anchor="w")
        ttk.Separator(frame, orient="horizontal").pack(fill="x", pady=(SP["xs"], SP["md"]))

        ttk.Label(frame, text="Adding friends lets you track plays and loan out games to them.",
                  foreground=C_INK_500, font=("Segoe UI", 8)).pack(anchor="w", pady=(0, SP["xs"]))

        # Add-member form: labelled inputs, one primary + one ghost action
        form = ttk.Frame(frame)
        form.pack(fill="x")
        ttk.Label(form, text="First name", style="Filter.TLabel").pack(side="left", padx=(0, SP["xs"]))
        self.first_name_var = tk.StringVar()
        first_entry = ttk.Entry(form, textvariable=self.first_name_var, width=18)
        first_entry.pack(side="left", padx=(0, SP["md"]))
        first_entry.bind("<Return>", lambda *_: self.on_add_member())
        ttk.Label(form, text="Last name", style="Filter.TLabel").pack(side="left", padx=(0, SP["xs"]))
        self.last_name_var = tk.StringVar()
        last_entry = ttk.Entry(form, textvariable=self.last_name_var, width=18)
        last_entry.pack(side="left", padx=(0, SP["md"]))
        last_entry.bind("<Return>", lambda *_: self.on_add_member())
        ttk.Label(form, text="BGG username (optional)", style="Filter.TLabel").pack(side="left", padx=(0, SP["xs"]))
        self.bgg_user_var = tk.StringVar()
        bgg_entry = ttk.Entry(form, textvariable=self.bgg_user_var, width=18)
        bgg_entry.pack(side="left", padx=(0, SP["md"]))
        bgg_entry.bind("<Return>", lambda *_: self.on_add_member())
        ttk.Button(form, text="Add friend", command=self.on_add_member).pack(side="left")

        # Actions on the selected row sit on their own line so the add form
        # above never outgrows the window's minimum width.
        row_actions = ttk.Frame(frame)
        row_actions.pack(fill="x", pady=(SP["sm"], 0))
        ttk.Button(row_actions, text="Edit selected", style="Ghost.TButton",
                   command=self.on_edit_member).pack(side="left")
        ttk.Button(row_actions, text="Remove selected", style="Ghost.TButton",
                   command=self.on_delete_member).pack(side="left", padx=(SP["sm"], 0))
        ttk.Button(row_actions, text="★ Favorite / unfavorite", style="Ghost.TButton",
                   command=self.on_toggle_favorite_member).pack(side="left", padx=(SP["sm"], 0))
        ttk.Button(row_actions, text="Groups…", style="Ghost.TButton",
                   command=self.on_manage_groups).pack(side="left", padx=(SP["lg"], 0))

        cols = ("name", "bgg", "plays", "last", "out", "since")
        self._members_headings = {"name": "Name", "bgg": "BGG username", "plays": "Plays",
                                  "last": "Last played", "out": "Currently out", "since": "Friend since"}
        self.members_tree = ttk.Treeview(frame, columns=cols, show="headings")
        self.members_tree.heading("name", text="Name", anchor="center")
        self.members_tree.heading("bgg", text="BGG username", anchor="center")
        self.members_tree.heading("plays", text="Plays", anchor="center")
        self.members_tree.heading("last", text="Last played", anchor="center")
        self.members_tree.heading("out", text="Currently out", anchor="center")
        self.members_tree.heading("since", text="Friend since", anchor="center")
        self._make_sortable(self.members_tree, self._members_headings)
        self.members_tree.column("name", width=240, anchor="center")
        self.members_tree.column("bgg", width=180, anchor="center")
        self.members_tree.column("plays", width=100, anchor="center")
        self.members_tree.column("last", width=140, anchor="center")
        self.members_tree.column("out", width=120, anchor="center")
        self.members_tree.column("since", width=160, anchor="center")
        self.members_tree.pack(fill="both", expand=True, pady=(SP["md"], 0))
        self.members_tree.bind("<Double-1>", self._on_member_double_click)
        self._add_column_chooser(self.members_tree, "friends")
        self._tidy_table(self.members_tree, left=("name", "bgg"), fit={"since": DATE_SAMPLE, "last": DATE_SAMPLE})
        self.members_tree.bind("<Return>",   self._on_member_return)
        # Section headings are labels, not friends: they can't be selected.
        self.members_tree.tag_configure("section", font=self.FONTS["body_strong"],
                                        background=C_LINE_100)
        self.members_tree.bind("<<TreeviewSelect>>", lambda *_: self.members_tree.selection_remove(
            "sec_fav", "sec_other") if set(self.members_tree.selection()) & {"sec_fav", "sec_other"} else None)

        ttk.Label(frame, text="Double-click a friend to see their checkout history, "
                              "or select one and choose Edit selected to change their details.",
                  style="Muted.TLabel").pack(anchor="w", pady=(SP["xs"], 0))

    def refresh_members(self) -> None:
        self.members_tree.delete(*self.members_tree.get_children())
        self._tv_rawdata[id(self.members_tree)] = {}
        with db.connect() as c:
            users = db.list_users(c)
            played = play_stats.friend_play_counts(db.list_plays(c))
            counts = {
                row["user_id"]: row["n"]
                for row in c.execute(
                    "SELECT user_id, COUNT(*) AS n FROM loans WHERE returned_at IS NULL GROUP BY user_id"
                )
            }
        for u in users:
            iid = str(u["id"])
            full = f"{u['first_name']} {u['last_name']}".strip()
            plays, last = played.get(full.lower(), (0, ""))
            self.members_tree.insert(
                "",
                "end",
                iid=iid,
                values=(full, u["bgg_username"] or "", plays, fmt_date(last) or "—",
                        counts.get(u["id"], 0), fmt_date(u["created_at"])),
            )
            # Sort "Name" by last name (then first), and "Member since" by its
            # real ISO timestamp — both differ from what's actually displayed.
            self._tv_rawdata[id(self.members_tree)][iid] = {
                "name": (u["last_name"].lower(), u["first_name"].lower()),
                "bgg": (u["bgg_username"] or "").lower(),
                "since": u["created_at"] or "",
                "last": last,
            }
        self._favorite_friends = {str(u["id"]) for u in users if u["is_favorite"]}
        self._reapply_sort(self.members_tree, self._members_headings)
        self._group_friends()

    def _drop_friend_headings(self) -> None:
        for iid in ("sec_fav", "sec_other"):
            if self.members_tree.exists(iid):
                self.members_tree.delete(iid)

    def _group_friends(self) -> None:
        """Favorites first under their own heading, keeping the current sort order
        inside each group. With no favorites it stays one plain list."""
        tree = self.members_tree
        self._drop_friend_headings()
        rows = list(tree.get_children(""))
        favorites = [i for i in rows if i in getattr(self, "_favorite_friends", set())]
        if favorites:
            others = [i for i in rows if i not in favorites]
            for index, iid in enumerate(favorites + others):
                tree.move(iid, "", index)
            tree.insert("", 0, iid="sec_fav", values=("★ Favorites", "", "", ""), tags=("section",))
            if others:
                tree.insert("", len(favorites) + 1, iid="sec_other",
                            values=("Other friends", "", "", ""), tags=("section",))
        self._stripe_rows(tree)

    def on_toggle_favorite_member(self) -> None:
        sel = [i for i in self.members_tree.selection() if i.isdigit()]
        if not sel:
            messagebox.showinfo("Favorite friends", "Select one or more friends first.")
            return
        make = not all(i in self._favorite_friends for i in sel)
        with db.connect() as c:
            for iid in sel:
                db.set_user_favorite(c, int(iid), make)
        self.refresh_members()
        self.members_tree.selection_set(sel)
        self.members_tree.see(sel[0])
        self.status("Added to favorites." if make else "Removed from favorites.")

    def on_manage_groups(self) -> None:
        """Create, rename, edit and delete groups of friends ("Tuesday crew")."""
        win = tk.Toplevel(self)
        win.title("Friend groups")
        win.transient(self)
        win.resizable(False, False)
        win.configure(bg=C_BG)
        frame = ttk.Frame(win, padding=16)
        frame.pack(fill="both", expand=True)
        ttk.Label(frame, text='Make a group like "Tuesday crew", then add everyone in it to a play with one click.',
                  foreground=C_INK_500, font=("Segoe UI", 8)).pack(anchor="w", pady=(0, 8))
        listbox = tk.Listbox(frame, height=9, width=48, exportselection=False, activestyle="none",
                             font=("Segoe UI", 10), relief="solid", borderwidth=1)
        listbox.pack(fill="both", expand=True)
        shown: list[dict] = []

        def refresh() -> None:
            shown.clear()
            listbox.delete(0, "end")
            with db.connect() as c:
                shown.extend(db.list_friend_groups(c))
                names = {u["id"]: f"{u['first_name']} {u['last_name']}".strip() for u in db.list_users(c)}
            for g in shown:
                n = len([i for i in g["user_ids"] if i in names])
                listbox.insert("end", f"{g['name']}   ({n} friend{'s' if n != 1 else ''})")
            if not shown:
                listbox.insert("end", "No groups yet.")

        def selected_group():
            sel = listbox.curselection()
            return shown[sel[0]] if sel and shown else None

        def on_edit() -> None:
            g = selected_group()
            if g is None:
                messagebox.showinfo("Friend groups", "Select a group first.", parent=win)
                return
            self._edit_group_dialog(win, g, refresh)

        def on_delete() -> None:
            g = selected_group()
            if g is None:
                messagebox.showinfo("Friend groups", "Select a group first.", parent=win)
                return
            if not messagebox.askyesno(
                    "Delete group?",
                    f'Delete "{g["name"]}"? The friends in it stay on your friends list.', parent=win):
                return
            with db.connect() as c:
                db.delete_friend_group(c, g["id"])
            refresh()

        buttons = ttk.Frame(frame)
        buttons.pack(fill="x", pady=(10, 0))
        ttk.Button(buttons, text="New group…", command=lambda: self._edit_group_dialog(win, None, refresh)
                   ).pack(side="left")
        ttk.Button(buttons, text="Edit…", style="Ghost.TButton", command=on_edit).pack(side="left", padx=(8, 0))
        ttk.Button(buttons, text="Delete", style="Ghost.TButton", command=on_delete).pack(side="left", padx=(8, 0))
        ttk.Button(buttons, text="Close", style="Quiet.TButton", command=win.destroy).pack(side="right")
        listbox.bind("<Double-1>", lambda *_: on_edit())
        win.bind("<Escape>", lambda *_: win.destroy())
        refresh()

    def _edit_group_dialog(self, parent, group, on_done) -> None:
        """Name a group and tick its friends. *group* is None for a new one."""
        with db.connect() as c:
            users = db.list_users(c)
        win = tk.Toplevel(parent)
        win.title("New group" if group is None else "Edit group")
        win.transient(parent)
        win.resizable(False, False)
        win.configure(bg=C_BG)
        frame = ttk.Frame(win, padding=16)
        frame.pack(fill="both", expand=True)

        ttk.Label(frame, text="Group name", font=("Segoe UI", 9, "bold")).pack(anchor="w")
        name_var = tk.StringVar(value=group["name"] if group else "")
        entry = ttk.Entry(frame, textvariable=name_var, width=36)
        entry.pack(anchor="w", pady=(2, 10))
        ttk.Label(frame, text="Friends in this group (click to tick or untick)",
                  font=("Segoe UI", 9, "bold")).pack(anchor="w")
        friends = tk.Listbox(frame, selectmode="multiple", height=10, width=40, exportselection=False,
                             activestyle="none", font=("Segoe UI", 10), relief="solid", borderwidth=1)
        friends.pack(anchor="w", pady=(2, 0))
        members = set(group["user_ids"]) if group else set()
        for i, u in enumerate(users):
            star = "★ " if u["is_favorite"] else ""
            friends.insert("end", f"{star}{u['first_name']} {u['last_name']}".strip())
            if u["id"] in members:
                friends.selection_set(i)

        def save() -> None:
            ids = [users[i]["id"] for i in friends.curselection()]
            try:
                with db.connect() as c:
                    if group is None:
                        db.add_friend_group(c, name_var.get(), ids)
                    else:
                        db.update_friend_group(c, group["id"], name_var.get(), ids)
            except ValueError as exc:
                messagebox.showerror("Can't save group", str(exc), parent=win)
                return
            win.destroy()
            on_done()

        buttons = ttk.Frame(frame)
        buttons.pack(fill="x", pady=(12, 0))
        ttk.Button(buttons, text="Save group", command=save).pack(side="left")
        ttk.Button(buttons, text="Cancel", style="Quiet.TButton", command=win.destroy).pack(side="left", padx=(8, 0))
        entry.bind("<Return>", lambda *_: save())
        win.bind("<Escape>", lambda *_: win.destroy())
        entry.focus_set()
        win.grab_set()

    def on_add_member(self) -> None:
        first = self.first_name_var.get().strip()
        last = self.last_name_var.get().strip()
        bgg = self.bgg_user_var.get().strip()
        with db.connect() as c:
            error = db.validate_friend(c, first, last)
            if not error:
                db.add_user(c, first, last, bgg)
        if error:
            messagebox.showerror("Can't add friend", error)
            return
        self.first_name_var.set("")
        self.last_name_var.set("")
        self.bgg_user_var.set("")
        self.refresh_members()
        self.status(f"Added {first} {last}." if last else f"Added {first}.")

    def on_edit_member(self) -> None:
        """Edit the selected friend's first name, last name and BGG username."""
        sel = self.members_tree.selection()
        if not sel:
            messagebox.showinfo("Edit friend", "Select a friend to edit first.")
            return
        with db.connect() as c:
            user = c.execute("SELECT * FROM users WHERE id = ?", (int(sel[0]),)).fetchone()
        if not user:
            return

        win = tk.Toplevel(self)
        win.title("Edit Friend")
        win.transient(self)
        win.resizable(False, False)
        win.configure(bg=C_BG)

        frame = ttk.Frame(win, padding=16)
        frame.pack(fill="both", expand=True)
        ttk.Label(frame, text="Update this friend's details.",
                  foreground=C_INK_500, font=("Segoe UI", 8)).grid(
                      row=0, column=0, columnspan=2, sticky="w", pady=(0, 8))
        first_var = tk.StringVar(value=user["first_name"])
        last_var = tk.StringVar(value=user["last_name"])
        bgg_var = tk.StringVar(value=user["bgg_username"] or "")
        first_entry = None
        for row, (label, var) in enumerate([("First name", first_var),
                                            ("Last name", last_var),
                                            ("BGG username (optional)", bgg_var)], start=1):
            ttk.Label(frame, text=label).grid(row=row, column=0, sticky="w", pady=4, padx=(0, 10))
            entry = ttk.Entry(frame, textvariable=var, width=28)
            entry.grid(row=row, column=1, sticky="we", pady=4)
            entry.bind("<Return>", lambda *_: save())
            if first_entry is None:
                first_entry = entry

        def save() -> None:
            first, last, bgg = first_var.get().strip(), last_var.get().strip(), bgg_var.get().strip()
            with db.connect() as c:
                error = db.validate_friend(c, first, last, exclude_id=user["id"])
                if not error:
                    db.update_user(c, user["id"], first, last, bgg)
            if error:
                messagebox.showerror("Can't save friend", error, parent=win)
                return
            win.destroy()
            self.refresh_all()
            self.status(f"Updated {first} {last}.")

        btn_row = ttk.Frame(frame)
        btn_row.grid(row=4, column=0, columnspan=2, sticky="e", pady=(12, 0))
        ttk.Button(btn_row, text="Cancel", command=win.destroy).pack(side="left", padx=(0, 6))
        ttk.Button(btn_row, text="Save", command=save).pack(side="left")
        win.bind("<Escape>", lambda *_: win.destroy())
        first_entry.focus_set()
        win.grab_set()

    def on_delete_member(self) -> None:
        sel = self.members_tree.selection()
        if not sel:
            return
        user_id = int(sel[0])
        name = self.members_tree.item(sel[0], "values")[0]
        with db.connect() as c:
            open_count = c.execute(
                "SELECT COUNT(*) FROM loans WHERE user_id = ? AND returned_at IS NULL",
                (user_id,),
            ).fetchone()[0]
        if open_count:
            messagebox.showerror(
                "Has games out",
                f"{name} still has {open_count} game(s) checked out. Check them in first.",
            )
            return
        if not messagebox.askyesno("Remove member", f"Remove {name} and their loan history?"):
            return
        with db.connect() as c:
            db.delete_user(c, user_id)
        self.refresh_members()
        self.refresh_history()
        self.status(f"Removed {name}.")

    def _on_member_double_click(self, event: tk.Event) -> None:
        row = self.members_tree.identify_row(event.y)
        if not row.isdigit():
            return
        self.members_tree.selection_set(row)
        self._show_member_checkouts(int(row))

    def _on_member_return(self, event: tk.Event) -> None:
        """Keyboard equivalent of double-click — opens the focused member's history."""
        row = self.members_tree.focus() or (self.members_tree.selection() or ("",))[0]
        if not row.isdigit():
            return
        self.members_tree.selection_set(row)
        self._show_member_checkouts(int(row))

    def _show_member_checkouts(self, user_id: int) -> None:
        """Open a popup showing all loan history for the given member."""
        with db.connect() as c:
            user = c.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
            loans = db.loan_history(c, user_id=user_id)
        if not user:
            return

        name = f"{user['first_name']} {user['last_name']}".strip()
        win = tk.Toplevel(self)
        win.title(f"Checkout History — {name}")
        win.geometry("760x440")
        win.minsize(680, 320)
        win.transient(self)
        win.configure(bg=C_BG)

        # ── header ────────────────────────────────────────────────────────────
        hdr = tk.Frame(win, bg=C_NAVY, pady=10)
        hdr.pack(fill="x")
        tk.Label(hdr, text=name, bg=C_NAVY, fg=C_WHITE,
                 font=("Segoe UI", 11, "bold")).pack(anchor="w", padx=12)
        tk.Label(hdr, text=f"Friend since {fmt_date(user['created_at'])}",
                 bg=C_NAVY, fg=C_SKY,
                 font=("Segoe UI", 8)).pack(anchor="w", padx=12)

        # ── loan table ────────────────────────────────────────────────────────
        frame = ttk.Frame(win, padding=(8, 8, 8, 4))
        frame.pack(fill="both", expand=True)

        cols = ("game", "out", "returned", "notes")
        tree = ttk.Treeview(frame, columns=cols, show="headings", selectmode="browse")
        tree.heading("game",     text="Game",        anchor="center")
        tree.heading("out",      text="Checked out",  anchor="center")
        tree.heading("returned", text="Returned",     anchor="center")
        tree.heading("notes",    text="Notes",        anchor="center")
        # Game stretches to fill; the rest are fixed-width to fit their content.
        tree.column("game",     width=220, minwidth=140, anchor="center", stretch=True)
        tree.column("out",      width=150, minwidth=150, anchor="center", stretch=False)
        tree.column("returned", width=150, minwidth=150, anchor="center", stretch=False)
        tree.column("notes",    width=170, minwidth=120, anchor="center", stretch=False)

        vsb = ttk.Scrollbar(frame, orient="vertical", command=tree.yview)
        tree.configure(yscrollcommand=vsb.set)
        tree.pack(side="left", fill="both", expand=True)
        vsb.pack(side="right", fill="y")

        # Colour open loans amber
        tree.tag_configure("open", background=C_WN_BG)

        still_out = 0
        loan_games: dict[str, tuple[int, str]] = {}  # iid -> (bgg_id, game_name), open loans only
        for loan in loans:
            is_open = loan["returned_at"] is None
            if is_open:
                still_out += 1
            iid = str(loan["id"])
            if is_open:
                loan_games[iid] = (loan["game_id"], loan["game_name"])
            tree.insert("", "end", iid=iid,
                        tags=("open",) if is_open else (),
                        values=(
                            loan["game_name"],
                            fmt_date(loan["checked_out_at"]),
                            fmt_date(loan["returned_at"]) or "⬤ still out",
                            loan["notes"] or "",
                        ))
        self._tidy_table(tree, left=("game", "notes"),
                         fit={"out": DATE_SAMPLE, "returned": "⬤ still out"})
        self._stripe_rows(tree)

        summary = ttk.Label(
            win,
            text=f"{len(loans)} checkout{'s' if len(loans) != 1 else ''} total"
                 + (f"  •  {still_out} currently out — double-click one to check it in"
                    if still_out else ""),
            foreground=C_INK_600,
            font=("Segoe UI", 8),
        )
        summary.pack(anchor="w", padx=10)

        def _check_in_from_here(event=None) -> None:
            row = tree.identify_row(event.y) if event else None
            if not row or row not in loan_games:
                return
            bgg_id, game_name = loan_games[row]
            win.destroy()
            self.on_check_in({"bgg_id": bgg_id, "name": game_name})
            # Reopen refreshed, if this friend still has other checkouts/history to show.
            self._show_member_checkouts(user_id)
        tree.bind("<Double-1>", _check_in_from_here)

        ttk.Button(win, text="Close", command=win.destroy).pack(pady=(4, 10))
        win.bind("<Escape>", lambda *_: win.destroy())
        win.grab_set()

    # ---------- history tab ----------

    def _build_history_tab(self) -> None:
        SP = self.SP
        frame = ttk.Frame(self.history_tab, padding=SP["lg"])
        frame.pack(fill="both", expand=True)

        ttk.Label(frame, text="Lending", style="Section.TLabel").pack(anchor="w")
        ttk.Separator(frame, orient="horizontal").pack(fill="x", pady=(SP["xs"], SP["md"]))

        # Plays used to have a second, read-only view here; the Plays tab now does it all.
        # ── Checkouts pane ───────────────────────────────────────────────────
        self._hist_checkouts_pane = ttk.Frame(frame)

        controls = ttk.Frame(self._hist_checkouts_pane)
        controls.pack(fill="x")
        ttk.Label(controls, text="Filter", style="Filter.TLabel").pack(side="left", padx=(0, SP["sm"]))
        self.history_filter = tk.StringVar(value="all")
        ttk.Radiobutton(controls, text="All", variable=self.history_filter, value="all",
                        command=self.refresh_history).pack(side="left", padx=SP["xs"])
        ttk.Radiobutton(controls, text="Currently out", variable=self.history_filter, value="open",
                        command=self.refresh_history).pack(side="left", padx=SP["xs"])
        ttk.Radiobutton(controls, text="Returned", variable=self.history_filter, value="closed",
                        command=self.refresh_history).pack(side="left", padx=SP["xs"])

        cols = ("game", "member", "out", "due", "returned", "days", "notes")
        self._history_headings = {
            "game": "Game", "member": "Friend", "out": "Checked Out",
            "due": "Due", "returned": "Returned", "days": "Days out", "notes": "Notes",
        }
        h_row = ttk.Frame(self._hist_checkouts_pane)
        self.history_tree = ttk.Treeview(h_row, columns=cols, show="headings")
        self.history_tree.heading("game",     text="Game",        anchor="center")
        self.history_tree.heading("member",   text="Friend",      anchor="center")
        self.history_tree.heading("out",      text="Checked Out", anchor="center")
        self.history_tree.heading("due",      text="Due",         anchor="center")
        self.history_tree.heading("returned", text="Returned",    anchor="center")
        self.history_tree.heading("days",     text="Days out",    anchor="center")
        self.history_tree.heading("notes",    text="Notes",       anchor="center")
        self._make_sortable(self.history_tree, self._history_headings)
        self.history_tree.column("game",     width=220, anchor="center")
        self.history_tree.column("member",   width=150, anchor="center")
        self.history_tree.column("out",      width=110, anchor="center")
        self.history_tree.column("due",      width=90,  anchor="center")
        self.history_tree.column("returned", width=110, anchor="center")
        self.history_tree.column("days",     width=90,  anchor="center")
        self.history_tree.column("notes",    width=180, anchor="center")
        self.history_tree.tag_configure("overdue", foreground=C_DR_TEXT,
                                        font=self.FONTS["body_strong"])
        h_row.pack(fill="both", expand=True, pady=(SP["md"], 0))
        self.history_tree.pack(side="left", fill="both", expand=True)
        h_vsb = ttk.Scrollbar(h_row, orient="vertical", command=self.history_tree.yview)
        self.history_tree.configure(yscrollcommand=h_vsb.set)
        h_vsb.pack(side="right", fill="y")
        self.history_tree.bind("<Double-1>", self._on_history_double_click)
        self.history_tree.bind("<Button-3>", self._on_history_right_click)
        self._add_column_chooser(self.history_tree, "history_checkouts")
        self._tidy_table(self.history_tree, left=("game", "member", "notes"),
                         fit={"out": DATE_SAMPLE, "due": "⚠ " + DATE_SAMPLE, "returned": "⬤ still out",
                              "days": "9999"})
        self.history_tree.bind("<Return>",   self._on_history_return)
        # Keyboard equivalent of right-click, for users who can't/don't use a mouse.
        self.history_tree.bind("<App>",       self._on_history_menu_key)
        self.history_tree.bind("<Shift-F10>", self._on_history_menu_key)
        ttk.Label(self._hist_checkouts_pane,
                  text="Double-click or right-click a row to edit check-out / check-in details.",
                  style="Muted.TLabel").pack(anchor="w", pady=(SP["xs"], 0))

        self._hist_checkouts_pane.pack(fill="both", expand=True)

    def refresh_history(self) -> None:
        self.history_tree.delete(*self.history_tree.get_children())
        self._tv_rawdata[id(self.history_tree)] = {}
        with db.connect() as c:
            rows = db.loan_history(c, exclude_expansions=True)
        today = datetime.now().date()
        f = self.history_filter.get()
        for r in rows:
            if f == "open" and r["returned_at"] is not None:
                continue
            if f == "closed" and r["returned_at"] is None:
                continue
            due_str = fmt_date(r["due_date"]) or "—"
            overdue = (
                r["returned_at"] is None
                and r["due_date"]
                and r["due_date"] < str(today)
            )
            if overdue:
                due_str = f"⚠ {fmt_date(r['due_date'])}"
            iid = str(r["id"])
            self.history_tree.insert(
                "",
                "end",
                iid=iid,
                values=(
                    r["game_name"],
                    f"{r['first_name']} {r['last_name']}".strip(),
                    fmt_date(r["checked_out_at"]),
                    due_str,
                    fmt_date(r["returned_at"]) or "⬤ still out",
                    days_between(r["checked_out_at"], r["returned_at"] or str(today)),
                    r["notes"] or "",
                ),
                tags=("overdue",) if overdue else (),
            )
            # Sort "Member" by last name, and the three date columns by their
            # real ISO values (the displayed text is US-format and/or decorated).
            self._tv_rawdata[id(self.history_tree)][iid] = {
                "member": (r["last_name"].lower(), r["first_name"].lower()),
                "out": r["checked_out_at"] or "",
                "due": r["due_date"] or "",
                "returned": r["returned_at"] or "",
            }
        self._reapply_sort(self.history_tree, self._history_headings)

    def _on_history_double_click(self, event: tk.Event) -> None:
        row = self.history_tree.identify_row(event.y)
        if not row:
            return
        self.history_tree.selection_set(row)
        self._edit_loan(int(row))

    def _on_history_return(self, event: tk.Event) -> None:
        """Keyboard equivalent of double-click — edits the focused row."""
        row = self.history_tree.focus() or (self.history_tree.selection() or (None,))[0]
        if not row:
            return
        self.history_tree.selection_set(row)
        self._edit_loan(int(row))

    def _on_history_right_click(self, event: tk.Event) -> None:
        row = self.history_tree.identify_row(event.y)
        if not row:
            return
        self._show_history_context_menu(row, event.x_root, event.y_root)

    def _on_history_menu_key(self, event: tk.Event) -> None:
        """Keyboard equivalent of right-click (Menu key / Shift+F10)."""
        row = self.history_tree.focus() or (self.history_tree.selection() or (None,))[0]
        if not row:
            return
        bbox = self.history_tree.bbox(row)
        if not bbox:
            return
        x_root = self.history_tree.winfo_rootx() + bbox[0] + 20
        y_root = self.history_tree.winfo_rooty() + bbox[1] + bbox[3]
        self._show_history_context_menu(row, x_root, y_root)

    def _show_history_context_menu(self, row: str, x_root: int, y_root: int) -> None:
        self.history_tree.selection_set(row)
        loan_id = int(row)
        with db.connect() as c:
            loan = c.execute("SELECT * FROM loans WHERE id = ?", (loan_id,)).fetchone()
        if not loan:
            return
        menu = tk.Menu(self, tearoff=0)
        if loan["returned_at"] is None:
            menu.add_command(
                label="Mark as Returned (now)",
                command=lambda lid=loan_id: self._loan_mark_returned(lid),
            )
        else:
            menu.add_command(
                label="Mark as Still Out",
                command=lambda lid=loan_id: self._loan_mark_out(lid),
            )
        menu.add_command(label="Edit details…", command=lambda lid=loan_id: self._edit_loan(lid))
        menu.tk_popup(x_root, y_root)

    def _loan_mark_returned(self, loan_id: int) -> None:
        with db.connect() as c:
            c.execute("UPDATE loans SET returned_at = ? WHERE id = ?",
                      (db.now_iso(), loan_id))
        self.refresh_history()
        self.refresh_members()
        self.refresh_games()
        self.status("Loan marked as returned.")

    def _loan_mark_out(self, loan_id: int) -> None:
        with db.connect() as c:
            c.execute("UPDATE loans SET returned_at = NULL WHERE id = ?", (loan_id,))
        self.refresh_history()
        self.refresh_members()
        self.refresh_games()
        self.status("Loan marked as still out.")

    def _edit_loan(self, loan_id: int) -> None:
        """Open a dialog to edit check-out date, return date, and notes for a loan."""
        with db.connect() as c:
            loan = c.execute(
                """SELECT loans.*, games.name AS game_name,
                          users.first_name, users.last_name
                   FROM loans
                   JOIN games ON games.bgg_id = loans.game_id
                   JOIN users ON users.id     = loans.user_id
                   WHERE loans.id = ?""",
                (loan_id,),
            ).fetchone()
        if not loan:
            return

        win = tk.Toplevel(self)
        win.title("Edit Checkout")
        win.transient(self)
        win.resizable(False, False)
        win.configure(bg=C_BG)

        frame = ttk.Frame(win, padding=16)
        frame.pack(fill="both")

        ttk.Label(frame,
                  text=f"Game:    {loan['game_name']}",
                  font=("Segoe UI", 9, "bold")).grid(row=0, column=0, columnspan=2,
                                                      sticky="w", pady=(0, 2))
        ttk.Label(frame,
                  text=f"Friend: {loan['first_name']} {loan['last_name']}".strip(),
                  font=("Segoe UI", 9, "bold")).grid(row=1, column=0, columnspan=2,
                                                      sticky="w", pady=(0, 10))

        lpad = {"sticky": "w", "padx": (0, 10), "pady": 4}

        ttk.Label(frame, text="Checked out:").grid(row=2, column=0, **lpad)
        _out_date_str = (loan["checked_out_at"] or "")[:10]
        _out_time_str = (loan["checked_out_at"] or "")[:19][11:] or "00:00:00"
        out_date_var  = tk.StringVar(value=_out_date_str)
        out_time_var  = tk.StringVar(value=_out_time_str)
        _out_f = ttk.Frame(frame)
        _out_f.grid(row=2, column=1, sticky="w")
        _date_entry(_out_f, out_date_var, width=12).pack(side="left")
        ttk.Entry(_out_f, textvariable=out_time_var, width=9).pack(side="left", padx=(4, 0))
        ttk.Button(_out_f, text="Now", style="Quiet.TButton",
                   command=lambda: [out_date_var.set(db.now_iso()[:10]),
                                    out_time_var.set(db.now_iso()[11:19])]
                   ).pack(side="left", padx=(6, 0))

        ttk.Label(frame, text="Returned (blank = still out):").grid(row=3, column=0, **lpad)
        _ret_date_str = (loan["returned_at"] or "")[:10]
        _ret_time_str = (loan["returned_at"] or "")[:19][11:] or "00:00:00"
        ret_date_var  = tk.StringVar(value=_ret_date_str)
        ret_time_var  = tk.StringVar(value=_ret_time_str)
        _ret_f = ttk.Frame(frame)
        _ret_f.grid(row=3, column=1, sticky="w")
        _date_entry(_ret_f, ret_date_var, width=12).pack(side="left")
        ttk.Entry(_ret_f, textvariable=ret_time_var, width=9).pack(side="left", padx=(4, 0))
        ttk.Button(_ret_f, text="Now", style="Quiet.TButton",
                   command=lambda: [ret_date_var.set(db.now_iso()[:10]),
                                    ret_time_var.set(db.now_iso()[11:19])]).pack(side="left", padx=(6, 0))
        ttk.Button(_ret_f, text="Clear", style="Quiet.TButton",
                   command=lambda: [ret_date_var.set(""), ret_time_var.set("")]).pack(side="left")

        ttk.Label(frame, text="Due date:").grid(row=4, column=0, **lpad)
        due_var = tk.StringVar(value=loan["due_date"] or "")
        _date_entry(frame, due_var, width=14).grid(row=4, column=1, sticky="w")

        ttk.Label(frame, text="Notes:").grid(row=5, column=0, **lpad)
        notes_var = tk.StringVar(value=loan["notes"] or "")
        ttk.Entry(frame, textvariable=notes_var, width=32).grid(row=5, column=1, sticky="ew")

        err_var = tk.StringVar()
        ttk.Label(frame, textvariable=err_var, foreground=C_DR_TEXT,
                  font=("Segoe UI", 8)).grid(row=6, column=0, columnspan=2, sticky="w")

        def save() -> None:
            _od = out_date_var.get().strip()
            _ot = out_time_var.get().strip() or "00:00:00"
            out_val = f"{_od}T{_ot}" if _od else None
            _rd = ret_date_var.get().strip()
            _rt = ret_time_var.get().strip() or "00:00:00"
            ret_val   = f"{_rd}T{_rt}" if _rd else None
            due_val   = due_var.get().strip()   or None
            notes_val = notes_var.get().strip() or None
            if not out_val:
                err_var.set("Checked-out date is required.")
                return
            with db.connect() as c:
                c.execute(
                    "UPDATE loans SET checked_out_at=?, returned_at=?, due_date=?, notes=? WHERE id=?",
                    (out_val, ret_val, due_val, notes_val, loan_id),
                )
            win.destroy()
            self.refresh_history()
            self.refresh_members()
            self.refresh_games()
            self.refresh_dashboard()
            self.status("Loan record updated.")

        btn_row = ttk.Frame(frame)
        btn_row.grid(row=7, column=0, columnspan=2, sticky="e", pady=(14, 0))
        ttk.Button(btn_row, text="Cancel", style="Ghost.TButton",
                   command=win.destroy).pack(side="left", padx=(0, 6))
        ttk.Button(btn_row, text="Save",   command=save).pack(side="left")

        win.bind("<Escape>", lambda *_: win.destroy())
        win.grab_set()

    # ---------- settings dialog ----------

    def on_open_settings(self) -> None:
        """Open the Settings dialog from File → Settings…"""
        win = tk.Toplevel(self)
        win.title("Settings")
        win.transient(self)
        win.resizable(False, False)
        win.configure(bg=C_BG)
        win.lift()
        win.focus_force()

        frame = ttk.Frame(win, padding=20)
        frame.pack(fill="both", expand=True)

        # ── BGG username ──────────────────────────────────────────────────────
        ttk.Label(frame, text="BGG username:").grid(row=0, column=0, sticky="w", pady=4)
        username_var = tk.StringVar(value=self.settings.get("bgg_username", ""))
        self.username_var = username_var          # keep ref for import dialog
        ttk.Entry(frame, textvariable=username_var, width=32).grid(row=0, column=1, sticky="w", padx=(8, 0))
        ttk.Label(
            frame, text="Used by Library → Sync from BGG… and play sync",
            foreground=C_INK_500,
        ).grid(row=1, column=1, sticky="w", padx=(8, 0), pady=(0, 8))

        # ── BGG password (keychain) ───────────────────────────────────────────
        ttk.Label(frame, text="BGG password:").grid(row=2, column=0, sticky="w", pady=4)
        pwd_var = tk.StringVar(value=_kr_get_password())
        pwd_entry = ttk.Entry(frame, textvariable=pwd_var, width=32, show="●")
        pwd_entry.grid(row=2, column=1, sticky="w", padx=(8, 0))
        _stored = bool(_kr_get_password())
        _pwd_hint = "✓ Saved securely (DPAPI)" if _stored else "Optional — needed for private collections"
        pwd_hint_var = tk.StringVar(value=_pwd_hint)
        ttk.Label(frame, textvariable=pwd_hint_var, foreground=C_INK_500 if not _stored else C_OK_SOLID,
                  ).grid(row=3, column=1, sticky="w", padx=(8, 0), pady=(0, 4))
        ttk.Button(
            frame, text="Clear saved password", style="Ghost.TButton",
            command=lambda: [_kr_set_password(""), pwd_var.set(""),
                             pwd_hint_var.set("Cleared — enter a new password to save")]
        ).grid(row=4, column=1, sticky="w", padx=(8, 0), pady=(0, 12))

        # ── sync plays toggle ─────────────────────────────────────────────────
        sync_var = tk.BooleanVar(value=bool(self.settings.get("bgg_sync_plays", False)))
        ttk.Checkbutton(
            frame,
            text="Offer to post plays to BGG when logging a play",
            variable=sync_var,
        ).grid(row=5, column=0, columnspan=2, sticky="w", pady=(0, 4))

        def save() -> None:
            self.settings["bgg_username"] = username_var.get().strip()
            # Preserve the existing token — managed via build secrets, not user-entered
            self.settings.pop("bgg_password", None)   # never in JSON
            self.settings["bgg_sync_plays"] = sync_var.get()
            config.save(self.settings)
            # Save password to DPAPI-encrypted file
            _kr_set_password(pwd_var.get())
            self.status("Settings saved.")
            win.destroy()

        # ── danger zone ───────────────────────────────────────────────────────
        tk.Frame(frame, bg=C_PALE, height=1).grid(
            row=7, column=0, columnspan=2, sticky="ew", pady=(8, 0))
        tk.Label(
            frame, text="Danger zone",
            bg=C_BG, fg=C_DR_TEXT,
            font=("Segoe UI", 9, "bold"),
        ).grid(row=8, column=0, sticky="w", pady=(8, 4))

        tk.Button(
            frame, text="Clear collection…",
            bg=C_DR_SOLID, fg=C_WHITE,
            activebackground="#7f0000", activeforeground=C_WHITE,
            relief="flat", font=("Segoe UI", 9, "bold"),
            padx=12, pady=4, cursor="hand2",
            command=self.on_clear_collection,
        ).grid(row=9, column=0, sticky="w")
        tk.Label(
            frame,
            text="Removes games and loan history. Play history is kept\n(games with logged plays stay). Friends are kept.",
            bg=C_BG, fg=C_INK_500,
            font=("Segoe UI", 8), justify="left",
        ).grid(row=9, column=1, sticky="w", padx=(12, 0))

        # ── buttons ───────────────────────────────────────────────────────────
        btn_row = ttk.Frame(frame)
        btn_row.grid(row=10, column=0, columnspan=2, sticky="e", pady=(20, 0))
        ttk.Button(btn_row, text="Cancel", command=win.destroy).pack(side="left", padx=(0, 6))
        ttk.Button(btn_row, text="Save", command=save).pack(side="left")

        frame.columnconfigure(1, weight=1)
        win.bind("<Escape>", lambda *_: win.destroy())
        win.grab_set()

    def on_clear_collection(self) -> None:
        with db.connect() as c:
            collections = db.list_collections(c)
        if len(collections) >= 2:
            self._clear_collection_picker(collections)
        elif len(collections) == 1:
            self._clear_one_collection(collections[0])
        else:
            self._clear_entire_library()

    def _drop_images(self, bgg_ids) -> None:
        """Delete cached cover files for the given game ids."""
        for gid in bgg_ids:
            for p in IMAGES_DIR.glob(f"{gid}.*"):
                try:
                    p.unlink()
                except OSError:
                    pass

    def _reset_claim_if_cleared(self, cleared_usernames: list) -> None:
        """Drop the claimed-collection setting if that collection was just
        cleared, so a new collection can be claimed."""
        if db.reset_claim_if_cleared(self.settings, cleared_usernames):
            config.save(self.settings)

    def _forget_bgg_username_if_cleared(self, cleared_usernames: list) -> None:
        """Collections synced from BGG are looked up (and recreated if
        missing) by username -- clearing one without also forgetting its
        username would have the next sync silently bring it right back."""
        username = self.settings.get("bgg_username")
        if username and username.lower() in {u.lower() for u in cleared_usernames if u}:
            self.settings["bgg_username"] = ""
            config.save(self.settings)

    def _clear_one_collection(self, col) -> None:
        name = col["name"]
        if not messagebox.askyesno(
            "Clear collection",
            f"Remove the collection “{name}” and its games?\n\n"
            "Play history is kept — any game with logged plays stays in your "
            "library. Members and settings are kept.\n\nThis cannot be undone.",
            icon="warning",
        ):
            return
        with db.connect() as c:
            deleted = db.clear_collections(c, [col["id"]])
        self._drop_images(deleted)
        self._reset_claim_if_cleared([col["bgg_username"]])
        self._forget_bgg_username_if_cleared([col["bgg_username"]])
        self._image_cache.clear()
        self._gradient_cache.clear()
        self._placeholder_img = None
        self._active_collection = None
        self._collection_sig = None
        self.refresh_all()
        self.status(
            f"Cleared “{name}”; deleted {len(deleted)} game"
            f"{'s' if len(deleted) != 1 else ''} (games with plays kept).")

    def _clear_entire_library(self) -> None:
        if not messagebox.askyesno(
            "Clear library",
            "This will remove all games and loan history. Play history is kept "
            "(games with logged plays stay).\n\nMembers and settings are kept.\n\n"
            "Are you sure?",
            icon="warning",
        ):
            return
        with db.connect() as c:
            # Keep games that have plays so their play history survives.
            deleted = [r["bgg_id"] for r in c.execute(
                "SELECT bgg_id FROM games "
                "WHERE bgg_id NOT IN (SELECT DISTINCT game_id FROM plays)")]
            c.execute("DELETE FROM games "
                      "WHERE bgg_id NOT IN (SELECT DISTINCT game_id FROM plays)")
            cleared_usernames = [r["bgg_username"] for r in c.execute(
                "SELECT bgg_username FROM collections WHERE bgg_username IS NOT NULL")]
            c.execute("DELETE FROM collections")
        self._drop_images(deleted)
        self._reset_claim_if_cleared(cleared_usernames)
        self._forget_bgg_username_if_cleared(cleared_usernames)
        self._image_cache.clear()
        self._gradient_cache.clear()
        self._placeholder_img = None
        self._active_collection = None
        self._collection_sig = None
        self.refresh_all()
        self.status(f"Library cleared; {len(deleted)} game"
                    f"{'s' if len(deleted) != 1 else ''} removed (games with plays kept).")

    def _clear_collection_picker(self, collections: list) -> None:
        """Dialog to choose which collection(s) to clear (2+ collections)."""
        win = tk.Toplevel(self)
        win.title("Clear Collections")
        win.transient(self)
        win.resizable(False, False)
        win.configure(bg=C_BG)

        frame = ttk.Frame(win, padding=16)
        frame.pack(fill="both", expand=True)

        ttk.Label(frame, text="Clear collections",
                  font=("Segoe UI", 12, "bold")).pack(anchor="w")
        ttk.Label(
            frame,
            text=("Pick the collections to clear. A game is deleted only if it is\n"
                  "not kept by another collection. Play and loan history for\n"
                  "deleted games is removed too. Members are kept."),
            foreground=C_INK_600, font=("Segoe UI", 8), justify="left",
        ).pack(anchor="w", pady=(2, 10))

        vars_by_id: dict[int, tk.BooleanVar] = {}
        for col in collections:
            v = tk.BooleanVar(value=False)
            vars_by_id[col["id"]] = v
            ttk.Checkbutton(
                frame,
                text=f'{col["name"]}  ·  {col["game_count"]} game'
                     f'{"s" if col["game_count"] != 1 else ""}',
                variable=v, style="Filter.TCheckbutton",
            ).pack(anchor="w", pady=1)

        def do_clear() -> None:
            sel = [cid for cid, v in vars_by_id.items() if v.get()]
            if not sel:
                messagebox.showinfo("Clear Collections",
                                    "Select at least one collection to clear.",
                                    parent=win)
                return
            names = [c["name"] for c in collections if c["id"] in sel]
            if not messagebox.askyesno(
                "Clear collections",
                f"Permanently clear {len(sel)} collection"
                f"{'s' if len(sel) != 1 else ''}?\n\n• " + "\n• ".join(names)
                + "\n\nGames kept only by these collections will be deleted. "
                  "Play history is kept — any game with logged plays stays.\n"
                  "This cannot be undone.",
                icon="warning", parent=win,
            ):
                return
            cleared_usernames = [c["bgg_username"] for c in collections if c["id"] in sel]
            with db.connect() as c:
                deleted = db.clear_collections(c, sel)
            # Drop cached image files for deleted games
            for gid in deleted:
                for p in IMAGES_DIR.glob(f"{gid}.*"):
                    try:
                        p.unlink()
                    except OSError:
                        pass
            self._reset_claim_if_cleared(cleared_usernames)
            self._forget_bgg_username_if_cleared(cleared_usernames)
            self._image_cache.clear()
            self._gradient_cache.clear()
            self._placeholder_img = None
            self._active_collection = None
            self._collection_sig = None
            win.destroy()
            self.refresh_all()
            self.status(
                f"Cleared {len(sel)} collection{'s' if len(sel) != 1 else ''}; "
                f"deleted {len(deleted)} game{'s' if len(deleted) != 1 else ''}."
            )

        btn_row = ttk.Frame(frame)
        btn_row.pack(anchor="e", pady=(16, 0))
        ttk.Button(btn_row, text="Cancel", style="Ghost.TButton",
                   command=win.destroy).pack(side="left", padx=(0, 6))
        ttk.Button(btn_row, text="Clear Selected", style="Danger.TButton",
                   command=do_clear).pack(side="left")
        win.bind("<Escape>", lambda *_: win.destroy())
        win.grab_set()

    # ---------- about ----------

    def on_about(self) -> None:
        win = tk.Toplevel(self)
        win.title("About Board Game Library")
        win.resizable(False, False)
        win.transient(self)
        win.configure(bg=C_BG)

        # Navy header banner
        hdr = tk.Frame(win, bg=C_NAVY, pady=18)
        hdr.pack(fill="x")
        tk.Label(hdr, text="\U0001f3b2", bg=C_NAVY, fg=C_WHITE,
                 font=("Segoe UI", 32)).pack()
        tk.Label(hdr, text="Board Game Library", bg=C_NAVY, fg=C_WHITE,
                 font=("Segoe UI", 16, "bold")).pack()
        tk.Label(hdr, text=f"Version {APP_VERSION}", bg=C_NAVY, fg=C_SKY,
                 font=("Segoe UI", 10)).pack(pady=(2, 0))

        # Info body
        body = tk.Frame(win, bg=C_BG, padx=30, pady=20)
        body.pack()

        rows = [
            ("Version",    APP_VERSION),
            ("Created",    APP_CREATED),
            ("Created by", APP_AUTHOR),
            ("Built with", "Claude Code  •  Python  •  Tkinter  •  SQLite"),
            ("Data source", "BoardGameGeek (boardgamegeek.com)"),
        ]
        for label, value in rows:
            row = tk.Frame(body, bg=C_BG)
            row.pack(anchor="w", pady=3)
            tk.Label(row, text=f"{label}:", bg=C_BG, fg=C_NAVY,
                     font=("Segoe UI", 9, "bold"), width=12, anchor="e").pack(side="left")
            tk.Label(row, text=value, bg=C_BG, fg=C_TEXT,
                     font=("Segoe UI", 9)).pack(side="left", padx=(8, 0))

        # Contact row — clickable mailto link
        contact_row = tk.Frame(body, bg=C_BG)
        contact_row.pack(anchor="w", pady=3)
        tk.Label(contact_row, text="Contact:", bg=C_BG, fg=C_NAVY,
                 font=("Segoe UI", 9, "bold"), width=12, anchor="e").pack(side="left")
        tk.Button(
            contact_row, text=APP_CONTACT,
            bg=C_BG, fg=C_BLUE, relief="flat", cursor="hand2",
            font=("Segoe UI", 9, "underline"),
            command=lambda: _open_url(f"mailto:{APP_CONTACT}"),
        ).pack(side="left", padx=(8, 0))

        # Divider
        tk.Frame(win, bg=C_BLUE, height=1).pack(fill="x", padx=20)

        # Footer
        footer = tk.Frame(win, bg=C_PALE, pady=12)
        footer.pack(fill="x")
        tk.Label(
            footer,
            text="Created by Ballewcifer using Claude Code",
            bg=C_PALE, fg=C_NAVY,
            font=("Segoe UI", 9, "italic"),
        ).pack()

        tk.Button(
            win, text="Close", command=win.destroy,
            bg=C_BLUE, fg=C_WHITE, activebackground=C_NAVY, activeforeground=C_WHITE,
            relief="flat", font=("Segoe UI", 9, "bold"),
            padx=20, pady=6, cursor="hand2",
        ).pack(pady=(14, 18))

        win.bind("<Escape>", lambda *_: win.destroy())
        win.grab_set()

    # ---------- actions ----------

    def status(self, msg: str) -> None:
        self.status_var.set(msg)
        prog = self._parse_progress(msg)
        if prog:
            self._set_progress(*prog)
        elif getattr(self, "_progress_active", False):
            self._clear_progress()
        self.update_idletasks()

    @staticmethod
    def _parse_progress(msg: str) -> Optional[tuple]:
        """Pull an (current, total) pair out of a status message, if present.
        Handles "21-40 of 269", "34/269", and "34 of 269"."""
        m = re.search(r"(\d+)\s*[-–]\s*(\d+)\s+of\s+(\d+)", msg)
        if m:
            return (int(m.group(2)), int(m.group(3)))
        m = re.search(r"(\d+)\s*/\s*(\d+)", msg)
        if m:
            return (int(m.group(1)), int(m.group(2)))
        m = re.search(r"(\d+)\s+of\s+(\d+)", msg)
        if m:
            return (int(m.group(1)), int(m.group(2)))
        return None

    def _set_progress(self, current: int, total: int) -> None:
        if total <= 0:
            return
        current = max(0, min(current, total))
        if not getattr(self, "_progress_active", False):
            self._progress_count.pack(side="right")
            self._progress_bar.pack(side="right", padx=(0, self.SP["md"]))
            self._progress_active = True
        self._progress_bar.configure(maximum=total, value=current)
        self._progress_var.set(f"{current} of {total}")

    def _clear_progress(self) -> None:
        if getattr(self, "_progress_active", False):
            self._progress_bar.pack_forget()
            self._progress_count.pack_forget()
            self._progress_var.set("")
            self._progress_active = False

    def on_import_csv(self) -> None:
        path = filedialog.askopenfilename(
            title="Select your BGG collection CSV export",
            filetypes=[("CSV files", "*.csv"), ("All files", "*.*")],
        )
        if not path:
            return
        csv_path = Path(path)
        self.status(f"Reading {csv_path.name}…")

        def _bg():
            try:
                games = bgg.import_collection_csv(csv_path)
            except Exception as e:
                self.after(0, lambda: messagebox.showerror("Import failed", f"Could not read CSV:\n{e}"))
                self._post_status("Import failed.")
                return
            if not games:
                self.after(0, lambda: messagebox.showinfo("Nothing imported", "No games were found in that CSV."))
                self._post_status("Nothing to import.")
                return
            self.after(0, lambda g=games: _finish(g))

        def _finish(games):
            self._save_games_to_db(games)
            self.refresh_games()
            self.status(f"Imported {len(games)} games. Downloading thumbnails in the background…")
            threading.Thread(target=self._download_thumbnails_bg, args=(games,), daemon=True).start()

        threading.Thread(target=_bg, daemon=True).start()

    def on_import_from_bgg(self) -> None:
        """Sync collection from BGG.

        If username and password are already saved, syncs immediately without
        a dialog.  If either is missing, shows the credentials dialog first.
        To change saved credentials, use File → Settings.
        """
        username = self.settings.get("bgg_username", "").strip()
        password = _kr_get_password()
        tok      = bgg.BGG_APP_TOKEN.strip()

        # Always show the Sync dialog (pre-filled) so credentials can be entered
        # or updated right in the sync flow — parity with the mobile app.
        dialog = tk.Toplevel(self)
        dialog.title("Sync with BGG")
        dialog.resizable(False, False)
        dialog.transient(self)
        dialog.configure(bg=C_BG)
        dialog.lift()
        dialog.focus_force()

        tk.Label(
            dialog,
            text="Sync your BoardGameGeek collection.\n"
                 "Credentials are saved securely for next time.",
            bg=C_BG, fg=C_INK_900, font=("Segoe UI", 9),
            padx=16, justify="left",
        ).pack(anchor="w", pady=(14, 6))

        ttk.Label(dialog, text="BGG username:", padding=(16, 4, 16, 2)).pack(anchor="w")
        uname_var = tk.StringVar(value=username)
        entry = ttk.Entry(dialog, textvariable=uname_var, width=34)
        entry.pack(padx=16, pady=(0, 8))
        entry.focus_set()

        ttk.Label(dialog, text="BGG password (optional):",
                  padding=(16, 4, 16, 2)).pack(anchor="w")
        pwd_var = tk.StringVar(value=password)
        ttk.Entry(dialog, textvariable=pwd_var, width=34, show="●").pack(padx=16, pady=(0, 2))
        tk.Label(
            dialog, text="Only needed for private collections.",
            bg=C_BG, fg="#888", font=("Segoe UI", 8), padx=16, justify="left",
        ).pack(anchor="w", pady=(0, 8))

        # Claim this collection as your own — the checkbox alone is enough (no
        # name, no Friend created); the claim is keyed by the BGG username being
        # synced. Once one is claimed, the dialog just says which.
        claimed = self.settings.get("claimed_bgg_username") or ""
        claim_var = tk.BooleanVar(value=False)
        if claimed:
            tk.Label(
                dialog,
                text=f"You've already claimed \"{claimed}\" as your own collection.",
                bg=C_BG, fg="#888", font=("Segoe UI", 8), padx=16, justify="left",
            ).pack(anchor="w", pady=(2, 8))
        else:
            ttk.Checkbutton(dialog, text="Claim this collection as my own",
                            variable=claim_var).pack(anchor="w", padx=16, pady=(2, 0))
            tk.Label(
                dialog,
                text="Marks this synced collection as yours, so check-outs are only\n"
                     "offered for games from it. Doesn't add a friend — that only\n"
                     "happens when you add one directly or type a new name while\n"
                     "checking out or logging a play.",
                bg=C_BG, fg="#888", font=("Segoe UI", 8), padx=16, justify="left",
            ).pack(anchor="w", pady=(0, 8))

        btn_frame = ttk.Frame(dialog)
        btn_frame.pack(padx=16, pady=(4, 14), fill="x")
        btn_frame.columnconfigure(0, weight=1)  # spacer keeps buttons grouped right

        def do_import() -> None:
            uname = uname_var.get().strip()
            pwd   = pwd_var.get()
            if not uname:
                messagebox.showerror("Username required", "Enter your BGG username.", parent=dialog)
                return
            claim = claim_var.get()
            self.settings["bgg_username"] = uname
            self.settings.pop("bgg_password", None)
            config.save(self.settings)
            _kr_set_password(pwd)
            if hasattr(self, "username_var"):
                self.username_var.set(uname)
            dialog.destroy()
            self.status(f"Syncing with BGG for {uname}…")
            threading.Thread(
                target=self._import_from_username_bg,
                args=(uname, tok, pwd or None),
                kwargs={"claim_as_mine": claim},
                daemon=True,
            ).start()

        ttk.Button(btn_frame, text="Cancel", command=dialog.destroy).grid(
            row=0, column=1, padx=(0, 8))
        ttk.Button(btn_frame, text="Save & Sync", command=do_import).grid(
            row=0, column=2)
        dialog.bind("<Return>", lambda *_: do_import())
        dialog.bind("<Escape>", lambda *_: dialog.destroy())
        dialog.grab_set()

    def _import_from_username_bg(self, username: str, token: str,
                                   password: Optional[str] = None,
                                   claim_as_mine: bool = False) -> None:
        try:
            opener = None
            pwd = password or _kr_get_password()
            if pwd:
                self._post_status("Logging in to BGG…")
                try:
                    _jar, opener = bgg._bgg_login(username, pwd)
                except ValueError as e:
                    # Wrong credentials — clear stored password so user is prompted again
                    _kr_set_password("")
                    err = str(e)
                    self.after(0, lambda: messagebox.showerror("Login failed", err))
                    return
                except RuntimeError as e:
                    err = str(e)
                    self.after(0, lambda: messagebox.showerror("Login error", err))
                    return
                self._post_status("Login successful. Fetching collection…")

            games = bgg.import_from_username(username, token=token,
                                              on_status=self._post_status, opener=opener)
            if not games:
                self.after(0, lambda: messagebox.showinfo(
                    "Nothing found",
                    f"No games found in {username}'s BGG collection.\n"
                    "Check the username is correct. If your collection is private,\n"
                    "enter your BGG password in the sync dialog.",
                ))
                self._post_status("Import: nothing found.")
                return

            # Detect games that left THIS collection's BGG list (not other collections')
            bgg_ids = {g.bgg_id for g in games}
            with db.connect() as c:
                all_bgl = db.list_games(c, owned_only=False)
                _cid = db.collection_id_for_username(c, username)
                _old = db.collection_game_ids(c, _cid) if _cid else set()
            removed = [g for g in all_bgl if g["bgg_id"] in _old and g["bgg_id"] not in bgg_ids]

            self._save_games_to_db(games, collection_username=username)

            # Optionally claim this collection as this device's own, so the UI
            # only offers check-outs for games in it. The BGG username being
            # synced is the identity — no name is asked for and no Friend is
            # created. An existing claim is kept.
            if claim_as_mine and not self.settings.get("claimed_bgg_username"):
                self.settings["claimed_bgg_username"] = username
                config.save(self.settings)

            # Refresh everything (dashboard tiles, games, members, history,
            # plays) — not just the games grid — so the stat counts update too.
            self.after(0, self.refresh_all)
            self._post_status(f"Imported {len(games)} games. Downloading images…")
            if removed:
                self.after(0, lambda r=removed, cid=_cid: self._prompt_bgg_removals(r, cid))
            self._download_thumbnails_bg(games)
        except PermissionError as exc:
            self.after(0, lambda err=str(exc): messagebox.showerror(
                "Sync failed", err))
            self._post_status(f"Sync failed: {exc}")
        except Exception as exc:
            traceback.print_exc()
            self.after(0, lambda err=str(exc): messagebox.showerror(
                "Import failed",
                f"Could not import collection for '{username}':\n{err}",
            ))
            self._post_status("Import from BGG failed.")

    def _auto_sync_bgg(self, username: str, token: str) -> None:
        """Silent background sync triggered automatically on startup.

        Uses the same import_from_username path but never shows error dialogs —
        failures are reported only in the status bar so they don't interrupt the user.
        """
        self.status(f"Auto-syncing with BGG for {username}…")
        threading.Thread(
            target=self._auto_sync_bgg_bg,
            args=(username, token),
            daemon=True,
        ).start()

    def _auto_sync_bgg_bg(self, username: str, token: str) -> None:
        try:
            games = bgg.import_from_username(username, token=token, on_status=self._post_status)
            if not games:
                self._post_status("BGG auto-sync: no games found.")
                return
            # Detect games that left THIS collection's BGG list (not other collections')
            bgg_ids = {g.bgg_id for g in games}
            with db.connect() as c:
                all_bgl = db.list_games(c, owned_only=False)
                _cid = db.collection_id_for_username(c, username)
                _old = db.collection_game_ids(c, _cid) if _cid else set()
            removed = [g for g in all_bgl if g["bgg_id"] in _old and g["bgg_id"] not in bgg_ids]
            self._save_games_to_db(games, collection_username=username)
            self.after(0, self.refresh_all)
            n = len(games)
            self._post_status(f"BGG auto-sync complete: {n} game{'s' if n != 1 else ''} updated.")
            if removed:
                self.after(0, lambda r=removed, cid=_cid: self._prompt_bgg_removals(r, cid))
            self._download_thumbnails_bg(games)
        except Exception as exc:
            self._post_status(f"BGG auto-sync failed: {exc}")

    def _prompt_bgg_removals(self, removed: list, collection_id=None) -> None:
        """Main-thread dialog: offer to remove games no longer in the BGG collection.

        With multiple collections, removal unlinks the game from the synced
        collection and only deletes it entirely if it's in no other collection."""
        if not removed:
            return

        win = tk.Toplevel(self)
        win.title("Games No Longer in BGG Collection")
        win.transient(self)
        win.resizable(False, True)
        win.configure(bg=C_BG)

        _n = len(removed)
        _pl = "s" if _n != 1 else ""
        _vb = "are" if _n != 1 else "is"
        ttk.Label(
            win,
            text=(
                f"{_n} game{_pl} in your library {_vb} no longer in your BGG collection.\n"
                "Check the ones you want to remove from Board Game Library."
            ),
            wraplength=380, justify="left",
        ).pack(padx=20, pady=(16, 8), anchor="w")

        # Scrollable checklist
        list_frame = tk.Frame(win, bg=C_BG)
        list_frame.pack(fill="both", expand=True, padx=20)

        vsb = ttk.Scrollbar(list_frame, orient="vertical")
        vsb.pack(side="right", fill="y")
        canvas = tk.Canvas(list_frame, bg=C_BG, highlightthickness=0,
                           yscrollcommand=vsb.set, height=min(len(removed) * 28, 260))
        canvas.pack(side="left", fill="both", expand=True)
        vsb.configure(command=canvas.yview)

        inner = tk.Frame(canvas, bg=C_BG)
        canvas.create_window(0, 0, anchor="nw", window=inner)

        check_vars: list[tuple] = []   # (game_row, BooleanVar)
        for g in removed:
            var = tk.BooleanVar(value=True)
            ttk.Checkbutton(inner, text=g["name"], variable=var).pack(anchor="w", pady=1)
            check_vars.append((g, var))

        inner.update_idletasks()
        canvas.configure(scrollregion=canvas.bbox("all"))

        def _do_remove() -> None:
            to_del = [g for g, v in check_vars if v.get()]
            kept_elsewhere = 0
            if to_del:
                with db.connect() as c:
                    for g in to_del:
                        if collection_id is not None:
                            db.remove_game_from_collection(c, g["bgg_id"], collection_id)
                            remaining = c.execute(
                                "SELECT COUNT(*) FROM game_collections WHERE game_id = ?",
                                (g["bgg_id"],)).fetchone()[0]
                            if remaining == 0:
                                db.delete_game(c, g["bgg_id"])
                            else:
                                kept_elsewhere += 1
                        else:
                            db.delete_game(c, g["bgg_id"])
                self.refresh_games()
                n = len(to_del)
                gone = n - kept_elsewhere
                self.status(f"Removed {gone} game{'s' if gone != 1 else ''} from the library.")
                if kept_elsewhere:
                    messagebox.showinfo(
                        "Some games were kept",
                        f"{kept_elsewhere} of the {n} game{'s' if n != 1 else ''} "
                        f"{'are' if kept_elsewhere != 1 else 'is'} also in another collection in this "
                        "library, so they were taken out of this collection only and still show in your "
                        "games list.\n\n"
                        "If two of your collections are really the same BGG account "
                        "(for example 'Ballewcifer' and 'ballewcifer'), remove one of them in Settings so "
                        "games stop being listed twice.")
            win.destroy()

        btn_row = ttk.Frame(win)
        btn_row.pack(pady=12, padx=20, anchor="e")
        ttk.Button(btn_row, text="Keep All", command=win.destroy).pack(side="left", padx=(0, 6))
        ttk.Button(btn_row, text="Remove Selected", command=_do_remove).pack(side="left")

        win.bind("<Escape>", lambda *_: win.destroy())
        win.grab_set()

    def _sync_play_to_bgg_bg(
        self,
        username: str,
        password: str,
        bgg_id: int,
        played_at: str,
        player_names: str,
        notes: str,
    ) -> None:
        """Background thread: log a play to BGG and report the result via status bar."""
        try:
            ok, msg = bgg.log_play_to_bgg(
                username, password, bgg_id, played_at, player_names, notes
            )
            self._post_status(f"BGG sync: {msg}")
        except Exception as exc:
            self._post_status(f"BGG sync error: {exc}")

    def on_sync_api(self) -> None:
        token = bgg.BGG_APP_TOKEN
        username = self.settings.get("bgg_username", "")
        if not token:
            messagebox.showinfo(
                "Not configured",
                "The app's BGG API token has not been set yet.\n"
                "Contact the library administrator.",
            )
            return
        if not username:
            messagebox.showerror("Username missing", "Set your BGG username in Settings.")
            self.nb.select(self.settings_tab)
            return
        threading.Thread(target=self._sync_api_bg, args=(username, token), daemon=True).start()

    def _sync_api_bg(self, username: str, token: str) -> None:
        try:
            self._post_status(f"Fetching collection for {username}...")
            collection = bgg.fetch_collection(username, token=token, on_status=self._post_status,
                                               own_only=False)
            ids = [e.bgg_id for e in collection]
            self._post_status(f"Got {len(ids)} games. Fetching details...")
            details = bgg.fetch_things(ids, token=token, on_status=self._post_status)
            # merge collection-only fields (my_rating, my_comment, bgg_status) into details
            by_id = {d.bgg_id: d for d in details}
            for entry in collection:
                d = by_id.get(entry.bgg_id)
                if d is not None:
                    d.my_rating = entry.my_rating
                    d.my_comment = entry.my_comment
                    d.bgg_status = entry.bgg_status

            # Detect games that left THIS collection's BGG list (not other collections')
            bgg_ids = set(by_id.keys())
            with db.connect() as c:
                all_bgl = db.list_games(c, owned_only=False)
                _cid = db.collection_id_for_username(c, username)
                _old = db.collection_game_ids(c, _cid) if _cid else set()
            removed = [g for g in all_bgl if g["bgg_id"] in _old and g["bgg_id"] not in bgg_ids]

            self._save_games_to_db(list(by_id.values()), collection_username=username)
            self._post_status("Saved to database. Downloading thumbnails...")
            self._download_thumbnails_bg(list(by_id.values()))
            self.after(0, self.refresh_games)
            self._post_status(f"Sync complete: {len(by_id)} games.")
            if removed:
                self.after(0, lambda r=removed, cid=_cid: self._prompt_bgg_removals(r, cid))
        except Exception as e:
            traceback.print_exc()
            self.after(0, lambda err=e: messagebox.showerror("Sync failed", str(err)))
            self._post_status("Sync failed.")

    def on_download_images(self) -> None:
        with db.connect() as c:
            rows = c.execute("SELECT bgg_id, image_path FROM games").fetchall()
        # Only fetch games that are actually missing an image file on disk.
        # Best-at data is collected as a bonus during the same page scrape but
        # should NOT trigger hundreds of requests when all images already exist.
        needs_fetch = [
            r["bgg_id"] for r in rows
            if not r["image_path"] or not Path(r["image_path"]).exists()
        ]
        if not needs_fetch:
            messagebox.showinfo("Images", "All games already have images.")
            return
        self.status(f"Downloading images for {len(needs_fetch)} games in the background…")
        threading.Thread(
            target=self._fetch_and_cache_images_bg,
            args=(needs_fetch,),
            daemon=True,
        ).start()

    def on_upgrade_images(self) -> None:
        """Re-download low-resolution cover images at full quality.

        Older syncs stored BGG's tiny ~150 px thumbnails, so the Large card
        size couldn't show a bigger image. This finds every cover whose file is
        smaller than the largest card needs and re-fetches it full-size.
        """
        with db.connect() as c:
            rows = c.execute("SELECT bgg_id, image_path FROM games").fetchall()

        undersized: list[int] = []
        missing = 0
        for r in rows:
            p = r["image_path"]
            if not p or not Path(p).exists():
                missing += 1
                undersized.append(r["bgg_id"])
                continue
            try:
                if max(Image.open(p).size) < 400:
                    undersized.append(r["bgg_id"])
            except Exception:
                undersized.append(r["bgg_id"])

        if not undersized:
            messagebox.showinfo("Upgrade Image Quality",
                                "All cover images are already high-resolution.")
            return

        if not messagebox.askyesno(
            "Upgrade Image Quality",
            f"Re-download {len(undersized)} cover image"
            f"{'s' if len(undersized) != 1 else ''} at full resolution?\n\n"
            "This runs in the background and may take a few minutes "
            "(it's polite to BGG, ~2 per second).",
        ):
            return

        self.status(f"Upgrading {len(undersized)} cover images in the background…")
        threading.Thread(
            target=self._fetch_and_cache_images_bg,
            args=(undersized,),
            kwargs={"force": True},
            daemon=True,
        ).start()

    def on_random_game(self) -> None:
        """Game Picker: suggest one game from the library that fits the chosen criteria."""
        win = tk.Toplevel(self)
        win.title("Game Picker")
        win.transient(self)
        win.resizable(False, False)
        win.configure(bg=C_BG)

        frame = ttk.Frame(win, padding=16)
        frame.pack(fill="both", expand=True)

        ttk.Label(frame, text="🎲  Game Picker",
                  font=("Segoe UI", 13, "bold")).grid(row=0, column=0, columnspan=2,
                                                       sticky="w", pady=(0, 10))

        # ── criteria ──────────────────────────────────────────────────────────
        players_var    = tk.StringVar(value="Any")
        time_var       = tk.StringVar(value="Any")
        complexity_var = tk.StringVar(value="Any")
        coop_var       = tk.StringVar(value="Any")
        available_var  = tk.BooleanVar(value=True)
        unplayed_only_var = tk.BooleanVar(value=False)

        def crit_row(r, label, var, values):
            ttk.Label(frame, text=label).grid(row=r, column=0, sticky="w", pady=3, padx=(0, 10))
            cb = ttk.Combobox(frame, textvariable=var, values=values,
                              state="readonly", width=16)
            cb.grid(row=r, column=1, sticky="w", pady=3)

        crit_row(1, "Players:", players_var,
                 ["Any", "1", "2", "3", "4", "5", "6", "7", "8+"])
        crit_row(2, "Max play time:", time_var,
                 ["Any", "≤ 30 min", "≤ 60 min", "≤ 90 min", "≤ 120 min"])
        crit_row(3, "Complexity:", complexity_var,
                 ["Any", "Light (1–2)", "Medium (2–3)", "Heavy (3–5)"])
        crit_row(4, "Type:", coop_var,
                 ["Any", "Cooperative", "Competitive"])
        ttk.Checkbutton(frame, text="Only games that are available (not checked out)",
                        variable=available_var,
                        style="Filter.TCheckbutton").grid(row=5, column=0, columnspan=2,
                                                          sticky="w", pady=(6, 0))
        ttk.Checkbutton(frame, text="Only games I haven't played",
                        variable=unplayed_only_var,
                        style="Filter.TCheckbutton").grid(row=6, column=0, columnspan=2,
                                                          sticky="w", pady=(2, 0))

        ttk.Separator(frame, orient="horizontal").grid(
            row=7, column=0, columnspan=2, sticky="ew", pady=12)

        # ── result area ───────────────────────────────────────────────────────
        result_name = tk.StringVar(value="Set your criteria, then press Pick.")
        result_meta = tk.StringVar(value="")
        name_lbl = ttk.Label(frame, textvariable=result_name,
                             font=("Segoe UI", 12, "bold"), wraplength=320, justify="left")
        name_lbl.grid(row=8, column=0, columnspan=2, sticky="w")
        meta_lbl = ttk.Label(frame, textvariable=result_meta, foreground=C_INK_600,
                             font=("Segoe UI", 9), wraplength=320, justify="left")
        meta_lbl.grid(row=9, column=0, columnspan=2, sticky="w", pady=(2, 0))

        picked: list = [None]   # holds the current game row

        def _max_time_limit() -> Optional[int]:
            t = time_var.get()
            return {"≤ 30 min": 30, "≤ 60 min": 60,
                    "≤ 90 min": 90, "≤ 120 min": 120}.get(t)

        def _matches(g, open_ids) -> bool:
            if available_var.get() and g["bgg_id"] in open_ids:
                return False
            if unplayed_only_var.get() and not (g["own"] == 1 and g["is_unplayed"]):
                return False
            pv = players_var.get()
            if pv != "Any":
                mn, mx = g["min_players"], g["max_players"]
                if pv == "8+":
                    if not mx or mx < 8:
                        return False
                else:
                    n = int(pv)
                    lo = mn if mn else 1
                    hi = mx if mx else mn
                    if not hi or not (lo <= n <= hi):
                        return False
            lim = _max_time_limit()
            if lim is not None:
                pt = g["playing_time"] or g["max_playtime"] or g["min_playtime"]
                if pt is None or pt > lim:
                    return False
            cv = complexity_var.get()
            if cv != "Any":
                w = g["weight"]
                if w is None:
                    return False
                if cv == "Light (1–2)" and not (1.0 <= w <= 2.0):
                    return False
                if cv == "Medium (2–3)" and not (2.0 < w <= 3.0):
                    return False
                if cv == "Heavy (3–5)" and not (w > 3.0):
                    return False
            tv = coop_var.get()
            if tv == "Cooperative" and g["is_cooperative"] != 1:
                return False
            if tv == "Competitive" and g["is_cooperative"] != 0:
                return False
            return True

        def pick() -> None:
            with db.connect() as c:
                games = db.list_games(c)
                open_ids = {
                    r["game_id"] for r in c.execute(
                        "SELECT game_id FROM loans WHERE returned_at IS NULL")
                }
            pool = [g for g in games
                    if not db.is_expansion_or_promo(g["name"], g["is_expansion"])
                    and self._collection_pass(g["bgg_id"]) and _matches(g, open_ids)]
            if not pool:
                picked[0] = None
                result_name.set("No games match those criteria.")
                result_meta.set("Try loosening the filters above.")
                open_btn.state(["disabled"])
                return
            g = random.choice(pool)
            picked[0] = g
            result_name.set(g["name"])
            bits = []
            if g["year"]:
                bits.append(str(g["year"]))
            if g["min_players"] and g["max_players"]:
                bits.append(f'{g["min_players"]}–{g["max_players"]} players')
            pt = g["playing_time"] or g["max_playtime"]
            if pt:
                bits.append(f"{pt} min")
            if g["weight"]:
                bits.append(f'Complexity {g["weight"]:.1f}/5')
            if g["is_cooperative"] == 1:
                bits.append("🤝 Cooperative")
            elif g["is_cooperative"] == 0:
                bits.append("⚔️ Competitive")
            if g["bgg_id"] in open_ids:
                bits.append("⬤ checked out")
            result_meta.set(" · ".join(bits))
            open_btn.state(["!disabled"])
            pick_btn.configure(text="🎲  Pick again")

        def open_details() -> None:
            if picked[0] is not None:
                win.destroy()
                self.show_details(picked[0])

        # ── buttons ───────────────────────────────────────────────────────────
        btn_row = ttk.Frame(frame)
        btn_row.grid(row=10, column=0, columnspan=2, sticky="e", pady=(16, 0))
        ttk.Button(btn_row, text="Close", style="Ghost.TButton",
                   command=win.destroy).pack(side="left", padx=(0, 6))
        open_btn = ttk.Button(btn_row, text="Open Details", style="Ghost.TButton",
                              command=open_details)
        open_btn.pack(side="left", padx=(0, 6))
        open_btn.state(["disabled"])
        pick_btn = ttk.Button(btn_row, text="🎲  Pick", command=pick)
        pick_btn.pack(side="left")

        win.bind("<Escape>", lambda *_: win.destroy())
        win.grab_set()

    def on_add_game(self) -> None:
        """Search BGG by title, pick a result, then confirm/edit before saving."""
        dlg = tk.Toplevel(self)
        dlg.title("Add Game")
        dlg.transient(self)
        dlg.resizable(False, False)
        dlg.configure(bg=C_BG)

        ttk.Label(dlg, text="Search BoardGameGeek to add a game with its full details "
                  "filled in automatically.",
                  foreground=C_INK_500, font=("Segoe UI", 8),
                  padding=(12, 8, 12, 0)).pack(anchor="w")

        # ── search row ────────────────────────────────────────────────────────
        top = ttk.Frame(dlg, padding=(12, 12, 12, 4))
        top.pack(fill="x")
        ttk.Label(top, text="Game title:", font=("Segoe UI", 9, "bold")).pack(side="left")
        query_var = tk.StringVar()
        query_entry = ttk.Entry(top, textvariable=query_var, width=36)
        query_entry.pack(side="left", padx=(6, 6))
        search_btn = ttk.Button(top, text="Search BGG")
        search_btn.pack(side="left")

        # ── status + results list ─────────────────────────────────────────────
        status_var = tk.StringVar(value="Enter a title and press Search or Enter.")
        ttk.Label(dlg, textvariable=status_var, foreground=C_INK_600,
                  font=("Segoe UI", 8), padding=(12, 2)).pack(anchor="w")

        list_frame = ttk.Frame(dlg, padding=(12, 0, 12, 4))
        list_frame.pack(fill="both", expand=True)
        lb = tk.Listbox(list_frame, width=56, height=12, selectmode="single",
                        font=("Segoe UI", 9), activestyle="none",
                        selectbackground=C_BLUE, selectforeground=C_WHITE)
        sb = ttk.Scrollbar(list_frame, command=lb.yview)
        lb.configure(yscrollcommand=sb.set)
        sb.pack(side="right", fill="y")
        lb.pack(side="left", fill="both", expand=True)

        # ── buttons ───────────────────────────────────────────────────────────
        btn_frame = ttk.Frame(dlg, padding=(12, 4, 12, 12))
        btn_frame.pack(fill="x")
        ttk.Button(btn_frame, text="Cancel", command=dlg.destroy).pack(side="right", padx=(6, 0))
        add_btn = ttk.Button(btn_frame, text="Add Selected →", state="disabled")
        add_btn.pack(side="right")

        # One entry per listbox row: a (bgg_id, name, year) result, or None for a section heading.
        results: list = []

        def do_search(*_) -> None:
            q = query_var.get().strip()
            if not q:
                return
            search_btn.configure(state="disabled")
            add_btn.configure(state="disabled")
            status_var.set("Searching BGG…")
            lb.delete(0, "end")
            results.clear()

            def _bg():
                try:
                    tok = bgg.BGG_APP_TOKEN
                    found = bgg.search_games_grouped(q, token=tok)
                except Exception as exc:
                    self.after(0, lambda: status_var.set(f"Search failed: {exc}"))
                    self.after(0, lambda: search_btn.configure(state="normal"))
                    return
                self.after(0, lambda f=found: _show(f))

            def _show(sections):
                n = 0
                first = None
                for title, rows in sections:
                    results.append(None)
                    lb.insert("end", f"—  {title.upper()}  —")
                    lb.itemconfigure("end", background=C_BLUE_050, foreground=C_BLUE_700,
                                     selectbackground=C_BLUE_050, selectforeground=C_BLUE_700)
                    for row in rows:
                        results.append(row)
                        _, name, year = row
                        lb.insert("end", f"{name}  ({year})" if year else name)
                        if first is None:
                            first = len(results) - 1
                        n += 1
                status_var.set(f"{n} result{'s' if n != 1 else ''} — double-click or select and click Add.")
                search_btn.configure(state="normal")
                if first is not None:
                    lb.selection_set(first)
                    add_btn.configure(state="normal")

            threading.Thread(target=_bg, daemon=True).start()

        def on_select(*_):
            sel = lb.curselection()
            if sel and results[sel[0]] is None:      # a section heading isn't a game
                lb.selection_clear(0, "end")
                add_btn.configure(state="disabled")
            elif sel:
                add_btn.configure(state="normal")

        def proceed(*_) -> None:
            sel = lb.curselection()
            if not sel or results[sel[0]] is None:
                return
            bgg_id, name, year = results[sel[0]]
            dlg.destroy()
            self._fetch_and_open_edit(bgg_id, name, is_new=True)

        lb.bind("<<ListboxSelect>>", on_select)
        lb.bind("<Double-Button-1>", proceed)
        query_entry.bind("<Return>", do_search)
        search_btn.configure(command=do_search)
        add_btn.configure(command=proceed)

        dlg.bind("<Escape>", lambda *_: dlg.destroy())
        dlg.grab_set()
        query_entry.focus_set()

    def _fetch_and_open_edit(self, bgg_id: int, name: str, *, is_new: bool) -> None:
        """Fetch full BGG details for bgg_id, then open the edit/confirm dialog."""
        wait = tk.Toplevel(self)
        wait.title("Fetching…")
        wait.transient(self)
        wait.resizable(False, False)
        wait.configure(bg=C_BG)
        ttk.Label(wait, text=f'Fetching details for "{name}"...',
                  padding=(24, 16)).pack()
        wait.grab_set()
        wait.update()

        tok = (bgg.BGG_APP_TOKEN).strip() or None

        def _bg():
            details = None
            if tok:
                try:
                    details_list = bgg.fetch_things([bgg_id], token=tok)
                    details = details_list[0] if details_list else None
                except Exception as exc:
                    # Token present but fetch failed — show error and stop
                    err = str(exc)
                    self.after(0, lambda: [wait.destroy(),
                                           messagebox.showerror("Error",
                                               f"Could not fetch game data:\n{err}")])
                    return
            else:
                # No built-in token — fall back to page scrape for public data.
                details = bgg.fetch_game_details_from_page(bgg_id, fallback_name=name)
                if not details:
                    details = bgg.GameDetails(bgg_id=bgg_id, name=name)
            self.after(0, lambda d=details: [wait.destroy(),
                                             self._open_game_edit_dialog(d, is_new=is_new)])

        threading.Thread(target=_bg, daemon=True).start()

    def on_edit_game(self, game) -> None:
        """Open the edit dialog pre-filled from the existing DB row."""
        # Convert sqlite3.Row → GameDetails so the shared dialog can use it
        details = bgg.GameDetails(
            bgg_id       = game["bgg_id"],
            name         = game["name"],
            year         = game["year"],
            image_url    = game["image_url"],
            thumbnail_url= game["thumbnail_url"],
            min_players  = game["min_players"],
            max_players  = game["max_players"],
            min_playtime = game["min_playtime"],
            max_playtime = game["max_playtime"],
            playing_time = game["playing_time"],
            min_age      = game["min_age"],
            weight       = game["weight"],
            avg_rating   = game["avg_rating"],
            description  = game["description"],
            my_rating    = game["my_rating"],
            my_comment   = game["my_comment"],
            best_players = game["best_players"],
        )
        self._open_game_edit_dialog(details, is_new=False)

    def on_add_game_manual(self) -> None:
        """Open the shared game-edit dialog with no BGG data pre-filled, skipping
        the BGG search step entirely — for games not on BoardGameGeek."""
        self._open_game_edit_dialog(bgg.GameDetails(bgg_id=None, name=""),
                                    is_new=True, is_manual=True)

    def _open_game_edit_dialog(self, details: Optional[bgg.GameDetails], *,
                               is_new: bool, is_manual: bool = False) -> None:
        """Editable form pre-filled from a GameDetails object.

        is_new=True    → saves as a new game (or replaces if BGG ID already exists).
        is_new=False   → updates an existing game, preserving image_path.
        is_manual=True → opened via "Add Manually" (blank `details`, no BGG search);
                          shows a caption explaining the manual-entry flow.
        """
        if details is None:
            messagebox.showerror("Error", "No game data received from BGG.")
            return

        dlg = tk.Toplevel(self)
        dlg.title("Add Game — Confirm Details" if is_new else "Edit Game")
        dlg.transient(self)
        dlg.resizable(False, False)
        dlg.configure(bg=C_BG)

        lpad = {"padx": (12, 4), "pady": 3, "sticky": "e"}
        rpad = {"padx": (4, 12), "pady": 3, "sticky": "we"}

        # When opened via "Add Manually" a caption occupies row 0, pushing every
        # other row down by one (grid rows must be non-negative).
        _roff = 1 if is_manual else 0
        if is_manual:
            ttk.Label(dlg, text="Enter a game's details yourself — useful for games "
                      "not on BoardGameGeek.",
                      foreground=C_INK_500, font=("Segoe UI", 8),
                      ).grid(row=0, column=0, columnspan=2, padx=12, pady=(10, 0), sticky="w")

        def row_entry(r, label, value, width=34):
            r += _roff
            ttk.Label(dlg, text=label, font=("Segoe UI", 9, "bold")).grid(
                row=r, column=0, **lpad)
            var = tk.StringVar(value=str(value) if value is not None else "")
            ttk.Entry(dlg, textvariable=var, width=width).grid(row=r, column=1, **rpad)
            return var

        d = details
        # Play time: prefer playing_time, fall back to min/max average
        pt = d.playing_time or (
            ((d.min_playtime or 0) + (d.max_playtime or 0)) // 2 or None
        )

        name_var    = row_entry(0, "Name *",           d.name)
        year_var    = row_entry(1, "Year",              d.year,         width=10)
        bgg_id_var  = row_entry(2, "BGG ID",            d.bgg_id,       width=12)
        minp_var    = row_entry(3, "Min players",       d.min_players,  width=8)
        maxp_var    = row_entry(4, "Max players",       d.max_players,  width=8)
        time_var    = row_entry(5, "Play time (min)",   pt,             width=10)
        weight_var  = row_entry(6, "Complexity (1–5)",
                                f"{d.weight:.2f}" if d.weight else "", width=10)
        best_var    = row_entry(7, "Best at (players)",
                                d.best_players or "",         width=16)
        comment_var = row_entry(8, "Comment",           d.my_comment)

        # Tags row — uses existing tags from DB when editing
        ttk.Label(dlg, text="Tags", font=("Segoe UI", 9, "bold")).grid(row=9 + _roff, column=0, **lpad)
        existing_tags = ""
        if not is_new:
            with db.connect() as c:
                _row = db.get_game(c, d.bgg_id)
                if _row:
                    existing_tags = _row["tags"] or ""
        with db.connect() as c:
            _existing_tag_list = db.all_tags(c)
        tags_var = tk.StringVar(value=existing_tags)
        _AutocompleteEntry(dlg, _existing_tag_list, textvariable=tags_var, multi=True,
                           width=34).grid(row=9 + _roff, column=1, **rpad)
        ttk.Label(dlg, text="Comma-separated, e.g. Party, Family, Filler",
                  foreground=C_INK_500, font=("Segoe UI", 8),
                  ).grid(row=10 + _roff, column=1, sticky="w", padx=(4, 12), pady=(0, 2))

        ttk.Label(dlg, text="Description",
                  font=("Segoe UI", 9, "bold")).grid(row=11 + _roff, column=0, **lpad)
        desc_box = tk.Text(dlg, width=38, height=5, font=("Segoe UI", 9),
                           wrap="word", relief="solid", bd=1)
        desc_box.grid(row=11 + _roff, column=1, padx=(4, 12), pady=3, sticky="we")
        if d.description:
            desc_box.insert("1.0", d.description)

        _current_insert = False
        if not is_new and d and d.bgg_id and d.bgg_id > 0:
            with db.connect() as c:
                _gi = db.get_game(c, d.bgg_id)
                if _gi:
                    _current_insert = bool(_gi["has_insert"])
        insert_var = tk.BooleanVar(value=_current_insert)
        ttk.Label(dlg, text="3D Insert",
                  font=("Segoe UI", 9, "bold")).grid(row=12 + _roff, column=0, **lpad)
        ttk.Checkbutton(dlg, text="Has 3D printed insert",
                        variable=insert_var).grid(row=12 + _roff, column=1, sticky="w",
                                                   padx=(4, 12), pady=3)

        # Cooperative/competitive — auto-derived from BGG mechanics for a new
        # game, editable/overridable like any other field here.
        _COOP_LABELS = {None: "Unset", 1: "Cooperative", 0: "Competitive"}
        _COOP_VALUES = {v: k for k, v in _COOP_LABELS.items()}
        if is_new:
            _current_coop = bgg.derive_cooperative(d.mechanics)
        else:
            with db.connect() as c:
                _gi = db.get_game(c, d.bgg_id)
                _current_coop = _gi["is_cooperative"] if _gi else None
        coop_var = tk.StringVar(value=_COOP_LABELS[_current_coop])
        ttk.Label(dlg, text="Type",
                  font=("Segoe UI", 9, "bold")).grid(row=13 + _roff, column=0, **lpad)
        ttk.Combobox(dlg, textvariable=coop_var, state="readonly", width=16,
                     values=["Unset", "Cooperative", "Competitive"]
                     ).grid(row=13 + _roff, column=1, sticky="w", padx=(4, 12), pady=3)

        # Collection status — normally set by BGG sync, but editable here for
        # manually-added games (or to override until the next sync overwrites
        # it). Uses a colored tk.Menu (via Menubutton) rather than a plain
        # ttk.Combobox — a ttk.Combobox's dropdown can't be colored per item,
        # but tk.Menu's add_command can, so every status stands apart here
        # the same way it does in the badges elsewhere.
        # Status is optional, as on the phone: "No status" (the default for a new game) keeps the
        # game in the library without calling it Owned, Wishlist, etc.
        _NO_STATUS = "No status"
        _STATUS_LABEL_LIST = [_NO_STATUS, "Owned"] + [
            bgg.STATUS_LABELS[f] for f in bgg.STATUS_FLAGS if f != "own"
        ]
        _label_to_flag = {bgg.STATUS_LABELS[f]: f for f in bgg.STATUS_FLAGS}
        if is_new:
            _current_status_label = _NO_STATUS
        else:
            with db.connect() as c:
                _gi = db.get_game(c, d.bgg_id)
            if _gi and _gi["bgg_status"]:
                _current_status_label = bgg.STATUS_LABELS.get(_gi["bgg_status"], "Owned")
            else:
                _current_status_label = "Owned" if (_gi and _gi["own"] == 1) else _NO_STATUS
        status_var = tk.StringVar(value=_current_status_label)
        ttk.Label(dlg, text="Status (optional)",
                  font=("Segoe UI", 9, "bold")).grid(row=14 + _roff, column=0, **lpad)

        def _status_colors_for(label: str) -> dict:
            if label == _NO_STATUS:
                return {"bg": C_LINE_100, "text": C_INK_600}
            return bgg.STATUS_COLORS.get(_label_to_flag.get(label, "own"), bgg.STATUS_COLORS["own"])

        status_btn = tk.Menubutton(
            dlg, textvariable=status_var, relief="raised", bd=1, width=14,
            anchor="w", padx=6, font=("Segoe UI", 9),
        )
        status_menu = tk.Menu(status_btn, tearoff=0)

        def _pick_status(label: str) -> None:
            status_var.set(label)
            sc = _status_colors_for(label)
            status_btn.configure(bg=sc["bg"], fg=sc["text"],
                                  activebackground=sc["bg"], activeforeground=sc["text"])

        for _lbl in _STATUS_LABEL_LIST:
            _sc = _status_colors_for(_lbl)
            status_menu.add_command(
                label=_lbl, background=_sc["bg"], foreground=_sc["text"],
                command=lambda l=_lbl: _pick_status(l),
            )
        status_btn.configure(menu=status_menu)
        _pick_status(_current_status_label)
        status_btn.grid(row=14 + _roff, column=1, sticky="w", padx=(4, 12), pady=3)

        err_var = tk.StringVar()
        ttk.Label(dlg, textvariable=err_var, foreground=C_DR_TEXT,
                  font=("Segoe UI", 8)).grid(
            row=15 + _roff, column=0, columnspan=2, padx=12, sticky="w")

        # --- lock-status row (editing an existing game only) ---
        _FIELD_DISPLAY = {
            "name": "Name", "year": "Year",
            "min_players": "Min players", "max_players": "Max players",
            "playing_time": "Play time", "min_playtime": "Play time",
            "max_playtime": "Play time",
            "weight": "Complexity", "description": "Description",
            "my_comment": "Comment", "best_players": "Best at",
            "is_cooperative": "Type", "bgg_status": "Collection",
        }
        lock_lbl_var = tk.StringVar()
        lock_frame = ttk.Frame(dlg)
        lock_frame.grid(row=16 + _roff, column=0, columnspan=2,
                        padx=12, pady=(0, 2), sticky="w")
        ttk.Label(lock_frame, textvariable=lock_lbl_var,
                  foreground=C_INK_600, font=("Segoe UI", 8)).pack(side="left")

        def _refresh_lock_label() -> None:
            if is_new:
                return
            with db.connect() as c:
                mf = db.get_manual_fields(c, d.bgg_id)
            if mf:
                names = sorted({_FIELD_DISPLAY.get(f, f) for f in mf},
                               key=str.casefold)
                lock_lbl_var.set(f"🔒 Protected from sync: {', '.join(names)}")
                _clear_btn.pack(side="left", padx=(6, 0))
            else:
                lock_lbl_var.set("")
                _clear_btn.pack_forget()

        def _clear_locks() -> None:
            with db.connect() as c:
                db.set_manual_fields(c, d.bgg_id, set())
            _refresh_lock_label()

        _clear_btn = ttk.Button(lock_frame, text="Clear overrides",
                                command=_clear_locks)
        if not is_new:
            _refresh_lock_label()

        def save() -> None:
            name = name_var.get().strip()
            if not name:
                err_var.set("Name is required.")
                return

            def _i(v):
                s = v.get().strip()
                try: return int(s) if s else None
                except ValueError: return None

            def _f(v):
                s = v.get().strip()
                try: return float(s) if s else None
                except ValueError: return None

            bgg_id_s = bgg_id_var.get().strip()
            if bgg_id_s:
                try:
                    bgg_id = int(bgg_id_s)
                except ValueError:
                    err_var.set("BGG ID must be a whole number.")
                    return
            else:
                with db.connect() as c:
                    bgg_id = db.next_manual_id(c)

            pt_val = _i(time_var)

            # Preserve image_path / image_url if we're updating an existing game
            existing_image_path = None
            existing_image_url  = None
            existing_thumb_url  = None
            existing            = None
            with db.connect() as c:
                existing = db.get_game(c, bgg_id)
                if existing:
                    existing_image_path = existing["image_path"]
                    existing_image_url  = existing["image_url"]
                    existing_thumb_url  = existing["thumbnail_url"]

            game_row = {
                "bgg_id":        bgg_id,
                "name":          name,
                "year":          _i(year_var),
                "image_url":     existing_image_url  or d.image_url,
                "thumbnail_url": existing_thumb_url  or d.thumbnail_url,
                "image_path":    existing_image_path,
                "min_players":   _i(minp_var),
                "max_players":   _i(maxp_var),
                "min_playtime":  pt_val,
                "max_playtime":  pt_val,
                "playing_time":  pt_val,
                "min_age":       d.min_age,
                "weight":        _f(weight_var),
                "avg_rating":    d.avg_rating,
                "my_rating":     d.my_rating,
                "description":   desc_box.get("1.0", "end-1c").strip() or None,
                "categories":    ", ".join(d.categories) if d.categories else None,
                "mechanics":     ", ".join(d.mechanics)  if d.mechanics  else None,
                "designers":     ", ".join(d.designers)  if d.designers  else None,
                "publishers":    ", ".join(d.publishers) if d.publishers else None,
                "best_players":  best_var.get().strip() or None,
                "my_comment":    comment_var.get().strip() or None,
                "own":           1 if status_var.get() == "Owned" else 0,
                "last_synced":   db.now_iso(),
                "is_cooperative": _COOP_VALUES[coop_var.get()],
                "base_game_id":   d.base_game_id,
                "base_game_name": d.base_game_name,
                "bgg_status":    {v: k for k, v in bgg.STATUS_LABELS.items()}.get(status_var.get()),
            }
            with db.connect() as c:
                # Auto-lock any fields the user explicitly changed vs the DB.
                if not is_new and existing:
                    manual = db.get_manual_fields(c, bgg_id)
                    field_checks = [
                        ("name",         game_row["name"],         existing["name"]),
                        ("year",         game_row["year"],          existing["year"]),
                        ("min_players",  game_row["min_players"],   existing["min_players"]),
                        ("max_players",  game_row["max_players"],   existing["max_players"]),
                        ("best_players", game_row["best_players"],  existing["best_players"]),
                        ("description",  game_row["description"],   existing["description"]),
                        ("my_comment",   game_row["my_comment"],    existing["my_comment"]),
                        ("is_cooperative", game_row["is_cooperative"], existing["is_cooperative"]),
                    ]
                    for field, new_val, old_val in field_checks:
                        if new_val != old_val:
                            manual.add(field)
                    # Collection status and `own` move together — a manual status
                    # change should stay put until the next sync's real BGG data
                    # is deliberately allowed back in (via "Clear overrides").
                    if game_row["bgg_status"] != existing["bgg_status"]:
                        manual.update({"bgg_status", "own"})
                    # Weight: round to 2 dp to avoid float-precision false positives.
                    new_w = game_row["weight"]
                    old_w = existing["weight"]
                    if (new_w is None) != (old_w is None) or (
                        new_w is not None and old_w is not None
                        and round(new_w, 2) != round(old_w, 2)
                    ):
                        manual.add("weight")
                    # Playtime: all three columns move together.
                    old_pt = (existing["playing_time"]
                              if existing["playing_time"] is not None
                              else existing["min_playtime"])
                    if pt_val != old_pt:
                        manual.update({"playing_time", "min_playtime", "max_playtime"})
                    db.set_manual_fields(c, bgg_id, manual)

                db.upsert_game(c, game_row)
                # Save tags separately (not part of upsert to avoid clobbering on sync)
                db.set_tags(c, bgg_id, tags_var.get().strip())
                db.set_insert(c, bgg_id, bool(insert_var.get()))

            dlg.destroy()
            self.refresh_games(preserve_scroll=True)
            verb = "Added" if is_new else "Updated"
            self.status(f"{verb} \"{name}\".")
            if is_new and game_row.get("image_url"):
                threading.Thread(
                    target=self._fetch_and_cache_images_bg,
                    args=([bgg_id],),
                    daemon=True,
                ).start()

        btn_row = ttk.Frame(dlg, padding=(12, 4, 12, 12))
        btn_row.grid(row=17 + _roff, column=0, columnspan=2, sticky="e")
        ttk.Button(btn_row, text="Cancel", command=dlg.destroy).pack(side="left", padx=(0, 6))
        ttk.Button(btn_row, text="Save Game" if is_new else "Save Changes",
                   command=save).pack(side="left")

        dlg.columnconfigure(1, weight=1)
        dlg.bind("<Escape>", lambda *_: dlg.destroy())
        dlg.grab_set()

    def _fetch_and_cache_images_bg(self, bgg_ids: list[int], force: bool = False) -> None:
        """Download box-art for every game that is missing an image.

        Image URL priority:
          1. image_url / thumbnail_url already stored in the DB (from CSV import)
          2. BGG HTML page scrape via get_bgg_page_data (browser UA, no token)
             — also collects Best-at data in the same request.
        The /xmlapi2/thing endpoint is no longer used here as it now
        requires a Bearer token.

        When *force* is True, existing on-disk images are re-downloaded (used to
        upgrade old low-resolution thumbnails to full-size box art).
        """
        IMAGES_DIR.mkdir(parents=True, exist_ok=True)
        total = len(bgg_ids)
        done = 0
        img_ok = 0
        img_failed = 0
        last_error = ""

        for bgg_id in bgg_ids:
            self._post_status(f"Downloading images {done + 1}/{total}…")

            with db.connect() as c:
                row = db.get_game(c, bgg_id)

            need_image = force or not (row and row["image_path"] and Path(row["image_path"]).exists())

            # ── image download ────────────────────────────────────────────────
            if need_image:
                # 1. Use URL already in the DB (populated from CSV import).
                #    Prefer the full-resolution image over the tiny thumbnail.
                url = (
                    (row["image_url"]     if row else None)
                    or (row["thumbnail_url"] if row else None)
                )
                if url:
                    ext  = Path(url.split("?", 1)[0]).suffix or ".jpg"
                    dest = IMAGES_DIR / f"{bgg_id}{ext}"
                    try:
                        bgg.download_image(url, dest)
                        self._cap_image_file(str(dest))
                        with db.connect() as c:
                            db.set_image_path(c, bgg_id, str(dest))
                        img_ok += 1
                    except Exception as exc:
                        img_failed += 1
                        last_error = str(exc)
                    # skip the page scrape below — we already got the image
                    done += 1
                    time.sleep(0.5)
                    continue

            # ── BGG page scrape: image URL + best-at in one request ───────────
            need_best = not (row and row["best_players"])
            if need_image or need_best:
                try:
                    page = bgg.get_bgg_page_data(bgg_id)

                    if need_image and page.image_url:
                        url = page.image_url
                        ext  = Path(url.split("?", 1)[0]).suffix or ".jpg"
                        dest = IMAGES_DIR / f"{bgg_id}{ext}"
                        try:
                            bgg.download_image(url, dest)
                            self._cap_image_file(str(dest))
                            with db.connect() as c:
                                db.set_image_path(c, bgg_id, str(dest))
                            img_ok += 1
                        except Exception as exc:
                            img_failed += 1
                            last_error = str(exc)
                    elif need_image:
                        img_failed += 1
                        last_error = f"No image URL found for game #{bgg_id}"

                    if need_best and page.best_players:
                        with db.connect() as c:
                            c.execute(
                                "UPDATE games SET best_players = ? WHERE bgg_id = ?",
                                (page.best_players, bgg_id),
                            )
                except Exception as exc:
                    if need_image:
                        img_failed += 1
                        last_error = f"#{bgg_id}: {exc}"
                    # best-at is a bonus — never block on failure

            done += 1
            time.sleep(0.5)  # be polite to BGG

        self.after(0, self.refresh_games)
        msg = f"Done — {img_ok} of {total} images downloaded."
        if img_failed:
            msg += f"  {img_failed} failed."
        self._post_status(msg)
        self.after(0, self._clear_progress)

    def _post_status(self, msg: str) -> None:
        self.after(0, self.status, msg)

    def _save_games_to_db(self, games: list[bgg.GameDetails],
                          collection_username: Optional[str] = None,
                          collection_name: Optional[str] = None) -> None:
        # An expansion can be cross-linked on BGG to more than one base game (e.g. a game and
        # its Legacy edition) — bgg.py keeps every candidate. Prefer whichever one is actually
        # in the library (this sync batch, or already saved) over just "whichever BGG listed
        # first", which is what caused expansions to attach to the wrong base game.
        batch_ids = {game.bgg_id for game in games}
        def _resolve_base_game(g: bgg.GameDetails, c) -> tuple[Optional[int], Optional[str]]:
            if len(g.base_game_candidates) <= 1:
                return g.base_game_id, g.base_game_name
            for cid, cname in g.base_game_candidates:
                if cid in batch_ids or db.get_game(c, cid) is not None:
                    return cid, cname
            return g.base_game_id, g.base_game_name

        with db.connect() as c:
            for g in games:
                base_game_id, base_game_name = _resolve_base_game(g, c)
                row = {
                    "bgg_id": g.bgg_id,
                    "name": g.name,
                    "year": g.year,
                    "image_url": g.image_url,
                    "thumbnail_url": g.thumbnail_url,
                    "image_path": None,
                    "min_players": g.min_players,
                    "max_players": g.max_players,
                    "min_playtime": g.min_playtime,
                    "max_playtime": g.max_playtime,
                    "playing_time": g.playing_time,
                    "min_age": g.min_age,
                    "weight": g.weight,
                    "avg_rating": g.avg_rating,
                    "my_rating": g.my_rating,
                    "description": g.description,
                    "categories": ", ".join(g.categories) if g.categories else None,
                    "mechanics": ", ".join(g.mechanics) if g.mechanics else None,
                    "designers": ", ".join(g.designers) if g.designers else None,
                    "publishers": ", ".join(g.publishers) if g.publishers else None,
                    "best_players": g.best_players,
                    "my_comment": g.my_comment,
                    # BGG collection status, when known, determines real ownership;
                    # unknown status (e.g. an older CSV export with no status
                    # columns) defaults to owned, matching this function's
                    # pre-existing behavior.
                    "own": 1 if g.bgg_status in (None, "own") else 0,
                    "last_synced": db.now_iso(),
                    "is_expansion": int(g.is_expansion),
                    "is_cooperative": bgg.derive_cooperative(g.mechanics),
                    "base_game_id": base_game_id,
                    "base_game_name": base_game_name,
                    "bgg_status": g.bgg_status,
                }
                # Don't clobber image_path or manually-locked fields on re-sync.
                existing = db.get_game(c, g.bgg_id)
                skip: set = set()
                if existing:
                    if existing["image_path"]:
                        row["image_path"] = existing["image_path"]
                    skip = db.get_manual_fields(c, g.bgg_id)
                db.upsert_game(c, row, skip_fields=skip)

            # Link every synced game (owned, wishlist, for-trade, etc.) to this
            # collection so "Clear Collection" removes all of them, and collection
            # comparisons reflect the full BGG collection.
            if collection_username:
                cid = db.get_or_create_collection(
                    c, collection_username, collection_name or collection_username)
                all_ids = [g.bgg_id for g in games]
                db.replace_collection_games(c, cid, all_ids)

    # Largest card cover is 260 px tall; store covers a bit bigger so they look
    # crisp at the Large size, but cap to keep image files small on disk.
    IMAGE_MAX_PX = 700

    def _cap_image_file(self, path: str, max_px: int = IMAGE_MAX_PX) -> None:
        """Downscale an on-disk image in place if it exceeds *max_px* on a side."""
        try:
            im = Image.open(path)
            if max(im.size) <= max_px:
                return
            im.thumbnail((max_px, max_px), Image.LANCZOS)
            if im.mode in ("RGBA", "P", "LA"):
                im = im.convert("RGB")
            im.save(path, quality=90)
        except Exception:
            pass

    def _download_thumbnails_bg(self, games: list[bgg.GameDetails]) -> None:
        IMAGES_DIR.mkdir(parents=True, exist_ok=True)
        ok = 0
        failed = 0
        last_error = ""
        total = len(games)
        for i, g in enumerate(games, 1):
            self._post_status(f"Downloading images {i} of {total}…")
            # Prefer the full-resolution image so Large cards stay crisp; the
            # tiny BGG thumbnail is only a fallback.
            url = g.image_url or g.thumbnail_url
            if not url:
                continue
            with db.connect() as c:
                row = db.get_game(c, g.bgg_id)
                if row and row["image_path"] and Path(row["image_path"]).exists():
                    continue
            ext = Path(url.split("?", 1)[0]).suffix or ".jpg"
            dest = IMAGES_DIR / f"{g.bgg_id}{ext}"
            try:
                bgg.download_image(url, dest)
                self._cap_image_file(str(dest))
                with db.connect() as c:
                    db.set_image_path(c, g.bgg_id, str(dest))
                ok += 1
            except Exception as exc:
                failed += 1
                last_error = str(exc)
        self.after(0, self.refresh_games)
        msg = f"Done — {ok} of {total} images downloaded."
        if failed:
            msg += f" {failed} failed."
        self._post_status(msg)
        self.after(0, self._clear_progress)

    # ---------- check in / out ----------

    def on_check_out(self, game) -> None:
        if game["own"] != 1:
            messagebox.showerror("Not owned", "Only games you own can be checked out.")
            return
        # This device has claimed its synced collection as "mine": only games
        # in that collection may be checked out here (whichever entry point —
        # card button, right-click menu, double-click — got us here).
        claimed = self.settings.get("claimed_bgg_username")
        if claimed:
            with db.connect() as c:
                in_claimed = db.game_in_username_collection(c, claimed, game["bgg_id"])
            if not in_claimed:
                messagebox.showinfo(
                    "Not in your collection",
                    f"\"{game['name']}\" isn't in your claimed collection "
                    f"(\"{claimed}\"), so it can't be checked out here.")
                return
        with db.connect() as c:
            all_users = db.list_users(c)
            allowed = db.members_allowed_to_checkout(c, game["bgg_id"])
            # Owned expansions of this game that are free to check out too — offered as an
            # "also check out" checklist below, alongside the base game.
            available_expansions = [
                e for e in db.list_expansions_of(c, game["bgg_id"])
                if e["own"] == 1 and db.open_loan_for_game(c, e["bgg_id"]) is None
            ]

        # Friends who have claimed a different collection can only check out
        # their own games, so only eligible ones are suggested — but typing a
        # new name always works, same as the Log Play players field, since a
        # brand-new friend has no claim and can borrow anything.
        eligible = [u for u in all_users if u["id"] in allowed]
        names = [f"{u['first_name']} {u['last_name']}".strip() for u in eligible]

        dialog = tk.Toplevel(self)
        dialog.title("Check Out")
        dialog.transient(self)
        dialog.resizable(False, False)
        dialog.configure(bg=C_BG)
        ttk.Label(dialog, text=f"Check out \"{game['name']}\" to:").grid(row=0, column=0, columnspan=2, padx=12, pady=(12, 6), sticky="w")

        member_var = tk.StringVar(value="")
        _AutocompleteEntry(dialog, names, textvariable=member_var, width=30
                            ).grid(row=1, column=0, columnspan=2, padx=12, sticky="we")
        next_row = 2
        if all_users and not eligible:
            ttk.Label(dialog,
                text="No current friend can check out this game — type a new name to add one who can.",
                foreground=C_INK_500, font=("Segoe UI", 8), wraplength=260, justify="left",
            ).grid(row=next_row, column=0, columnspan=2, padx=12, pady=(4, 0), sticky="w")
            next_row += 1

        expansion_vars: dict[int, tk.BooleanVar] = {}
        if available_expansions:
            ttk.Label(dialog, text="Also check out:").grid(
                row=next_row, column=0, columnspan=2, padx=12, pady=(8, 0), sticky="w")
            next_row += 1
            for exp in available_expansions:
                var = tk.BooleanVar(value=False)
                expansion_vars[exp["bgg_id"]] = var
                ttk.Checkbutton(dialog, text=exp["name"], variable=var).grid(
                    row=next_row, column=0, columnspan=2, padx=24, sticky="w")
                next_row += 1

        ttk.Label(dialog, text="Due date (optional):").grid(row=next_row, column=0, columnspan=2, padx=12, pady=(8, 0), sticky="w")
        next_row += 1
        due_var = tk.StringVar()
        _date_entry(dialog, due_var, width=14).grid(row=next_row, column=0, padx=12, pady=(2, 4), sticky="w")
        next_row += 1

        ttk.Label(dialog, text="Notes (optional):").grid(row=next_row, column=0, columnspan=2, padx=12, pady=(4, 0), sticky="w")
        next_row += 1
        notes_var = tk.StringVar()
        ttk.Entry(dialog, textvariable=notes_var, width=34).grid(row=next_row, column=0, columnspan=2, padx=12, pady=(2, 8), sticky="we")
        next_row += 1

        def confirm() -> None:
            name = member_var.get().strip()
            if not name:
                messagebox.showerror("Enter a friend", "Type or select a friend to check out to.")
                return
            due = due_var.get().strip() or None
            try:
                with db.connect() as c:
                    match = next(
                        (u for u in all_users
                         if f"{u['first_name']} {u['last_name']}".strip().lower() == name.lower()),
                        None)
                    if match:
                        user_id = match["id"]
                    else:
                        # New name, not a current friend — auto-create them,
                        # same as logging a play with a new player name does.
                        last_space = name.rfind(" ")
                        first = name if last_space == -1 else name[:last_space]
                        last  = "" if last_space == -1 else name[last_space + 1:]
                        user_id = db.add_user(c, first, last)
                    if not db.user_can_checkout(c, user_id, game["bgg_id"]):
                        messagebox.showerror(
                            "Not in their collection",
                            f"{name} has claimed a collection and can only "
                            f"check out games from it.\n\"{game['name']}\" isn't in it.")
                        return
                    db.check_out(c, game["bgg_id"], user_id, notes_var.get().strip(), due_date=due)
                    checked_out_names = [game["name"]]
                    checked_out_ids = [game["bgg_id"]]
                    skipped_names = []
                    for exp_id, var in expansion_vars.items():
                        if not var.get():
                            continue
                        exp = next(e for e in available_expansions if e["bgg_id"] == exp_id)
                        if not db.user_can_checkout(c, user_id, exp_id):
                            skipped_names.append(exp["name"])
                            continue
                        db.check_out(c, exp_id, user_id, notes_var.get().strip(), due_date=due)
                        checked_out_names.append(exp["name"])
                        checked_out_ids.append(exp_id)
            except ValueError as e:
                messagebox.showerror("Cannot check out", str(e))
                return
            dialog.destroy()
            self._refresh_after_game_change(checked_out_ids)
            self.refresh_members()
            self.refresh_history()
            self.refresh_dashboard()
            msg = f"Checked out {', '.join(checked_out_names)} to {name}."
            if skipped_names:
                msg += f" ({', '.join(skipped_names)} not in {name}'s collection — skipped.)"
            self.status(msg)

        ttk.Button(dialog, text="Cancel", command=dialog.destroy).grid(row=next_row, column=0, padx=12, pady=(0, 12), sticky="we")
        ttk.Button(dialog, text="Check Out", command=confirm).grid(row=next_row, column=1, padx=12, pady=(0, 12), sticky="we")
        dialog.bind("<Escape>", lambda *_: dialog.destroy())
        dialog.grab_set()

    def _choose_game(self, title: str, prompt: str, games: list, on_pick) -> None:
        """Small searchable list of games; picking one (double-click, Enter or OK) calls on_pick(game)."""
        win = tk.Toplevel(self)
        win.title(title)
        win.transient(self)
        win.configure(bg=C_BG)
        ttk.Label(win, text=prompt).pack(anchor="w", padx=16, pady=(14, 6))
        q = tk.StringVar()
        ent = ttk.Entry(win, textvariable=q, width=44)
        ent.pack(fill="x", padx=16)
        lb = tk.Listbox(win, height=14, activestyle="dotbox", exportselection=False)
        lb.pack(fill="both", expand=True, padx=16, pady=8)
        shown: list = []

        def _fill(*_):
            term = q.get().strip().lower()
            shown[:] = [g for g in games if term in g["name"].lower()]
            lb.delete(0, "end")
            for g in shown:
                lb.insert("end", g["name"])
            if shown:
                lb.selection_set(0)

        def _ok(*_):
            sel = lb.curselection()
            if not sel:
                return
            g = shown[sel[0]]
            win.destroy()
            on_pick(g)

        q.trace_add("write", _fill)
        lb.bind("<Double-Button-1>", _ok)
        lb.bind("<Return>", _ok)
        ent.bind("<Return>", _ok)
        ent.bind("<Down>", lambda e: (lb.focus_set(), None))
        row = ttk.Frame(win)
        row.pack(anchor="e", padx=16, pady=(0, 14))
        ttk.Button(row, text="Cancel", command=win.destroy).pack(side="left", padx=(0, 6))
        ttk.Button(row, text="OK", command=_ok).pack(side="left")
        win.bind("<Escape>", lambda *_: win.destroy())
        _fill()
        ent.focus_set()
        win.grab_set()

    def on_quick_lending(self) -> None:
        """Dashboard quick action for both directions: ask Check out or Check in, unless
        only one makes sense (nothing out, or everything you own is out)."""
        with db.connect() as c:
            n_out = len(db.currently_checked_out(c))
            out_ids = {r[0] for r in c.execute("SELECT game_id FROM loans WHERE returned_at IS NULL")}
            n_in = sum(1 for g in db.list_games(c) if g["own"] == 1 and g["bgg_id"] not in out_ids)
        if n_out == 0:
            self.on_quick_check_out()
            return
        if n_in == 0:
            self.on_quick_check_in()
            return
        win = tk.Toplevel(self)
        win.title("Lending")
        win.transient(self)
        win.resizable(False, False)
        body = ttk.Frame(win, padding=self.SP["lg"])
        body.pack(fill="both", expand=True)
        ttk.Label(body, text=f"{n_out} game{'s' if n_out != 1 else ''} checked out.").pack(anchor="w", pady=(0, self.SP["md"]))

        def _go(fn):
            win.destroy()
            fn()
        first = ttk.Button(body, text="📤  Check out a game…", command=lambda: _go(self.on_quick_check_out))
        first.pack(fill="x")
        ttk.Button(body, text="📥  Check in a game…", style="Ghost.TButton",
                   command=lambda: _go(self.on_quick_check_in)).pack(fill="x", pady=(self.SP["sm"], 0))
        ttk.Button(body, text="Cancel", style="Quiet.TButton", command=win.destroy
                   ).pack(anchor="e", pady=(self.SP["md"], 0))
        win.bind("<Escape>", lambda *_: win.destroy())
        win.grab_set()
        first.focus_set()

    def on_quick_check_out(self) -> None:
        """Dashboard quick action: choose an owned game that's on the shelf, then check it out."""
        with db.connect() as c:
            out_ids = {r[0] for r in c.execute("SELECT game_id FROM loans WHERE returned_at IS NULL")}
            pool = [g for g in db.list_games(c) if g["own"] == 1 and g["bgg_id"] not in out_ids]
        if not pool:
            messagebox.showinfo("Check out", "Every game you own is already checked out.")
            return
        self._choose_game("Check out", "Which game is going out?", pool, self.on_check_out)

    def on_quick_check_in(self) -> None:
        """Dashboard quick action: choose a checked-out game, then check it in."""
        with db.connect() as c:
            pool = [g for g in (db.get_game(c, r["bgg_id"]) for r in db.currently_checked_out(c)) if g]
        if not pool:
            messagebox.showinfo("Check in", "Nothing is checked out right now.")
            return
        self._choose_game("Check in", "Which game came back?", pool, self.on_check_in)

    def on_check_in(self, game) -> None:
        with db.connect() as c:
            base_loan = db.open_loan_for_game(c, game["bgg_id"])
            # Owned expansions of this game that are ALSO checked out, and to the same
            # borrower — offered as a "also check in" checklist alongside the base game.
            # An expansion out to someone else isn't part of this check-in.
            checked_out_expansions = []
            if base_loan is not None:
                for exp in db.list_expansions_of(c, game["bgg_id"]):
                    exp_loan = db.open_loan_for_game(c, exp["bgg_id"])
                    if exp_loan is not None and exp_loan["user_id"] == base_loan["user_id"]:
                        checked_out_expansions.append(exp)

        if not checked_out_expansions:
            if not messagebox.askyesno("Check in", f"Mark \"{game['name']}\" as returned?"):
                return
            try:
                with db.connect() as c:
                    db.check_in(c, game["bgg_id"])
            except ValueError as e:
                messagebox.showerror("Cannot check in", str(e))
                return
            self._refresh_after_game_change([game["bgg_id"]])
            self.refresh_members()
            self.refresh_history()
            self.refresh_dashboard()
            self.status(f"Checked in \"{game['name']}\".")
            return

        dialog = tk.Toplevel(self)
        dialog.title("Check In")
        dialog.transient(self)
        dialog.resizable(False, False)
        dialog.configure(bg=C_BG)
        ttk.Label(dialog, text=f"Check in \"{game['name']}\"?").grid(
            row=0, column=0, columnspan=2, padx=12, pady=(12, 6), sticky="w")

        ttk.Label(dialog, text="Also check in:").grid(
            row=1, column=0, columnspan=2, padx=12, sticky="w")
        expansion_vars: dict[int, tk.BooleanVar] = {}
        row = 2
        for exp in checked_out_expansions:
            # Checked back in together by default — they were checked out to the same
            # borrower, so returning them together is the common case.
            var = tk.BooleanVar(value=True)
            expansion_vars[exp["bgg_id"]] = var
            ttk.Checkbutton(dialog, text=exp["name"], variable=var).grid(
                row=row, column=0, columnspan=2, padx=24, sticky="w")
            row += 1

        def confirm() -> None:
            try:
                with db.connect() as c:
                    db.check_in(c, game["bgg_id"])
                    checked_in_names = [game["name"]]
                    checked_in_ids = [game["bgg_id"]]
                    for exp_id, var in expansion_vars.items():
                        if var.get():
                            db.check_in(c, exp_id)
                            checked_in_names.append(
                                next(e["name"] for e in checked_out_expansions if e["bgg_id"] == exp_id))
                            checked_in_ids.append(exp_id)
            except ValueError as e:
                messagebox.showerror("Cannot check in", str(e))
                return
            dialog.destroy()
            self._refresh_after_game_change(checked_in_ids)
            self.refresh_members()
            self.refresh_history()
            self.refresh_dashboard()
            self.status(f"Checked in {', '.join(checked_in_names)}.")

        ttk.Button(dialog, text="Cancel", command=dialog.destroy).grid(
            row=row, column=0, padx=12, pady=(8, 12), sticky="we")
        ttk.Button(dialog, text="Check In", command=confirm).grid(
            row=row, column=1, padx=12, pady=(8, 12), sticky="we")
        dialog.bind("<Escape>", lambda *_: dialog.destroy())
        dialog.grab_set()

    # ---------- delete game ----------

    def on_delete_game(self, game) -> None:
        name = game["name"]
        if not messagebox.askyesno(
            "Remove from Library?",
            f'Remove "{name}" from Board Game Library?\n\n'
            "This will delete its check-out history and play logs from this app only.\n\n"
            "⚠  This does NOT delete the game from BGG. If it is still in your BGG\n"
            "collection, it will be added back the next time you sync.",
            icon="warning",
        ):
            return
        with db.connect() as c:
            db.delete_game(c, game["bgg_id"])
        self.refresh_games()
        self.refresh_history()
        self.status(f'Deleted "{name}".')

    def _add_collection_remove_item(self, menu, game) -> None:
        """Add 'Remove from <collection>' when a specific collection tab is active
        and this game belongs to it."""
        cid = self._active_collection
        if len(self._collections) < 2 or cid is None:
            return
        if cid not in self._gc_map.get(game["bgg_id"], set()):
            return
        cname = next((col["name"] for col in self._collections if col["id"] == cid), "collection")
        menu.add_command(label=f"Remove from “{cname}”",
                         command=lambda: self.on_remove_from_collection(game))

    def on_remove_from_collection(self, game) -> None:
        cid = self._active_collection
        if cid is None:
            return
        cname = next((col["name"] for col in self._collections if col["id"] == cid), "this collection")
        if not messagebox.askyesno(
            "Remove from collection",
            f'Remove "{game["name"]}" from the "{cname}" collection?\n\n'
            "The game stays in your library and in any other collections — it's just "
            "unlinked from this one. (A future sync of this collection may re-add it.)",
        ):
            return
        with db.connect() as c:
            db.remove_game_from_collection(c, game["bgg_id"], cid)
        self.refresh_games()
        self.status(f'Removed "{game["name"]}" from {cname}.')

    # ---------- favorite / insert toggles ----------

    def on_toggle_favorite(self, game) -> None:
        new_val = not bool(game["is_favorite"])
        with db.connect() as c:
            db.set_favorite(c, game["bgg_id"], new_val)
        self._refresh_after_game_change([game["bgg_id"]])

    # ---------- plays tab ----------

    def _build_plays_tab(self) -> None:
        SP = self.SP
        frame = ttk.Frame(self.plays_tab, padding=SP["lg"])
        frame.pack(fill="both", expand=True)

        ttk.Label(frame, text="Plays", style="Section.TLabel").pack(anchor="w")
        ttk.Separator(frame, orient="horizontal").pack(fill="x", pady=(SP["xs"], SP["md"]))

        # Row 1: what you can do to a play, plus which view to show.
        # Row 2: one set of filters shared by the Play Log and Stats views.
        actions = self._plays_actions = ttk.Frame(frame)
        actions.pack(fill="x", pady=(0, SP["sm"]))
        self._plays_filter_bar = ttk.Frame(frame)
        self._plays_filter_bar.pack(fill="x", pady=(0, SP["sm"]))

        # Shared filter state (Play Log + Stats).
        self._stats_period = tk.StringVar(value="all")
        self._stats_query = tk.StringVar(value="")
        self._stats_game_var = tk.StringVar(value=self._STATS_ANY_GAME)
        self._stats_friend_var = tk.StringVar(value=self._STATS_ANY_FRIEND)
        self._stats_game_ids: dict = {}
        self._stats_after = None
        self.plays_game_var = self._stats_game_var   # older name, same filter

        # Primary action first; everything else is Ghost / Quiet
        ttk.Button(actions, text="Log Play…", command=lambda: self.on_log_play(
            {"name": self.plays_game_var.get()}
            if self.plays_game_var.get() in self._stats_game_ids else None
        )).pack(side="left")
        ttk.Button(actions, text="Edit selected", style="Ghost.TButton",
                   command=self.on_edit_play).pack(side="left", padx=(SP["sm"], 0))
        ttk.Button(actions, text="Duplicate selected", style="Ghost.TButton",
                   command=self.on_duplicate_play).pack(side="left", padx=(SP["sm"], 0))
        ttk.Button(actions, text="Delete selected", style="Danger.TButton",
                   command=self.on_delete_play).pack(side="left", padx=(SP["lg"], 0))

        self._lb_showing = False
        self._stats_showing = False
        self._plays_mode = tk.StringVar(value="log")
        for i, (key, label) in enumerate((("stats", "📊 Stats"), ("leaderboard", "🏆 Leaderboard"),
                                          ("log", "📋 Play Log"))):
            ttk.Radiobutton(actions, text=label, value=key, variable=self._plays_mode,
                            style="Toolbutton",
                            command=lambda: self._show_plays_pane(self._plays_mode.get())
                            ).pack(side="right", padx=(SP["xs"] if i else 0, 0))

        bar = self._plays_filter_bar
        ttk.Label(bar, text="SEARCH", style="Filter.TLabel").pack(side="left", padx=(0, SP["xs"]))
        ttk.Entry(bar, textvariable=self._stats_query, width=22).pack(side="left")
        self._stats_query.trace_add("write", lambda *_: self._stats_schedule())
        ttk.Label(bar, text="GAME", style="Filter.TLabel").pack(side="left", padx=(SP["md"], SP["xs"]))
        self._stats_game_cb = ttk.Combobox(bar, textvariable=self._stats_game_var, state="readonly",
                                           width=26, values=[self._STATS_ANY_GAME])
        self._stats_game_cb.pack(side="left")
        self._stats_game_cb.bind("<<ComboboxSelected>>", lambda *_: self._refresh_plays_view())
        ttk.Label(bar, text="FRIEND", style="Filter.TLabel").pack(side="left", padx=(SP["md"], SP["xs"]))
        self._stats_friend_cb = ttk.Combobox(bar, textvariable=self._stats_friend_var, state="readonly",
                                             width=18, values=[self._STATS_ANY_FRIEND])
        self._stats_friend_cb.pack(side="left")
        self._stats_friend_cb.bind("<<ComboboxSelected>>", lambda *_: self._refresh_plays_view())
        ttk.Label(bar, text="WHEN", style="Filter.TLabel").pack(side="left", padx=(SP["md"], SP["xs"]))
        self._period_labels = {"all": "All time", "year": "This year", "30d": "Last 30 days"}
        self._period_var = tk.StringVar(value="All time")
        period_cb = ttk.Combobox(bar, textvariable=self._period_var, state="readonly", width=13,
                                 values=list(self._period_labels.values()))
        period_cb.pack(side="left")

        def _on_period(*_):
            key = {v: k for k, v in self._period_labels.items()}[self._period_var.get()]
            self._stats_period.set(key)
            self._refresh_plays_view()
        period_cb.bind("<<ComboboxSelected>>", _on_period)
        ttk.Button(bar, text="Clear filters", style="Quiet.TButton",
                   command=self._stats_clear).pack(side="left", padx=(SP["sm"], 0))

        # Right end: Columns… on the Play Log, Share recap… on Stats.
        self._plays_cols_btn = ttk.Button(
            bar, text="Columns…", style="Ghost.TButton",
            command=lambda: self._column_menu(self.plays_tree, "plays",
                                              self._plays_cols_btn.winfo_rootx(),
                                              self._plays_cols_btn.winfo_rooty()
                                              + self._plays_cols_btn.winfo_height()))
        self._plays_cols_btn.pack(side="right")
        self._recap_btn = ttk.Button(bar, text="Share recap…", command=self._open_recap_dialog)

        # One-line "how often have I played this?" summary for the chosen game.
        self.plays_summary_var = tk.StringVar(value="")
        self._plays_summary_lbl = ttk.Label(
            frame, textvariable=self.plays_summary_var,
            font=("Segoe UI", 10, "bold"), foreground=C_INK_600)
        # Packed only while a specific game is selected (see refresh_plays).

        # ── Play log pane ────────────────────────────────────────────────
        self._plays_pane = ttk.Frame(frame)
        self._plays_pane.pack(fill="both", expand=True)

        cols = ("game", "date", "players", "winner", "duration", "scores", "notes")
        self._plays_headings = {
            "game": "Game", "date": "Date", "players": "Players", "winner": "Winner",
            "duration": "Duration", "scores": "Scores", "notes": "Notes",
        }
        self.plays_tree = ttk.Treeview(self._plays_pane, columns=cols, show="headings")
        self.plays_tree.heading("game",     text="Game",     anchor="center")
        self.plays_tree.heading("date",     text="Date",     anchor="center")
        self.plays_tree.heading("players",  text="Players",  anchor="center")
        self.plays_tree.heading("winner",   text="Winner",   anchor="center")
        self.plays_tree.heading("duration", text="Duration", anchor="center")
        self.plays_tree.heading("scores",   text="Scores",   anchor="center")
        self.plays_tree.heading("notes",    text="Notes",    anchor="center")
        self._make_sortable(self.plays_tree, self._plays_headings)
        self.plays_tree.column("game",     width=290, anchor="center")
        self.plays_tree.column("date",     width=100, anchor="center")
        self.plays_tree.column("players",  width=450, anchor="center")
        self.plays_tree.column("winner",   width=130, anchor="center")
        self.plays_tree.column("duration", width=80,  anchor="center")
        self.plays_tree.column("scores",   width=420, anchor="center")
        self.plays_tree.column("notes",    width=90, anchor="center")

        vsb = ttk.Scrollbar(self._plays_pane, orient="vertical",
                             command=self.plays_tree.yview)
        self.plays_tree.configure(yscrollcommand=vsb.set)
        self.plays_tree.pack(side="left", fill="both", expand=True)
        vsb.pack(side="left", fill="y")
        self._add_column_chooser(self.plays_tree, "plays")
        self._tidy_table(self.plays_tree, left=("game", "players", "winner", "scores", "notes"),
                         fit={"date": DATE_SAMPLE, "duration": "120 min"})
        self.plays_tree.bind("<Double-1>", lambda *_: self.on_edit_play())
        self.plays_tree.bind("<Return>",   lambda *_: self.on_edit_play())

        # ── Leaderboard pane (hidden until toggled) ──────────────────────
        self._lb_pane = ttk.Frame(frame)
        # Not packed yet — shown on toggle

        lb_vsb2 = ttk.Scrollbar(self._lb_pane, orient="vertical")
        lb_vsb2.pack(side="right", fill="y")
        self._lb_canvas = tk.Canvas(self._lb_pane, bg=C_BG, highlightthickness=0,
                                    yscrollcommand=lb_vsb2.set)
        self._lb_canvas.pack(side="left", fill="both", expand=True)
        lb_vsb2.configure(command=self._lb_canvas.yview)
        self._lb_inner = ttk.Frame(self._lb_canvas)
        _lb_win = self._lb_canvas.create_window((0, 0), window=self._lb_inner, anchor="nw")
        self._lb_canvas.bind("<Configure>",
                             lambda e: self._lb_canvas.itemconfigure(_lb_win, width=e.width))
        self._lb_inner.bind("<Configure>",
                            lambda e: self._lb_canvas.configure(
                                scrollregion=self._lb_canvas.bbox("all")))
        # Ribbon image cache keyed by (rank, size) so different sizes don't collide
        if not hasattr(self, '_ribbon_photos'):
            self._ribbon_photos: dict = {}

        # ── Stats pane (hidden until toggled) ────────────────────────────
        # Its filters are the shared bar above; only the count line lives here.
        self._stats_count_var = tk.StringVar(value="")
        self._stats_pane = ttk.Frame(frame)
        ttk.Label(self._stats_pane, textvariable=self._stats_count_var, style="Muted.TLabel"
                  ).pack(side="top", anchor="w", padx=10, pady=(0, 4))

        st_vsb = ttk.Scrollbar(self._stats_pane, orient="vertical")
        st_vsb.pack(side="right", fill="y")
        self._stats_canvas = tk.Canvas(self._stats_pane, bg=C_BG, highlightthickness=0,
                                       yscrollcommand=st_vsb.set)
        self._stats_canvas.pack(side="left", fill="both", expand=True)
        st_vsb.configure(command=self._stats_canvas.yview)
        self._stats_inner = ttk.Frame(self._stats_canvas)
        _st_win = self._stats_canvas.create_window((0, 0), window=self._stats_inner, anchor="nw")
        self._stats_canvas.bind("<Configure>",
                                lambda e: self._stats_canvas.itemconfigure(_st_win, width=e.width))
        self._stats_inner.bind("<Configure>",
                               lambda e: self._stats_canvas.configure(
                                   scrollregion=self._stats_canvas.bbox("all")))

    _STATS_ANY_GAME = "Any game"
    _STATS_ANY_FRIEND = "Any friend"

    def _stats_schedule(self) -> None:
        """Refresh the Play Log / Stats shortly after the last keystroke in the search box."""
        if self._stats_after is not None:
            self.after_cancel(self._stats_after)
        self._stats_after = self.after(250, self._refresh_plays_view)

    def _refresh_plays_view(self) -> None:
        """Re-apply the shared filters to whichever Plays view is showing."""
        if self._stats_after is not None:
            self.after_cancel(self._stats_after)
            self._stats_after = None
        if self._stats_showing:
            self._refresh_stats()
        else:
            self.refresh_plays()

    def _play_filters(self, plays) -> "play_stats.PlayFilters":
        """Keep the Game / Friend pickers in step with the plays (dropping a stale choice),
        and return the filters currently chosen."""
        any_game, any_friend = self._STATS_ANY_GAME, self._STATS_ANY_FRIEND
        self._stats_game_ids = {g["name"]: g["game_id"] for g in play_stats.most_played_games(plays)}
        friends = play_stats.player_names_in(plays)
        self._stats_game_cb.configure(values=[any_game] + sorted(self._stats_game_ids, key=str.lower))
        self._stats_friend_cb.configure(values=[any_friend] + friends)
        if self._stats_game_var.get() not in self._stats_game_ids:
            self._stats_game_var.set(any_game)
        if self._stats_friend_var.get() not in friends:
            self._stats_friend_var.set(any_friend)
        friend = self._stats_friend_var.get()
        return play_stats.PlayFilters(
            period=self._stats_period.get(),
            game_id=self._stats_game_ids.get(self._stats_game_var.get()),
            friend=None if friend == any_friend else friend,
            query=self._stats_query.get())

    def _open_recap_dialog(self) -> None:
        """Preview and save a shareable picture of one month's or year's plays."""
        with db.connect() as c:
            plays = db.list_plays(c)
            games = db.list_games(c, owned_only=False)
        if not plays:
            messagebox.showinfo("Share a recap", "Log some plays first, then come back to share a recap.")
            return

        win = tk.Toplevel(self)
        win.title("Share a recap")
        win.transient(self)
        win.configure(bg=C_BG)
        win.geometry("520x760")

        state = {"period": recap_stats.default_period(plays), "image": None, "photo": None,
                 "recap": None, "layout": {}}
        kind_var = tk.StringVar(value=state["period"].kind)
        label_var = tk.StringVar()

        bar = ttk.Frame(win)
        bar.pack(fill="x", padx=12, pady=(12, 6))
        for text, val in (("Month", "month"), ("Year", "year")):
            ttk.Radiobutton(bar, text=text, value=val, variable=kind_var, style="Toolbutton",
                            command=lambda: set_kind()).pack(side="left", padx=(0, 6))
        next_btn = ttk.Button(bar, text="▶", width=3, command=lambda: shift(1))
        next_btn.pack(side="right")
        ttk.Label(bar, textvariable=label_var, width=10, anchor="center",
                  font=("Segoe UI", 11, "bold")).pack(side="right", padx=6)
        ttk.Button(bar, text="◀", width=3, command=lambda: shift(-1)).pack(side="right")

        body = ttk.Frame(win)
        body.pack(fill="both", expand=True, padx=12)
        vsb = ttk.Scrollbar(body, orient="vertical")
        vsb.pack(side="right", fill="y")
        canvas = tk.Canvas(body, bg=C_BG, highlightthickness=0, yscrollcommand=vsb.set)
        canvas.pack(side="left", fill="both", expand=True)
        vsb.configure(command=canvas.yview)
        canvas.bind("<MouseWheel>", lambda e: canvas.yview_scroll(-1 * (e.delta // 120 or (1 if e.delta > 0 else -1)), "units"))

        foot = ttk.Frame(win)
        foot.pack(fill="x", padx=12, pady=12)
        save_btn = ttk.Button(foot, text="Save as picture…")
        save_btn.pack(side="left")
        ttk.Button(foot, text="Close", style="Quiet.TButton", command=win.destroy).pack(side="right")
        ttk.Label(foot, text="Click a number to see what it means", style="Muted.TLabel"
                  ).pack(side="right", padx=12)
        win.bind("<Escape>", lambda *_: win.destroy())
        # Wide enough for the whole footer (button, hint and Close) at any text size or display scaling.
        win.update_idletasks()
        need_w = max(520, foot.winfo_reqwidth() + 24)
        win.geometry(f"{need_w}x760")
        win.minsize(need_w, 480)

        def tile_at(event):
            """The number tile under the mouse in the preview, or None."""
            img = state["image"]
            if img is None:
                return None
            k = img.width / 440
            x, y = canvas.canvasx(event.x) * k, canvas.canvasy(event.y) * k
            for x0, y0, x1, y1, label in state["layout"].get("tiles", []):
                if x0 <= x <= x1 and y0 <= y <= y1:
                    return label
            return None

        def show_detail(label: str) -> None:
            """What a number means, plus the players / games behind it where there are some."""
            recap = state["recap"]
            title, message, rows = recap_stats.tile_help(label, recap)
            dlg = tk.Toplevel(win)
            dlg.title(title)
            dlg.transient(win)
            dlg.configure(bg=C_BG)
            dlg.minsize(380, 200)
            ttk.Label(dlg, text=title, font=("Segoe UI", 14, "bold")).pack(anchor="w", padx=16, pady=(14, 4))
            ttk.Label(dlg, text=message, wraplength=420, justify="left").pack(anchor="w", padx=16)
            footer = ttk.Frame(dlg)
            footer.pack(side="bottom", fill="x", padx=16, pady=12)
            done = ttk.Button(footer, text="Done", command=dlg.destroy)
            done.pack(side="right")
            if rows is not None:
                ttk.Label(dlg, style="Muted.TLabel",
                          text=("None this period." if not rows else f"{len(rows)} in {recap.title}")
                          ).pack(anchor="w", padx=16, pady=(12, 4))
                frame = ttk.Frame(dlg)
                frame.pack(fill="both", expand=True, padx=16)
                tv = ttk.Treeview(frame, columns=("name", "note"), show="", selectmode="none",
                                  height=max(1, min(len(rows), 8)))
                tv.column("name", width=300, anchor="w")
                tv.column("note", width=90, anchor="e")
                sb = ttk.Scrollbar(frame, orient="vertical", command=tv.yview)
                tv.configure(yscrollcommand=sb.set)
                tv.pack(side="left", fill="both", expand=True)
                sb.pack(side="right", fill="y")
                for name, note in rows:
                    tv.insert("", "end", values=(name, note))
                self._stripe_rows(tv)
            # Size to the contents, whatever the text length or display scaling, so the list is never squeezed out.
            dlg.update_idletasks()
            dlg.geometry(f"{max(460, dlg.winfo_reqwidth())}x{min(dlg.winfo_reqheight(), dlg.winfo_screenheight() - 120)}")
            dlg.bind("<Escape>", lambda *_: dlg.destroy())
            dlg.grab_set()
            done.focus_set()

        def on_click(event) -> None:
            label = tile_at(event)
            if label and state["recap"] is not None:
                show_detail(label)

        canvas.bind("<Button-1>", on_click)
        canvas.bind("<Motion>", lambda e: canvas.configure(cursor="hand2" if tile_at(e) else ""))

        def redraw() -> None:
            period = state["period"]
            recap = recap_stats.build_recap(plays, games, period)
            layout: dict = {}
            try:
                img = recap_card.render_recap(
                    recap, _resource_path("assets/powered-by-bgg.png"), _resource_path("assets/app-icon.png"),
                    layout=layout)
            except Exception as e:                                   # a bad cover file shouldn't block the dialog
                messagebox.showerror("Share a recap", f"Could not draw the recap card:\n{e}", parent=win)
                return
            state["image"] = img
            state["recap"] = recap
            state["layout"] = layout
            label_var.set(period.title)
            today = datetime.now()
            latest = (period.year >= today.year) if period.kind == "year" else (
                period.year * 12 + period.month >= today.year * 12 + today.month)
            next_btn.state(["disabled"] if latest else ["!disabled"])
            save_btn.state(["!disabled"] if recap.plays else ["disabled"])
            shown = img.resize((440, round(img.height * 440 / img.width)), Image.LANCZOS)
            state["photo"] = ImageTk.PhotoImage(shown)
            canvas.delete("all")
            canvas.create_image(0, 0, anchor="nw", image=state["photo"])
            canvas.configure(scrollregion=(0, 0, 440, shown.height))
            canvas.yview_moveto(0)

        def shift(delta: int) -> None:
            state["period"] = state["period"].shift(delta)
            redraw()

        def set_kind() -> None:
            p = state["period"]
            if kind_var.get() == p.kind:
                return
            if kind_var.get() == "year":
                state["period"] = recap_stats.Period("year", p.year)
            else:
                state["period"] = recap_stats.default_period(plays)
            redraw()

        def save() -> None:
            img = state["image"]
            if img is None:
                return
            path = filedialog.asksaveasfilename(
                parent=win, defaultextension=".png", filetypes=[("PNG picture", "*.png")],
                initialfile=f"BoardGameLibrary-recap-{state['period'].title.replace(' ', '-')}.png",
                title="Save recap picture")
            if not path:
                return
            try:
                img.save(path, "PNG")
            except OSError as e:
                messagebox.showerror("Share a recap", f"Could not save the picture:\n{e}", parent=win)
                return
            self.status(f"Saved the {state['period'].title} recap to {path}")

        save_btn.configure(command=save)
        redraw()

    def _stats_clear(self) -> None:
        self._stats_period.set("all")
        self._period_var.set(self._period_labels["all"])
        self._stats_query.set("")
        self._stats_game_var.set(self._STATS_ANY_GAME)
        self._stats_friend_var.set(self._STATS_ANY_FRIEND)
        self._refresh_plays_view()

    def _show_plays_pane(self, mode: str) -> None:
        """Show the 'log', 'leaderboard' or 'stats' pane of the Plays tab."""
        self._plays_pane.pack_forget()
        self._lb_pane.pack_forget()
        self._stats_pane.pack_forget()
        self._lb_showing = mode == "leaderboard"
        self._stats_showing = mode == "stats"
        self._plays_mode.set(mode)
        # The leaderboard counts every win, so the filters only show for the log and Stats.
        if mode == "leaderboard":
            self._plays_filter_bar.pack_forget()
        elif not self._plays_filter_bar.winfo_ismapped():
            self._plays_filter_bar.pack(fill="x", pady=(0, self.SP["sm"]), after=self._plays_actions)
        self._plays_cols_btn.pack_forget()
        self._recap_btn.pack_forget()
        (self._recap_btn if mode == "stats" else self._plays_cols_btn).pack(side="right")
        if mode != "log":
            self._plays_summary_lbl.pack_forget()
        {"log": self._plays_pane, "leaderboard": self._lb_pane,
         "stats": self._stats_pane}[mode].pack(fill="both", expand=True)
        if mode == "leaderboard":
            self._refresh_leaderboard()
        elif mode == "stats":
            self._refresh_stats()
        else:
            self.refresh_plays()

    def _toggle_leaderboard(self) -> None:
        self._show_plays_pane("log" if self._lb_showing else "leaderboard")

    def _toggle_stats(self) -> None:
        self._show_plays_pane("log" if self._stats_showing else "stats")

    # Column shares for the ranked tables: the name, then each value column.
    RANK_W = 64

    def _rank_grid(self, parent, bg, columns: int, pady: int) -> tk.Frame:
        row = tk.Frame(parent, bg=bg, padx=8, pady=pady)
        row.pack(fill="x", padx=6, pady=2)
        row.columnconfigure(0, minsize=self.RANK_W)
        row.columnconfigure(1, weight=3, uniform="rank")
        for col in range(2, columns + 1):
            row.columnconfigure(col, weight=2, uniform="rank")
        return row

    def _rank_cell(self, row, col: int, text: str, bg, font, color) -> None:
        # width=1: the column share decides the width, so every row lines up.
        tk.Label(row, text=text, bg=bg, font=font, foreground=color, anchor="w", width=1).grid(
            row=0, column=col, sticky="ew", padx=(0, 12))

    def _rank_header(self, parent, headings: tuple) -> None:
        row = self._rank_grid(parent, C_BG, len(headings), 0)
        for col, text in enumerate(("Rank",) + headings):
            self._rank_cell(row, col, text, C_BG, ("Segoe UI", 9, "bold"), C_INK_500)

    def _rank_row(self, parent, i: int, values: tuple, frac: float, on_click=None) -> None:
        """One ranked row: medal (top 3) or number, name, then the value columns. The
        first value column carries a bar showing its size against the leader."""
        ROW_COLORS = {0: "#fff8d6", 1: "#f2f2f2", 2: "#fdf0e6"}
        BAR_COLORS = {0: "#d4a017", 1: "#8a9ba8", 2: "#a0522d"}
        bg = ROW_COLORS.get(i, C_BG)
        row = self._rank_grid(parent, bg, len(values), 4)
        if i < 3:
            key = (i, 44)
            if key not in self._ribbon_photos:
                self._ribbon_photos[key] = self._make_ribbon_photo(i, 44)
            tk.Label(row, image=self._ribbon_photos[key], bg=bg).grid(row=0, column=0, sticky="w")
        else:
            tk.Label(row, text=str(i + 1), bg=bg, font=("Segoe UI", 11, "bold"),
                     foreground=C_INK_500, width=4, anchor="center").grid(row=0, column=0, sticky="w")
        bold = "bold" if i < 3 else "normal"
        for col, text in enumerate(values, start=1):
            if col != 2:
                self._rank_cell(row, col, text, bg, ("Segoe UI", 11, bold) if col == 1 else ("Segoe UI", 10),
                                C_INK_900 if col == 1 else C_INK_600)
                continue
            cell = tk.Frame(row, bg=bg)
            cell.grid(row=0, column=col, sticky="ew", padx=(0, 12))
            tk.Label(cell, text=text, bg=bg, font=("Segoe UI", 10), foreground=C_INK_600).pack(anchor="w")
            bar_bg = tk.Frame(cell, bg=C_LINE_200, height=5, width=120)
            bar_bg.pack(anchor="w")
            bar_bg.pack_propagate(False)
            tk.Frame(bar_bg, bg=BAR_COLORS.get(i, C_NAVY_900), width=int(max(0.0, min(1.0, frac)) * 120),
                     height=5).place(x=0, y=0)
        if on_click:
            def _bind(w):
                w.bind("<Button-1>", lambda _e: on_click())
                w.configure(cursor="hand2")
                for child in w.winfo_children():
                    _bind(child)
            _bind(row)

    def _stats_show_game(self, name: str) -> None:
        """Jump from the Stats pane to the play log filtered to one game."""
        self._show_plays_pane("log")
        self.plays_game_var.set(name)
        self.refresh_plays()

    def _refresh_stats(self) -> None:
        if self._stats_after is not None:
            self.after_cancel(self._stats_after)
            self._stats_after = None
        scroll = self._stats_canvas.yview()[0]
        for w in self._stats_inner.winfo_children():
            w.destroy()
        with db.connect() as c:
            plays = db.list_plays(c)
        inner = self._stats_inner

        flt = self._play_filters(plays)
        filters_on = play_stats.has_play_filters(flt)
        stat_plays = play_stats.filter_plays(plays, flt)
        year_plays = play_stats.plays_this_year(plays)
        plural = "s" if len(plays) != 1 else ""
        self._stats_count_var.set(
            f"{len(stat_plays)} of {len(plays)} play{plural} match" if filters_on else
            f"{year_plays} play{'s' if year_plays != 1 else ''} this year  ·  {len(plays)} total")

        def section(text: str) -> None:
            ttk.Label(inner, text=text.upper(), style="Muted.TLabel",
                      font=("Segoe UI", 9, "bold")).pack(anchor="w", padx=10, pady=(14, 4))

        # ── Most played games ────────────────────────────────────────────
        section("Most played games")
        top = play_stats.most_played_games(stat_plays)
        if not top:
            ttk.Label(inner, text=("No plays match these filters." if filters_on
                                   else "No plays logged yet."),
                      style="Muted.TLabel").pack(anchor="w", padx=10, pady=4)
        if top:
            self._rank_header(inner, ("Game", "Plays", "Last played", "Time played", "Top winner"))
        for i, g in enumerate(top):
            hours, minutes = divmod(g["minutes"], 60)
            spent = f"{hours} h {minutes:02d} min" if hours else (f"{minutes} min" if minutes else "—")
            self._rank_row(
                inner, i, (g["name"], str(g["count"]), fmt_date(g["last_played"]), spent,
                           g["top_winner"] or "—"),
                g["count"] / top[0]["count"], on_click=lambda n=g["name"]: self._stats_show_game(n))

        # ── Win rate ─────────────────────────────────────────────────────
        section("Win rate")
        records = play_stats.player_records(stat_plays)
        # With filters on the sample is small by design, so show every player with a counted play.
        min_ranked = 1 if filters_on else play_stats.MIN_RANKED_PLAYS
        ranked = [r for r in records if r["plays"] >= min_ranked]
        if not ranked:
            ttk.Label(inner, text=("No plays with a recorded winner match these filters." if filters_on
                                   else "Log a few plays with players and a winner to see win rates."),
                      style="Muted.TLabel").pack(anchor="w", padx=10, pady=4)
        if ranked:
            self._rank_header(inner, ("Player", "Win %", "Wins", "Plays"))
        for i, r in enumerate(ranked):
            self._rank_row(inner, i, (r["name"], f"{round(r['rate'] * 100)}%", str(r["wins"]),
                                      str(r["plays"])), r["rate"])
        pending = len(records) - len(ranked)
        ttk.Label(inner, style="Muted.TLabel", wraplength=560, justify="left",
                  text=("Counts plays with a recorded winner; co-op “All” results are left out. "
                        + ("Filters are on, so every player with a counted play is shown." if filters_on
                           else f"A player needs at least {play_stats.MIN_RANKED_PLAYS} such plays to be ranked"
                                + (f" ({pending} not yet)." if pending else ".")))
                  ).pack(anchor="w", padx=10, pady=(2, 0))

        # ── Plays by month ───────────────────────────────────────────────
        section("Plays by month")
        months = play_stats.plays_by_month(stat_plays)
        peak = max([m["count"] for m in months] + [1])
        for m in months:
            row = tk.Frame(inner, bg=C_BG)
            row.pack(fill="x", padx=6, pady=1)
            tk.Label(row, text=m["label"], bg=C_BG, width=10, anchor="w",
                     font=("Segoe UI", 10), foreground=C_INK_600).pack(side="left", padx=(8, 8))
            bar_bg = tk.Frame(row, bg=C_LINE_200, height=8, width=300)
            bar_bg.pack(side="left")
            bar_bg.pack_propagate(False)
            tk.Frame(bar_bg, bg=C_BLUE_600, width=int(m["count"] / peak * 300), height=8).place(x=0, y=0)
            tk.Label(row, text=str(m["count"]), bg=C_BG, width=4, anchor="e",
                     font=("Segoe UI", 10, "bold")).pack(side="left", padx=(8, 0))

        self.after_idle(lambda: self._stats_canvas.yview_moveto(scroll))

    def _make_ribbon_photo(self, rank: int, size: int = 56) -> ImageTk.PhotoImage:
        """Render a gold / silver / bronze medal on a blue ribbon for rank 0/1/2.

        The image is a square of *size* x *size* pixels: two ribbon bands crossing into a V
        across the top, and a round medal (rim, gradient face, thin inner ring) carrying
        the place number. Drawn at 4x and scaled down for smooth edges.
        """
        MEDALS = {
            0: ((255, 233, 163), (227, 167, 0),   (176, 122, 0),  (92, 61, 0)),    # gold
            1: ((247, 249, 251), (170, 181, 192), (107, 119, 133), (47, 58, 70)),   # silver
            2: ((243, 185, 138), (184, 105, 43),  (122, 69, 25),  (74, 40, 8)),     # bronze
        }
        top, bottom, rim, ink = MEDALS[rank]
        RIBBON_L, RIBBON_R = (19, 102, 201), (11, 63, 128)

        S = 4
        w = size * S
        img = Image.new("RGBA", (w, w), (0, 0, 0, 0))
        draw = ImageDraw.Draw(img)

        # Ribbon: two bands crossing into a V above the medal
        draw.polygon([(0.15 * w, 0), (0.40 * w, 0), (0.64 * w, 0.58 * w), (0.39 * w, 0.58 * w)], fill=RIBBON_L)
        draw.polygon([(0.60 * w, 0), (0.85 * w, 0), (0.61 * w, 0.58 * w), (0.36 * w, 0.58 * w)], fill=RIBBON_R)

        cx, cy = w * 0.5, w * 0.67
        r_out, r_face = w * 0.31, w * 0.275
        draw.ellipse([(cx - r_out, cy - r_out), (cx + r_out, cy + r_out)], fill=rim)

        # Face: vertical gradient clipped to a circle
        face = Image.new("RGBA", (w, w), (0, 0, 0, 0))
        fdraw = ImageDraw.Draw(face)
        y0, y1 = int(cy - r_face), int(cy + r_face)
        for y in range(y0, y1 + 1):
            t = (y - y0) / max(1, y1 - y0)
            col = tuple(int(top[i] + (bottom[i] - top[i]) * t) for i in range(3))
            fdraw.line([(0, y), (w, y)], fill=col + (255,))
        mask = Image.new("L", (w, w), 0)
        ImageDraw.Draw(mask).ellipse([(cx - r_face, cy - r_face), (cx + r_face, cy + r_face)], fill=255)
        img.paste(face, (0, 0), mask)

        r_ring = w * 0.235
        draw.ellipse([(cx - r_ring, cy - r_ring), (cx + r_ring, cy + r_ring)], outline=rim + (140,), width=max(1, S // 2))

        label = str(rank + 1)
        font_sz = max(8, int(w * 0.36))
        font = None
        for name in ("arialbd.ttf", "/System/Library/Fonts/Supplemental/Arial Bold.ttf",   # Mac
                     "arial.ttf", "DejaVuSans-Bold.ttf"):
            try:
                font = ImageFont.truetype(name, font_sz)
                break
            except Exception:
                pass
        if font is None:
            font = ImageFont.load_default()
        bbox = draw.textbbox((0, 0), label, font=font)
        draw.text((cx - (bbox[0] + bbox[2]) / 2, cy - (bbox[1] + bbox[3]) / 2), label, fill=ink, font=font)

        img = img.resize((size, size), Image.LANCZOS)
        return ImageTk.PhotoImage(img)

    def _refresh_leaderboard(self) -> None:
        for w in self._lb_inner.winfo_children():
            w.destroy()
        self._lb_canvas.yview_moveto(0)

        with db.connect() as c:
            plays = db.list_plays(c)
        rows = play_stats.leaderboard(plays)
        shared = [p for p in plays if play_stats.is_coop_win(p["winner"])]

        if not rows:
            ttk.Label(self._lb_inner, text="No wins recorded yet.",
                      foreground=C_INK_500).pack(padx=20, pady=20)
        else:
            self._rank_header(self._lb_inner, ("Player", "Wins", "Plays", "Win %", "Last win"))
            for i, r in enumerate(rows):
                self._rank_row(self._lb_inner, i, (r["name"], str(r["wins"]), str(r["plays"]),
                                                   f"{round(r['rate'] * 100)}%", fmt_date(r["last_win"])),
                               r["wins"] / rows[0]["wins"])
        if shared:
            last = max((p["played_at"] or "")[:10] for p in shared)
            ttk.Label(self._lb_inner, style="Muted.TLabel",
                      text=f"Co-op wins (everyone won): {len(shared)}  ·  last {fmt_date(last)}"
                      ).pack(anchor="w", padx=14, pady=(10, 4))

    def refresh_plays(self) -> None:
        self.plays_tree.delete(*self.plays_tree.get_children())
        self._tv_rawdata[id(self.plays_tree)] = {}

        # Same filters as the Stats view (search, game, friend, when).
        with db.connect() as c:
            all_plays = db.list_plays(c)
            flt = self._play_filters(all_plays)
            game_id = flt.game_id
            rows = play_stats.filter_plays(all_plays, flt)
            summary = db.play_summary(c, game_id) if game_id is not None else None

        if summary is None or not self._plays_pane.winfo_ismapped():
            self.plays_summary_var.set("")
            self._plays_summary_lbl.pack_forget()
        else:
            self.plays_summary_var.set(play_summary_text(*summary))
            if not self._plays_summary_lbl.winfo_ismapped():
                self._plays_summary_lbl.pack(anchor="w", pady=(0, self.SP["sm"]),
                                             before=self._plays_pane)

        for r in rows:
            dur =f"{r['duration_minutes']} min" if r["duration_minutes"] else ""
            iid = str(r["id"])
            self.plays_tree.insert(
                "", "end",
                iid=iid,
                values=(
                    r["game_name"],
                    fmt_date(r["played_at"]),
                    r["player_names"] or "",
                    r["winner"] or "",
                    dur,
                    r["scores"] or "",
                    r["notes"] or "",
                ),
            )
            # Sort "Date" by its real ISO value (the displayed text is US-format).
            self._tv_rawdata[id(self.plays_tree)][iid] = {"date": r["played_at"] or ""}
        self._reapply_sort(self.plays_tree, self._plays_headings)

        # Keep leaderboard in sync if it's currently visible
        if getattr(self, "_lb_showing", False):
            self._refresh_leaderboard()
        if getattr(self, "_stats_showing", False):
            self._refresh_stats()

    def on_log_play(self, game, *, play=None, on_saved=None, duplicate: bool = False) -> None:
        """Open the Log Play dialog.

        game     — pre-select this game in the dropdown (or None for first game).
        play     — if given (a plays DB row), pre-fill all fields for editing.
        on_saved — called after the play is saved, for a window that shows play details.
        duplicate — with `play`, pre-fill from it but save a NEW play dated today (a rematch).
        """
        with db.connect() as c:
            all_games = db.list_games(c, owned_only=False)
            all_users = db.list_users(c)
            all_groups = db.list_friend_groups(c)
        if not all_games:
            messagebox.showinfo("No games", "Import your collection first.")
            return
        member_names = [f"{u['first_name']} {u['last_name']}".strip() for u in all_users]
        name_by_id = {u["id"]: f"{u['first_name']} {u['last_name']}".strip() for u in all_users}

        prefill = play is not None
        editing = prefill and not duplicate

        dialog = tk.Toplevel(self)
        dialog.title("Edit Play" if editing else "Log a Play (copy)" if duplicate else "Log a Play")
        dialog.transient(self)
        dialog.resizable(False, False)
        dialog.configure(bg=C_BG)

        pad = {"padx": 12, "pady": 4, "sticky": "w"}

        ttk.Label(dialog, text="Game:", font=("Segoe UI", 9, "bold")).grid(row=0, column=0, **pad)
        game_names = [g["name"] for g in all_games]
        game_id_map = {g["name"]: g["bgg_id"] for g in all_games}
        if prefill:
            initial = next((g["name"] for g in all_games if g["bgg_id"] == play["game_id"]),
                           game_names[0] if game_names else "")
        else:
            # Logging a play from a specific game's card pre-fills that game; opening it
            # generically (the Plays tab's "Log Play…" button with no filter) starts empty
            # rather than defaulting to whatever game happens to sort first.
            initial = game["name"] if game else ""
        game_var = tk.StringVar(value=initial)
        game_cb = _AutocompleteEntry(dialog, game_names, textvariable=game_var, width=30)
        game_cb.grid(row=0, column=1, sticky="w", padx=(12, 4), pady=4)

        def _find_on_bgg() -> None:
            """Search BGG for the typed/selected name, add result to DB, update list."""
            q = game_var.get().strip() or ""
            q = tk.simpledialog.askstring(
                "Search BGG", "Game name to search on BGG:", initialvalue=q, parent=dialog)
            if not q:
                return
            tok = bgg.BGG_APP_TOKEN
            try:
                sections = bgg.search_games_grouped(q, token=tok)
            except Exception as exc:
                messagebox.showerror("BGG search failed", str(exc), parent=dialog)
                return
            results: list = []          # numbered results, in section order
            lines: list = []
            for title, rows in sections:
                lines.append(f"\n{title.upper()}")
                for r in rows:
                    if len(results) >= 20:
                        break
                    results.append(r)
                    lines.append(f"{len(results)}. " + (f"{r[1]} ({r[2]})" if r[2] else r[1]))
            if not results:
                messagebox.showinfo("No results", f"No BGG results for '{q}'.", parent=dialog)
                return
            # Let user pick from results (Main games, then Expansions, then Promos)
            picked = tk.simpledialog.askinteger(
                "Pick a result",
                "\n".join(lines).strip() + "\n\nEnter number:",
                minvalue=1, maxvalue=len(results), parent=dialog,
            )
            if not picked:
                return
            bgg_id, name, year = results[picked - 1]
            # Fetch full details and add with own=0 (play-log only)
            try:
                detail_list = bgg.fetch_things([bgg_id], token=tok)
                d = detail_list[0] if detail_list else None
            except Exception:
                d = None
            with db.connect() as c:
                db.upsert_game(c, {
                    "bgg_id": bgg_id, "name": name, "year": year,
                    "image_url": d.image_url if d else None,
                    "thumbnail_url": d.thumbnail_url if d else None,
                    "image_path": None,
                    "min_players": d.min_players if d else None,
                    "max_players": d.max_players if d else None,
                    "min_playtime": d.min_playtime if d else None,
                    "max_playtime": d.max_playtime if d else None,
                    "playing_time": d.playing_time if d else None,
                    "min_age": d.min_age if d else None,
                    "weight": d.weight if d else None,
                    "avg_rating": d.avg_rating if d else None,
                    "my_rating": None, "description": d.description if d else None,
                    "categories": ", ".join(d.categories) if d and d.categories else None,
                    "mechanics":  ", ".join(d.mechanics)  if d and d.mechanics  else None,
                    "designers":  ", ".join(d.designers)  if d and d.designers  else None,
                    "publishers": ", ".join(d.publishers) if d and d.publishers else None,
                    "best_players": d.best_players if d else None,
                    "my_comment": None, "own": 0, "last_synced": db.now_iso(),
                    "is_expansion": int(d.is_expansion) if d else 0,
                    "is_cooperative": bgg.derive_cooperative(d.mechanics) if d else None,
                    "base_game_id": d.base_game_id if d else None,
                    "base_game_name": d.base_game_name if d else None,
                })
            # Refresh game list in combobox
            game_id_map[name] = bgg_id
            if name not in game_names:
                game_names.append(name)
                game_cb.set_suggestions(sorted(game_names, key=db.name_sort_key))
            game_var.set(name)

        ttk.Button(dialog, text="Find on BGG…", command=_find_on_bgg).grid(
            row=0, column=2, padx=(0, 12), pady=4, sticky="w")

        ttk.Label(dialog, text="Date played:", font=("Segoe UI", 9, "bold")).grid(row=1, column=0, **pad)
        date_val = play["played_at"][:10] if editing else datetime.now().strftime("%Y-%m-%d")
        date_var = tk.StringVar(value=date_val)
        _date_entry(dialog, date_var, width=14).grid(row=1, column=1, sticky="w", padx=12, pady=4)

        ttk.Label(dialog, text="Players (comma-separated):", font=("Segoe UI", 9, "bold")).grid(row=2, column=0, **pad)
        players_var = tk.StringVar(value=play["player_names"] or "" if prefill else "")
        _AutocompleteEntry(dialog, member_names, textvariable=players_var, multi=True,
                           width=36).grid(row=2, column=1, **pad)

        # Groups of friends ("Tuesday crew"): one pick adds everyone in the group who isn't already listed.
        group_choices = [(g["name"], [name_by_id[i] for i in g["user_ids"] if i in name_by_id])
                         for g in all_groups]
        group_choices = [(n, m) for n, m in group_choices if m]
        if group_choices:
            def _add_group(members: list[str]) -> None:
                listed = [p.strip() for p in players_var.get().split(",") if p.strip()]
                have = {p.casefold() for p in listed}
                listed += [m for m in members if m.casefold() not in have]
                players_var.set(", ".join(listed))

            group_btn = ttk.Menubutton(dialog, text="Add a group")
            group_menu = tk.Menu(group_btn, tearoff=0)
            for gname, gmembers in group_choices:
                group_menu.add_command(label=f"{gname}  ({len(gmembers)})",
                                       command=lambda m=gmembers: _add_group(m))
            group_btn["menu"] = group_menu
            group_btn.grid(row=2, column=2, padx=(0, 12), pady=4, sticky="w")

        ttk.Label(dialog, text="Winner:", font=("Segoe UI", 9, "bold")).grid(row=3, column=0, **pad)
        winner_var = tk.StringVar(value=play["winner"] or "" if prefill else "")
        _AutocompleteEntry(dialog, ["All", "None"] + member_names,
                           textvariable=winner_var,
                           width=36).grid(row=3, column=1, **pad)

        ttk.Label(dialog, text="Duration (minutes):", font=("Segoe UI", 9, "bold")).grid(row=4, column=0, **pad)
        dur_val = str(play["duration_minutes"]) if prefill and play["duration_minutes"] else ""
        dur_var = tk.StringVar(value=dur_val)
        ttk.Entry(dialog, textvariable=dur_var, width=8).grid(row=4, column=1, sticky="w", padx=12, pady=4)

        ttk.Label(dialog, text="Scores:", font=("Segoe UI", 9, "bold")).grid(row=5, column=0, **pad)
        scores_val = play["scores"] or "" if prefill else ""
        scores_var = tk.StringVar(value=scores_val)
        scores_entry = ttk.Entry(dialog, textvariable=scores_var, width=36)
        scores_entry.grid(row=5, column=1, **pad)
        ttk.Label(dialog, text='e.g. "Alice: 45, Bob: 37" — highest score auto-sets winner',
                  foreground=C_INK_500, font=("Segoe UI", 8),
                  ).grid(row=6, column=1, sticky="w", padx=12, pady=(0, 2))

        def _auto_winner_from_scores(*_) -> None:
            """Parse scores field and fill winner with the highest scorer."""
            raw = scores_var.get()
            if not raw.strip():
                return
            best_name, best_score = "", None
            for part in raw.split(","):
                part = part.strip()
                if ":" in part:
                    name, _, val = part.partition(":")
                    try:
                        score = float(val.strip())
                        if best_score is None or score > best_score:
                            best_score, best_name = score, name.strip()
                    except ValueError:
                        pass
            if best_name:
                winner_var.set(best_name)
        scores_var.trace_add("write", _auto_winner_from_scores)

        ttk.Label(dialog, text="Notes (optional):", font=("Segoe UI", 9, "bold")).grid(row=7, column=0, **pad)
        notes_var = tk.StringVar(value=play["notes"] or "" if prefill else "")
        ttk.Entry(dialog, textvariable=notes_var, width=36).grid(row=7, column=1, **pad)

        # ── optional BGG play sync ────────────────────────────────────────────
        # Only shown for new plays (not edits) when sync is enabled in Settings.
        bgg_username = self.settings.get("bgg_username", "").strip()
        bgg_post_var = tk.BooleanVar(value=False)
        bgg_pw_var   = tk.StringVar()
        _bgg_pw_label: Optional[ttk.Label] = None
        _bgg_pw_entry: Optional[ttk.Entry] = None

        if not editing and bgg_username and self.settings.get("bgg_sync_plays"):
            ttk.Separator(dialog, orient="horizontal").grid(
                row=8, column=0, columnspan=2, sticky="ew", padx=12, pady=(8, 2))

            ttk.Checkbutton(
                dialog,
                text=f"Also post this play to BGG  ({bgg_username})",
                variable=bgg_post_var,
            ).grid(row=9, column=0, columnspan=2, sticky="w", padx=12, pady=(0, 2))

            _bgg_pw_label = ttk.Label(dialog, text="BGG password:")
            _bgg_pw_label.grid(row=10, column=0, **pad)
            _bgg_pw_entry = ttk.Entry(dialog, textvariable=bgg_pw_var, show="●", width=26)
            _bgg_pw_entry.grid(row=10, column=1, **pad)
            # Start hidden; reveal when checkbox is ticked
            _bgg_pw_label.grid_remove()
            _bgg_pw_entry.grid_remove()

            def _toggle_pw_row(*_) -> None:
                if bgg_post_var.get():
                    _bgg_pw_label.grid()
                    _bgg_pw_entry.grid()
                    _bgg_pw_entry.focus_set()
                else:
                    _bgg_pw_label.grid_remove()
                    _bgg_pw_entry.grid_remove()

            bgg_post_var.trace_add("write", _toggle_pw_row)
            btn_row_idx = 11
        else:
            btn_row_idx = 8

        def save_play() -> None:
            gid = game_id_map.get(game_var.get())
            if not gid:
                messagebox.showerror("Error", "Select a game.")
                return
            played = date_var.get().strip()
            if not played:
                messagebox.showerror("Error", "Enter a date.")
                return
            players = players_var.get().strip()
            notes   = notes_var.get().strip()
            scores  = scores_var.get().strip() or None
            try:
                dur = int(dur_var.get().strip()) if dur_var.get().strip() else None
            except ValueError:
                dur = None
            with db.connect() as c:
                if editing:
                    db.update_play(c, play["id"], gid, played,
                                   players,
                                   winner_var.get().strip(),
                                   notes,
                                   duration_minutes=dur,
                                   scores=scores)
                else:
                    db.log_play(c, gid, played,
                                players,
                                winner_var.get().strip(),
                                notes,
                                duration_minutes=dur,
                                scores=scores)
            # Capture BGG fields before destroying the dialog
            post_to_bgg = bgg_post_var.get()
            bgg_pw      = bgg_pw_var.get()
            dialog.destroy()
            self.refresh_plays()
            self.refresh_games(preserve_scroll=True)   # update play-count badges
            self.refresh_dashboard()
            self.refresh_members()   # players typed here may have been auto-added as members
            action = "Updated" if editing else "Logged"
            self.status(f"{action} play for {game_var.get()}.")
            if on_saved:
                on_saved()
            # Optionally sync to BGG — password is used once and never stored
            if not editing and post_to_bgg and bgg_username:
                if bgg_pw:
                    threading.Thread(
                        target=self._sync_play_to_bgg_bg,
                        args=(bgg_username, bgg_pw, gid, played, players, notes),
                        daemon=True,
                    ).start()
                else:
                    self.status("BGG sync skipped — no password entered.")

        btn_frame = ttk.Frame(dialog)
        btn_frame.grid(row=btn_row_idx, column=0, columnspan=2, pady=(8, 12), padx=12, sticky="e")
        ttk.Button(btn_frame, text="Cancel", command=dialog.destroy).pack(side="left", padx=(0, 6))
        ttk.Button(btn_frame, text="Save Changes" if editing else "Save Play",
                   command=save_play).pack(side="left")

        dialog.bind("<Escape>", lambda *_: dialog.destroy())
        dialog.grab_set()

    def on_edit_play(self) -> None:
        """Edit the currently selected play log entry."""
        sel = self.plays_tree.selection()
        if not sel:
            return
        play_id = int(sel[0])
        with db.connect() as c:
            play = db.get_play(c, play_id)
        if play:
            self.on_log_play(None, play=play)

    def on_duplicate_play(self) -> None:
        """Log a new play pre-filled from the selected one (same game, players, winner, length,
        scores and notes, dated today), for a rematch."""
        sel = self.plays_tree.selection()
        if not sel:
            return
        with db.connect() as c:
            play = db.get_play(c, int(sel[0]))
        if play:
            self.on_log_play(None, play=play, duplicate=True)

    def on_delete_play(self) -> None:
        sel = self.plays_tree.selection()
        if not sel:
            return
        if not messagebox.askyesno("Delete play", "Delete this play log entry?"):
            return
        with db.connect() as c:
            db.delete_play(c, int(sel[0]))
        self.refresh_plays()
        self.refresh_games()
        self.refresh_dashboard()

    # ---------- details ----------

    def on_compare_side_by_side(self) -> None:
        """Two collections next to each other: only in the first, in both, only in the second
        (the phone app's Compare screen). Double-click a game to open its details."""
        with db.connect() as c:
            cols = [r for r in db.list_collections(c) if r["game_count"]]
        if len(cols) < 2:
            messagebox.showinfo("Compare collections",
                                "Add or sync at least two collections to compare them.")
            return
        names = [r["name"] for r in cols]
        ids = {r["name"]: r["id"] for r in cols}
        win = tk.Toplevel(self)
        win.title("Compare Collections")
        win.transient(self)
        win.configure(bg=C_BG)
        win.geometry("980x560")
        top = ttk.Frame(win)
        top.pack(fill="x", padx=16, pady=(14, 8))
        a_var, b_var = tk.StringVar(value=names[0]), tk.StringVar(value=names[1])
        ttk.Label(top, text="Compare").pack(side="left")
        a_cb = ttk.Combobox(top, textvariable=a_var, values=names, state="readonly", width=26)
        a_cb.pack(side="left", padx=6)
        ttk.Label(top, text="with").pack(side="left")
        b_cb = ttk.Combobox(top, textvariable=b_var, values=names, state="readonly", width=26)
        b_cb.pack(side="left", padx=6)
        grid = ttk.Frame(win)
        grid.pack(fill="both", expand=True, padx=16, pady=(0, 8))
        cols_ui = []
        for i in range(3):
            grid.columnconfigure(i, weight=1, uniform="cmp")
            f = ttk.Frame(grid)
            f.grid(row=0, column=i, sticky="nsew", padx=(0 if i == 0 else 6, 0))
            hdr = ttk.Label(f, font=self.FONTS["body_strong"])
            hdr.pack(anchor="w", pady=(0, 4))
            lb = tk.Listbox(f, activestyle="dotbox", exportselection=False)
            sb = ttk.Scrollbar(f, orient="vertical", command=lb.yview)
            lb.configure(yscrollcommand=sb.set)
            sb.pack(side="right", fill="y")
            lb.pack(side="left", fill="both", expand=True)
            cols_ui.append((hdr, lb))
        grid.rowconfigure(0, weight=1)
        shown: dict = {}
        last = {"a": a_var.get(), "b": b_var.get()}

        def _refresh(*_):
            # Never compare a collection with itself: picking the other side's swaps them.
            if a_var.get() == b_var.get():
                if last["a"] != a_var.get():
                    b_var.set(last["a"])
                else:
                    a_var.set(last["b"])
            last["a"], last["b"] = a_var.get(), b_var.get()
            with db.connect() as c:
                res = db.compare_collections(c, ids[a_var.get()], ids[b_var.get()])
            titles = [f"Only in {a_var.get()}", "In both", f"Only in {b_var.get()}"]
            for (hdr, lb), key, title in zip(cols_ui, ("a", "both", "b"), titles):
                rows = res[key]
                hdr.configure(text=f"{title} ({len(rows)})")
                lb.delete(0, "end")
                for g in rows:
                    lb.insert("end", g["name"])
                shown[lb] = rows

        def _open(event):
            lb = event.widget
            sel = lb.curselection()
            if sel:
                self.show_details(shown[lb][sel[0]])

        for _, lb in cols_ui:
            lb.bind("<Double-Button-1>", _open)
            lb.bind("<Return>", _open)
        a_cb.bind("<<ComboboxSelected>>", _refresh)
        b_cb.bind("<<ComboboxSelected>>", _refresh)
        ttk.Button(win, text="Close", command=win.destroy).pack(anchor="e", padx=16, pady=(0, 14))
        win.bind("<Escape>", lambda *_: win.destroy())
        _refresh()

    def show_details(self, game) -> None:
        win = tk.Toplevel(self)
        win.title(game["name"])
        win.geometry("820x700")
        win.minsize(560, 480)
        win.transient(self)
        win.configure(bg=C_BG)

        # ── fixed bottom section — always visible regardless of scroll position ─
        bottom = ttk.Frame(win)
        bottom.pack(side="bottom", fill="x")

        toggles = ttk.Frame(bottom, padding=(10, 6))
        toggles.pack(fill="x")

        insert_var = tk.BooleanVar(value=bool(game["has_insert"]))
        def on_insert_toggle() -> None:
            with db.connect() as c:
                db.set_insert(c, game["bgg_id"], insert_var.get())
            self._refresh_after_game_change([game["bgg_id"]])
        ttk.Checkbutton(
            toggles, text="📦 Has 3D printed insert",
            variable=insert_var, command=on_insert_toggle,
        ).pack(side="left")

        # "Not played yet" — only offered for an owned game with no logged plays
        # (logging a play clears the mark automatically).
        with db.connect() as c:
            _fresh = db.get_game(c, game["bgg_id"])
            _can_unplayed = db.unplayed_eligible(c, game["bgg_id"])
        unplayed_var = tk.BooleanVar(value=bool(_fresh and _fresh["is_unplayed"]))
        if _can_unplayed:
            def on_unplayed_toggle() -> None:
                with db.connect() as c:
                    db.set_unplayed(c, [game["bgg_id"]], unplayed_var.get())
                self._refresh_after_game_change([game["bgg_id"]])
                _sync_unplayed_banner()
            ttk.Checkbutton(
                toggles, text="Not played yet",
                variable=unplayed_var, command=on_unplayed_toggle,
            ).pack(side="left", padx=(20, 0))

        fav_var = tk.BooleanVar(value=bool(game["is_favorite"]))
        def on_fav_toggle() -> None:
            with db.connect() as c:
                db.set_favorite(c, game["bgg_id"], fav_var.get())
            self._refresh_after_game_change([game["bgg_id"]])
        ttk.Checkbutton(
            toggles, text="★ Favorite",
            variable=fav_var, command=on_fav_toggle,
        ).pack(side="left", padx=(20, 0))

        tk.Frame(bottom, bg=C_PALE, height=1).pack(fill="x")
        action_row = ttk.Frame(bottom, padding=(8, 6))
        action_row.pack(fill="x")
        def reopen_details() -> None:
            """Redraw this window after a play is logged: the play line and 'Not played yet' change."""
            if not win.winfo_exists():
                return
            with db.connect() as c:
                fresh = db.get_game(c, game["bgg_id"])
            win.destroy()
            if fresh:
                self.show_details(fresh)

        ttk.Button(action_row, text="Log Play",
                   command=lambda: self.on_log_play(game, on_saved=reopen_details)
                   ).pack(side="left", padx=(2, 4))
        ttk.Button(action_row, text="Set Image…",
                   command=lambda: self.on_set_image(game, refresh_callback=win.destroy)
                   ).pack(side="left")
        ttk.Button(action_row, text="Close",
                   command=win.destroy).pack(side="right", padx=(0, 2))

        # ── scrollable content area ────────────────────────────────────────────
        canvas = tk.Canvas(win, highlightthickness=0, bg=C_BG)
        vsb = ttk.Scrollbar(win, orient="vertical", command=canvas.yview)
        canvas.configure(yscrollcommand=vsb.set)

        content = ttk.Frame(canvas, padding=10)
        cw_id = canvas.create_window((0, 0), window=content, anchor="nw")

        def _on_content_configure(e):
            canvas.configure(scrollregion=canvas.bbox("all"))
        content.bind("<Configure>", _on_content_configure)

        def _on_canvas_configure(e):
            canvas.itemconfigure(cw_id, width=e.width)
        canvas.bind("<Configure>", _on_canvas_configure)

        def _on_mousewheel(e):
            if win.winfo_exists():
                canvas.yview_scroll(int(-e.delta / 120), "units")
        canvas.bind("<MouseWheel>", _on_mousewheel)
        content.bind("<MouseWheel>", _on_mousewheel)

        vsb.pack(side="right", fill="y")
        canvas.pack(side="left", fill="both", expand=True)

        # ── image + title row ─────────────────────────────────────────────────
        top = ttk.Frame(content)
        top.pack(fill="x", pady=(0, 6))

        if game["image_path"] and Path(game["image_path"]).exists():
            try:
                img = Image.open(game["image_path"])
                img.thumbnail((200, 200))
                tk_img = ImageTk.PhotoImage(img)
                lbl = ttk.Label(top, image=tk_img)
                lbl.image = tk_img
                lbl.pack(side="left", padx=(0, 14), anchor="n")
            except (OSError, ValueError):
                pass

        info = ttk.Frame(top)
        info.pack(side="left", fill="both", expand=True)
        name_lbl = ttk.Label(info, text=game["name"], font=("Segoe UI", 13, "bold"))
        name_lbl.pack(anchor="w")
        if game["is_expansion"]:
            tk.Label(info, text="Expansion", bg=C_BLUE_050, fg=C_BLUE_800,
                     font=("Segoe UI", 8), padx=6, pady=2).pack(anchor="w", pady=(2, 0))
        # Themed "not played yet" banner (white on the theme's card colour).
        unplayed_banner = tk.Label(
            info, text="Not played yet — Log a play to clear",
            bg=C_CARDS[1], fg="#FFFFFF", font=("Segoe UI", 9, "bold"),
            padx=8, pady=3, anchor="w")
        def _sync_unplayed_banner() -> None:
            if unplayed_var.get() and _fresh is not None and _fresh["own"] == 1:
                unplayed_banner.pack(anchor="w", pady=(4, 0), after=name_lbl)
            else:
                unplayed_banner.pack_forget()
        _sync_unplayed_banner()
        if game["year"]:
            ttk.Label(info, text=f"Published {game['year']}", foreground=C_INK_600).pack(anchor="w")
        with db.connect() as c:
            _ps = db.play_summary(c, game["bgg_id"])
        ttk.Label(info, text=play_summary_text(*_ps, compact=True),
                  font=("Segoe UI", 9, "bold"), foreground=C_INK_600).pack(anchor="w")

        detail_rows: list[tuple[str, str]] = []
        detail_rows.append(("Players",     fmt_players(game["min_players"], game["max_players"])))
        detail_rows.append(("Playing time", fmt_time(game["min_playtime"], game["max_playtime"], game["playing_time"])))
        if game["min_age"]:
            detail_rows.append(("Min age",    f"{game['min_age']}+"))
        if game["best_players"]:
            detail_rows.append(("Best at",    f"{game['best_players']} players"))
        if game["weight"]:
            detail_rows.append(("Complexity", f"{game['weight']:.2f} / 5"))
        if game["is_cooperative"] == 1:
            detail_rows.append(("Type", "🤝 Cooperative"))
        elif game["is_cooperative"] == 0:
            detail_rows.append(("Type", "⚔️ Competitive"))
        if game["avg_rating"]:
            detail_rows.append(("BGG rating", f"{game['avg_rating']:.2f}"))
        if game["my_rating"]:
            detail_rows.append(("My rating",  f"{game['my_rating']:.1f}"))
        if game["categories"]:
            detail_rows.append(("Categories", game["categories"]))
        if game["mechanics"]:
            detail_rows.append(("Mechanics",  game["mechanics"]))
        if game["designers"]:
            detail_rows.append(("Designers",  game["designers"]))
        if game["publishers"]:
            detail_rows.append(("Publishers", game["publishers"]))
        if game["base_game_id"]:
            detail_rows.append(("Expansion for", game["base_game_name"] or f"#{game['base_game_id']}"))
        if game["bgg_status"] and game["bgg_status"] != "own":
            detail_rows.append(("Collection", bgg.STATUS_LABELS.get(game["bgg_status"], game["bgg_status"])))

        with db.connect() as c:
            _owners = db.game_owner_labels(c).get(game["bgg_id"])
        if _owners:
            detail_rows.append(("Owned by", ", ".join(_owners)))

        base_game_row = None
        if game["base_game_id"]:
            with db.connect() as c:
                base_game_row = db.get_game(c, game["base_game_id"])

        grid = ttk.Frame(info)
        grid.pack(anchor="w", pady=(8, 0), fill="x")
        for i, (k, v) in enumerate(detail_rows):
            ttk.Label(grid, text=f"{k}:", font=("Segoe UI", 9, "bold")).grid(
                row=i, column=0, sticky="nw", padx=(0, 8))
            if k == "Expansion for" and base_game_row is not None:
                link = tk.Label(grid, text=f"{v}  →", fg=C_BLUE_700, cursor="hand2",
                                 wraplength=320, justify="left", bg=C_BG)
                link.grid(row=i, column=1, sticky="w")
                link.bind("<Button-1>", lambda e, bg_row=base_game_row: self.show_details(bg_row))
            elif k == "Collection" and game["bgg_status"] in bgg.STATUS_COLORS:
                # Colored to match the badges elsewhere, instead of plain text.
                _sc = bgg.STATUS_COLORS[game["bgg_status"]]
                tk.Label(grid, text=v, bg=_sc["bg"], fg=_sc["text"],
                         font=("Segoe UI", 9, "bold"), padx=6, pady=1
                         ).grid(row=i, column=1, sticky="w")
            else:
                ttk.Label(grid, text=v, wraplength=320, justify="left").grid(
                    row=i, column=1, sticky="w")

        if game["tags"]:
            ttk.Label(content, text="Tags:",
                      font=("Segoe UI", 9, "bold"), padding=(0, 6, 0, 0)).pack(anchor="w")
            tag_row = tk.Frame(content, bg=C_BG)
            tag_row.pack(anchor="w", pady=(2, 4))
            for tag in [t.strip() for t in game["tags"].split(",") if t.strip()]:
                tk.Label(tag_row, text=tag, bg=C_BLUE_050, fg=C_BLUE_700,
                         font=("Segoe UI", 8), padx=6, pady=2, relief="flat",
                         ).pack(side="left", padx=(0, 4))

        if game["my_comment"]:
            ttk.Label(content, text="Your note:",
                      font=("Segoe UI", 9, "bold"), padding=(0, 6, 0, 0)).pack(anchor="w")
            ttk.Label(content, text=game["my_comment"],
                      wraplength=600, justify="left").pack(anchor="w")

        with db.connect() as c:
            owned_expansions = db.list_expansions_of(c, game["bgg_id"])
        if owned_expansions:
            ttk.Label(content, text="Expansions you own:",
                      font=("Segoe UI", 9, "bold"), padding=(0, 6, 0, 0)).pack(anchor="w")
            for exp in owned_expansions:
                link = tk.Label(content, text=f"• {exp['name']}", fg=C_BLUE_700,
                                 cursor="hand2", bg=C_BG)
                link.pack(anchor="w")
                link.bind("<Button-1>", lambda e, exp_row=exp: self.show_details(exp_row))

        # ── play statistics ────────────────────────────────────────────────────
        with db.connect() as c:
            play_stats = db.game_play_stats(c, game["bgg_id"])

        if play_stats["count"] > 0:
            ttk.Separator(content, orient="horizontal").pack(fill="x", pady=(10, 6))
            ttk.Label(content, text="Play Statistics",
                      font=("Segoe UI", 10, "bold")).pack(anchor="w")
            stats_grid = ttk.Frame(content)
            stats_grid.pack(anchor="w", pady=(4, 0))

            stat_items = [
                ("Times played",  str(play_stats["count"])),
                ("Last played",   fmt_date(play_stats["last_played"])),
            ]
            if play_stats["avg_duration"]:
                stat_items.append(("Avg duration", f"{play_stats['avg_duration']} min"))
            for i, (k, v) in enumerate(stat_items):
                ttk.Label(stats_grid, text=f"{k}:", font=("Segoe UI", 9, "bold")).grid(
                    row=i, column=0, sticky="w", padx=(0, 8))
                ttk.Label(stats_grid, text=v).grid(row=i, column=1, sticky="w")

            if play_stats["win_counts"]:
                ttk.Label(content, text="Win counts:",
                          font=("Segoe UI", 9, "bold"), padding=(0, 6, 0, 2)).pack(anchor="w")
                wins_frame = ttk.Frame(content)
                wins_frame.pack(anchor="w")
                sorted_wins = sorted(play_stats["win_counts"].items(), key=lambda x: -x[1])
                for name, count in sorted_wins:
                    ttk.Label(wins_frame,
                              text=f"{'🏆' if count == sorted_wins[0][1] else '  '}  {name}: {count}",
                              font=("Segoe UI", 9)).pack(anchor="w")

        if game["description"]:
            ttk.Label(content, text="Description:",
                      font=("Segoe UI", 9, "bold"), padding=(0, 6, 0, 0)).pack(anchor="w")
            text_box = tk.Text(content, wrap="word", height=10,
                               font=("Segoe UI", 9), relief="flat",
                               bg=C_BG, bd=0)
            text_box.insert("1.0", game["description"])
            text_box.configure(state="disabled")
            text_box.pack(fill="x", pady=(0, 6))

        # canvas/content's own MouseWheel bindings only fire when the pointer is directly over
        # them, not over one of the labels/frames filling the dialog — which is almost always
        # where the pointer actually is. Bind every descendant too, so scrolling works no matter
        # what's under the cursor (same fix as _bind_wheel_recursive uses for the game cards).
        def _bind_wheel_recursive(widget):
            widget.bind("<MouseWheel>", _on_mousewheel, add="+")
            for child in widget.winfo_children():
                _bind_wheel_recursive(child)
        _bind_wheel_recursive(content)

        win.bind("<Escape>", lambda *_: win.destroy())
        win.grab_set()

    # ---------- set image ----------

    def on_set_image(self, game, refresh_callback=None) -> None:
        """Open a dialog to set or replace the cover image for a game.

        Accepts either a URL (e.g. right-click any box art on boardgamegeek.com
        → 'Copy image address') or a local file picked from disk.
        """
        bgg_id = game["bgg_id"]

        dialog = tk.Toplevel(self)
        dialog.title(f"Set Image — {game['name']}")
        dialog.resizable(False, False)
        dialog.transient(self)
        dialog.configure(bg=C_BG)

        # ── URL input ────────────────────────────────────────────────────────
        ttk.Label(dialog, text="Image URL:", padding=(14, 14, 14, 2)).pack(anchor="w")
        url_var = tk.StringVar()
        url_entry = ttk.Entry(dialog, textvariable=url_var, width=52)
        url_entry.pack(padx=14, pady=(0, 2))
        url_entry.focus_set()
        url_entry.bind("<Return>", lambda *_: confirm())

        tk.Label(
            dialog,
            text=(
                "💡  On boardgamegeek.com, right-click the game's box art\n"
                "    and choose 'Copy image address', then paste it above."
            ),
            bg=C_BG, fg=C_INK_600, font=("Segoe UI", 8), justify="left",
        ).pack(anchor="w", padx=14, pady=(0, 8))

        # ── divider ──────────────────────────────────────────────────────────
        div = ttk.Frame(dialog)
        div.pack(fill="x", padx=14, pady=(0, 8))
        ttk.Separator(div, orient="horizontal").pack(side="left", fill="x", expand=True)
        ttk.Label(div, text="  or  ", foreground=C_INK_500).pack(side="left")
        ttk.Separator(div, orient="horizontal").pack(side="left", fill="x", expand=True)

        # ── local file picker ────────────────────────────────────────────────
        ttk.Label(dialog, text="Local image file:", padding=(14, 0, 14, 2)).pack(anchor="w")
        file_row = ttk.Frame(dialog)
        file_row.pack(padx=14, fill="x")
        file_var = tk.StringVar()
        ttk.Entry(file_row, textvariable=file_var, width=40,
                  state="readonly").pack(side="left", fill="x", expand=True)

        def browse() -> None:
            path = filedialog.askopenfilename(
                title="Choose an image",
                filetypes=[
                    ("Image files", "*.jpg *.jpeg *.png *.gif *.webp *.bmp"),
                    ("All files", "*.*"),
                ],
            )
            if path:
                file_var.set(path)
                url_var.set("")   # clear URL if a file is chosen
                confirm()         # apply immediately and close

        ttk.Button(file_row, text="Browse…", command=browse).pack(side="left", padx=(6, 0))

        # ── confirm / cancel ─────────────────────────────────────────────────
        btn_frame = ttk.Frame(dialog)
        btn_frame.pack(padx=14, pady=(12, 14), fill="x")

        def confirm() -> None:
            url   = url_var.get().strip()
            local = file_var.get().strip()

            if not url and not local:
                messagebox.showerror("No image", "Paste a URL or pick a file.", parent=dialog)
                return

            IMAGES_DIR.mkdir(parents=True, exist_ok=True)

            if url:
                ext  = Path(url.split("?", 1)[0]).suffix.lower() or ".jpg"
                dest = IMAGES_DIR / f"{bgg_id}{ext}"
                try:
                    bgg.download_image(url, dest)
                except Exception as exc:
                    messagebox.showerror("Download failed",
                                         f"Could not download image:\n{exc}", parent=dialog)
                    return
            else:
                ext  = Path(local).suffix.lower() or ".jpg"
                dest = IMAGES_DIR / f"{bgg_id}{ext}"
                try:
                    shutil.copy2(local, dest)
                except Exception as exc:
                    messagebox.showerror("Copy failed",
                                         f"Could not copy file:\n{exc}", parent=dialog)
                    return

            # Invalidate cached thumbnail so the new image is loaded
            old_path = game["image_path"] or ""
            self._image_cache.pop(old_path, None)

            with db.connect() as c:
                db.set_image_path(c, bgg_id, str(dest))
                if url:
                    c.execute("UPDATE games SET image_url = ? WHERE bgg_id = ?",
                              (url, bgg_id))

            dialog.destroy()
            self.refresh_games(preserve_scroll=True)
            if refresh_callback:
                refresh_callback()
            self.status(f"Image updated for {game['name']}.")

        ttk.Button(btn_frame, text="Cancel", command=dialog.destroy).pack(side="left")
        ttk.Button(btn_frame, text="Set Image", command=confirm).pack(side="right")
        dialog.bind("<Return>", lambda *_: confirm())
        dialog.bind("<Escape>", lambda *_: dialog.destroy())
        dialog.grab_set()

    # ---------- BGG play history import ----------

    def on_import_bgg_plays(self) -> None:
        """Import play history from the user's BGG profile (skips duplicates)."""
        username = self.settings.get("bgg_username", "").strip()
        if not username:
            messagebox.showerror("Username missing",
                                 "Set your BGG username in Settings first.")
            return
        if not messagebox.askyesno(
            "Import BGG Plays",
            f"Import all plays logged on BGG for '{username}'?\n\n"
            "Plays for games not in your library will be skipped.\n"
            "Duplicate plays (same game + same date) will not be re-imported.",
        ):
            return
        self.status(f"Importing BGG plays for {username}…")
        token = bgg.BGG_APP_TOKEN
        threading.Thread(
            target=self._import_bgg_plays_bg,
            args=(username, token),
            daemon=True,
        ).start()

    def _import_bgg_plays_bg(self, username: str, token: str) -> None:
        try:
            plays = bgg.fetch_plays(username, token=token, on_status=self._post_status)
            if not plays:
                self._post_status("No plays found on BGG.")
                return
            imported = skipped_game = skipped_dup = 0
            with db.connect() as c:
                # Build lookup: set of (game_id, date) already in DB
                existing = {
                    (r["game_id"], r["played_at"][:10])
                    for r in c.execute("SELECT game_id, played_at FROM plays").fetchall()
                }
                # Build set of known bgg_ids in library
                known_ids = {r["bgg_id"] for r in db.list_games(c, owned_only=False)}

                for p in plays:
                    if p["bgg_id"] not in known_ids:
                        skipped_game += 1
                        continue
                    key = (p["bgg_id"], p["played_at"])
                    if key in existing:
                        skipped_dup += 1
                        continue
                    db.log_play(c, p["bgg_id"], p["played_at"],
                                p["player_names"], "", p["notes"])
                    existing.add(key)
                    imported += 1

            self.after(0, self.refresh_plays)
            self.after(0, self.refresh_games)
            self.after(0, self.refresh_dashboard)
            msg = f"BGG plays imported: {imported} new"
            if skipped_dup:
                msg += f", {skipped_dup} already existed"
            if skipped_game:
                msg += f", {skipped_game} skipped (game not in library)"
            self._post_status(msg)
        except Exception as exc:
            self._post_status(f"BGG play import failed: {exc}")

    # ---------- CSV exports ----------

    def on_export_plays_csv(self) -> None:
        """Export the full play log to a CSV file chosen by the user."""
        import csv as _csv
        path = filedialog.asksaveasfilename(
            defaultextension=".csv",
            filetypes=[("CSV files", "*.csv"), ("All files", "*.*")],
            initialfile="plays_export.csv",
            title="Export Plays to CSV",
        )
        if not path:
            return
        with db.connect() as c:
            rows = db.list_plays(c)
        try:
            with open(path, "w", newline="", encoding="utf-8-sig") as f:
                writer = _csv.writer(f)
                writer.writerow(["Game", "Date", "Players", "Winner",
                                 "Duration (min)", "Scores", "Notes"])
                for r in rows:
                    writer.writerow([
                        r["game_name"],
                        r["played_at"][:10],
                        r["player_names"] or "",
                        r["winner"] or "",
                        r["duration_minutes"] or "",
                        r["scores"] or "",
                        r["notes"] or "",
                    ])
            self.status(f"Exported {len(rows)} plays to {Path(path).name}")
        except OSError as e:
            messagebox.showerror("Export failed", str(e))

    def on_export_loans_csv(self) -> None:
        """Export the full loan history to a CSV file chosen by the user."""
        import csv as _csv
        path = filedialog.asksaveasfilename(
            defaultextension=".csv",
            filetypes=[("CSV files", "*.csv"), ("All files", "*.*")],
            initialfile="loans_export.csv",
            title="Export Loan History to CSV",
        )
        if not path:
            return
        with db.connect() as c:
            rows = db.loan_history(c)
        try:
            with open(path, "w", newline="", encoding="utf-8-sig") as f:
                writer = _csv.writer(f)
                writer.writerow(["Game", "Member", "Checked Out", "Due Date",
                                 "Returned", "Notes"])
                for r in rows:
                    writer.writerow([
                        r["game_name"],
                        f"{r['first_name']} {r['last_name']}".strip(),
                        r["checked_out_at"][:10],
                        r["due_date"] or "",
                        r["returned_at"][:10] if r["returned_at"] else "",
                        r["notes"] or "",
                    ])
            self.status(f"Exported {len(rows)} loan records to {Path(path).name}")
        except OSError as e:
            messagebox.showerror("Export failed", str(e))

    # ---------- export / import library ----------

    def on_export_data(self) -> None:
        """Export the entire library (database + images + settings) to a ZIP file."""
        import zipfile as _zf

        default_name = f"BoardGameLibrary-{datetime.now():%Y%m%d-%H%M%S}.zip"
        dest_path = filedialog.asksaveasfilename(
            title="Export Board Game Library",
            defaultextension=".zip",
            filetypes=[("ZIP archive", "*.zip")],
            initialfile=default_name,
        )
        if not dest_path:
            return

        def _bg():
            try:
                imgs = list(IMAGES_DIR.iterdir()) if IMAGES_DIR.exists() else []
                total = len(imgs)
                with _zf.ZipFile(dest_path, "w", _zf.ZIP_DEFLATED) as zf:
                    # Sentinel so we can validate on import
                    zf.writestr("boardgamelibrary.marker", "Board Game Library Backup v1")
                    if DB_PATH.exists():
                        zf.write(DB_PATH, "library.db")
                    if CONFIG_PATH.exists():
                        zf.write(CONFIG_PATH, "settings.json")
                    for i, img in enumerate(imgs):
                        if img.is_file():
                            self._post_status(f"Exporting image {i + 1}/{total}…")
                            zf.write(img, f"images/{img.name}")

                p = dest_path
                self.after(0, lambda: [
                    self.status(f"Exported to {Path(p).name}."),
                    messagebox.showinfo(
                        "Export complete",
                        f"Library exported successfully:\n{p}",
                    ),
                ])
            except Exception as exc:
                e = str(exc)
                self.after(0, lambda: [
                    messagebox.showerror("Export failed", f"Could not export library:\n{e}"),
                    self.status("Export failed."),
                ])

        self.status("Exporting library…")
        threading.Thread(target=_bg, daemon=True).start()

    def on_import_data(self) -> None:
        """Import a library backup, replacing all local data (ZIP) or merging
        in new records (JSON, e.g. from Export for Mobile or the mobile app)."""
        import zipfile as _zf

        src_path = filedialog.askopenfilename(
            title="Import Board Game Library",
            filetypes=[
                ("Board Game Library backup", "*.zip *.json"),
                ("ZIP archive", "*.zip"),
                ("JSON backup", "*.json"),
                ("All files", "*.*"),
            ],
        )
        if not src_path:
            return

        if src_path.lower().endswith(".json"):
            self._import_json_backup(src_path)
            return

        # Validate the ZIP before asking for confirmation
        try:
            with _zf.ZipFile(src_path, "r") as zf:
                if "boardgamelibrary.marker" not in zf.namelist():
                    messagebox.showerror(
                        "Invalid file",
                        "This doesn't appear to be a Board Game Library backup.\n"
                        "Use File → Export Library… to create one.",
                    )
                    return
        except Exception as exc:
            messagebox.showerror("Invalid file", f"Could not open the file:\n{exc}")
            return

        if not messagebox.askyesno(
            "Import Library",
            "This will REPLACE all current data:\n\n"
            "  • Games, members, loans and play history\n"
            "  • Downloaded images\n"
            "  • Settings (username)\n\n"
            "This cannot be undone. Continue?",
            icon="warning",
        ):
            return

        def _bg():
            try:
                with _zf.ZipFile(src_path, "r") as zf:
                    entries = [n for n in zf.namelist() if n != "boardgamelibrary.marker"]
                    total = len(entries)
                    for i, name in enumerate(entries):
                        self._post_status(f"Importing {i + 1}/{total}: {Path(name).name}…")
                        dest = DATA_DIR / name
                        dest.parent.mkdir(parents=True, exist_ok=True)
                        dest.write_bytes(zf.read(name))

                # Remap absolute image_path values to this machine's IMAGES_DIR.
                # The source machine may have a different APPDATA / home directory.
                with db.connect() as c:
                    rows = c.execute(
                        "SELECT bgg_id, image_path FROM games WHERE image_path IS NOT NULL"
                    ).fetchall()
                    for row in rows:
                        local = IMAGES_DIR / Path(row["image_path"]).name
                        if local.exists():
                            c.execute(
                                "UPDATE games SET image_path = ? WHERE bgg_id = ?",
                                (str(local), row["bgg_id"]),
                            )
                        else:
                            c.execute(
                                "UPDATE games SET image_path = NULL WHERE bgg_id = ?",
                                (row["bgg_id"],),
                            )

                def _finish():
                    self._image_cache.clear()
                    self._placeholder_img = None
                    self.settings = config.load()
                    db.init_db()          # apply any pending migrations
                    with db.connect() as c:   # backup from an older version: claimed_member_id
                        if db.migrate_claimed_member(c, self.settings):
                            config.save(self.settings)
                    self.refresh_all()
                    self.status("Library imported successfully.")
                    messagebox.showinfo(
                        "Import complete",
                        "Library imported successfully — all data has been refreshed.",
                    )

                self.after(0, _finish)
            except Exception as exc:
                e = str(exc)
                self.after(0, lambda: [
                    messagebox.showerror("Import failed", f"Could not import library:\n{e}"),
                    self.status("Import failed."),
                ])

        self.status("Importing library…")
        threading.Thread(target=_bg, daemon=True).start()

    def _import_json_backup(self, src_path: str) -> None:
        """Merge-import a JSON backup (from Export for Mobile, or the mobile
        app's own export). Adds whatever is missing — games, friends,
        collections and their membership, plays, loans, game notes/ratings —
        without touching existing data. Mirrors mobile's importBackup(); the
        merge itself lives in db.restore_backup_tables."""
        import json as _json

        try:
            with open(src_path, "r", encoding="utf-8") as f:
                data = _json.load(f)
        except Exception as exc:
            messagebox.showerror("Invalid file", f"Could not read the file:\n{exc}")
            return

        if not db.is_backup_payload(data):
            messagebox.showerror(
                "Invalid file",
                "This doesn't appear to be a Board Game Library backup.",
            )
            return

        if not messagebox.askyesno(
            "Import Backup",
            "This will ADD any games, friends, collections, plays, loans and game "
            "notes/ratings from this file that don't already exist locally.\n\n"
            "Existing data is not changed or removed. Continue?",
        ):
            return

        def _bg():
            try:
                with db.connect() as c:
                    counts = db.restore_backup_tables(c, data, images_dir=IMAGES_DIR)

                def _finish():
                    self._image_cache.clear()
                    self._placeholder_img = None
                    self._collection_sig = None
                    self.refresh_all()
                    self.status("Backup imported.")
                    # A JSON backup carries image web addresses, not the picture files: fetch any missing covers.
                    with db.connect() as c:
                        missing = [
                            r["bgg_id"] for r in c.execute("SELECT bgg_id, image_url, thumbnail_url, image_path FROM games")
                            if (r["bgg_id"] > 0 or r["image_url"] or r["thumbnail_url"])
                            and not (r["image_path"] and Path(r["image_path"]).exists())
                        ]
                    summary = db.summarize_import(counts)
                    if missing:
                        summary += (f"\n\nDownloading {len(missing)} cover image{'s' if len(missing) != 1 else ''} "
                                    "in the background.")
                        threading.Thread(target=self._fetch_and_cache_images_bg, args=(missing,), daemon=True).start()
                    messagebox.showinfo("Import complete", summary)

                self.after(0, _finish)
            except Exception as exc:
                e = str(exc)
                self.after(0, lambda: [
                    messagebox.showerror("Import failed", f"Could not import backup:\n{e}"),
                    self.status("Import failed."),
                ])

        self.status("Importing backup…")
        threading.Thread(target=_bg, daemon=True).start()

    def on_export_for_mobile(self) -> None:
        """Export the whole library (games, collections, friends, plays, loans
        and per-game customisations) as a version-5 JSON file that can be
        imported on the mobile app via Dashboard → Import Backup. Device-local
        image paths are never written; custom cover photos are embedded."""
        import json as _json

        default_name = f"bgl-backup-{datetime.now():%Y-%m-%d}.json"
        dest_path = filedialog.asksaveasfilename(
            title="Export for Mobile",
            defaultextension=".json",
            filetypes=[("JSON files", "*.json"), ("All files", "*.*")],
            initialfile=default_name,
        )
        if not dest_path:
            return

        with db.connect() as c:
            payload = db.build_backup_payload(c)

        try:
            with open(dest_path, "w", encoding="utf-8") as f:
                _json.dump(payload, f, indent=2, default=str)
            n_g = len(payload["games"])
            n_m = len(payload["members"])
            n_p = len(payload["plays"])
            n_l = len(payload["loans"])
            p = dest_path
            self.status(f"Exported for mobile: {Path(p).name}")
            messagebox.showinfo(
                "Export complete",
                f"Saved: {p}\n\n"
                f"  {n_g} game{'s' if n_g != 1 else ''}\n"
                f"  {n_m} friend{'s' if n_m != 1 else ''}\n"
                f"  {n_p} play record{'s' if n_p != 1 else ''}\n"
                f"  {n_l} loan record{'s' if n_l != 1 else ''}\n\n"
                "Transfer this file to your phone, then open the\n"
                "mobile app → Dashboard → Import Backup.",
            )
        except OSError as exc:
            messagebox.showerror("Export failed", str(exc))

    # ---------- refresh ----------

    def refresh_all(self) -> None:
        self.refresh_dashboard()
        self.refresh_games()
        self.refresh_members()
        self.refresh_history()
        self.refresh_plays()


if __name__ == "__main__":
    if sys.platform == "win32":
        import ctypes
        # Declare the process DPI-aware BEFORE Tk starts, so Windows renders the
        # window (and its taskbar icon) at native resolution instead of drawing
        # at 96 DPI and bitmap-stretching it (blurry) on high-DPI displays.
        try:
            ctypes.windll.shcore.SetProcessDpiAwareness(2)   # per-monitor
        except Exception:
            try:
                ctypes.windll.user32.SetProcessDPIAware()    # system (older OS)
            except Exception:
                pass
        # Explicit AppUserModelID so the taskbar shows *our* icon (not pythonw).
        try:
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(
                "Ballewcifer.BoardGameLibrary")
        except Exception:
            pass
    App().mainloop()
