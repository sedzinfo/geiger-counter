#!/usr/bin/env python3
"""
Geiger Counter — Graphical Interface
Shows the readings of the Geiger counter: the dose rate of the last minute and its level against natural
background radiation, the averages of the last hour and of the last 24 hours against their usual range, and a
chart of the history, from the last hour to the last year.

geiger.py counts the pulses of the counter and Prometheus keeps its readings; this window reads them from
Prometheus, so it runs on any computer that can reach the server, the board included. Only the Python standard
library is used (tkinter). The Settings button sets the server and keeps it for the next start; --url sets it
for one run only. The window starts in the light or dark theme of the system, and the button at the top right
switches it. Keyboard: 1 to 6 choose the period of the chart, R refreshes, S opens the settings, T switches the
theme.

    python3 geiger_gui.py
    python3 geiger_gui.py --url http://localhost:9090    # on the board itself, for this run only
"""

import argparse
import json
import math
import os
import queue
import re
import signal
import subprocess
import sys
import threading
import time
import tkinter as tk
import tkinter.font as tkfont
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------
DEFAULT_URL = "http://pip1.crabdance.com:1508"
UNIT = "µSv/h"
# the periods of the chart, with their length in seconds; keys 1 to 6 choose them
RANGES = [
    ("1 hour", 3600),
    ("6 hours", 6 * 3600),
    ("24 hours", 24 * 3600),
    ("7 days", 7 * 86400),
    ("30 days", 30 * 86400),
    ("1 year", 365 * 86400),
]
# the most points of a line of the chart, about one per pixel of a wide window
MAX_POINTS = 720
# the seconds between the points of a line: a minute, the interval of the readings, or more
STEPS = [60, 120, 300, 600, 900, 1800, 3600, 7200, 10800, 21600, 43200, 86400]
# a reading older than this means that geiger.py or Prometheus has stopped
STALE_SECONDS = 180
# the usual range of an hour: the middle 90% of the hourly averages of the last 30 days
USUAL_LOW = "quantile_over_time(0.05, avg_over_time(value_per_hour[1h])[30d:1h])"
USUAL_HIGH = "quantile_over_time(0.95, avg_over_time(value_per_hour[1h])[30d:1h])"
# The levels of a dose rate against natural background radiation, which is 0.05 to 0.3 µSv/h in most places:
# the rate in µSv/h where each level starts, its name, and its color in the palette. 1 and 10 µSv/h are 10 and
# 100 times a typical background.
LEVELS = [
    (0.0, "Normal background", "success"),
    (0.3, "Above normal background", "warning"),
    (1.0, "High", "danger"),
    (10.0, "Very high", "danger"),
]

# The palettes of the 8-puzzle solver. Dark: a slate page with slightly lighter cards; light: a pale page with
# white cards. Indigo marks the chosen period and the main actions; green, amber and red the levels.
DARK = {
    "bg": "#0F172A", "card": "#1E293B", "border": "#334155", "chip": "#0B1220",
    "text": "#E2E8F0", "strong": "#FFFFFF", "muted": "#94A3B8", "faint": "#64748B",
    "accent": "#6366F1", "accent_hover": "#818CF8", "on_accent": "#FFFFFF",
    "success": "#22C55E", "warning": "#FBBF24", "danger": "#F87171",
    "button": "#334155", "button_hover": "#475569", "button_text": "#FFFFFF",
}
LIGHT = {
    "bg": "#F1F5F9", "card": "#FFFFFF", "border": "#E2E8F0", "chip": "#F1F5F9",
    "text": "#0F172A", "strong": "#0F172A", "muted": "#475569", "faint": "#94A3B8",
    "accent": "#4F46E5", "accent_hover": "#6366F1", "on_accent": "#FFFFFF",
    "success": "#16A34A", "warning": "#B45309", "danger": "#DC2626",
    "button": "#E2E8F0", "button_hover": "#CBD5E1", "button_text": "#0F172A",
}
P = dict(DARK)  # the palette in use


# ---------------------------------------------------------------------------
# Settings, kept between runs
# ---------------------------------------------------------------------------
def _settings_path():
    """settings.json in the folder where the system keeps the settings of programs."""
    if sys.platform == "win32":
        base = os.environ.get("APPDATA") or os.path.expanduser("~")
    elif sys.platform == "darwin":
        base = os.path.expanduser("~/Library/Application Support")
    else:
        base = os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config")
    return os.path.join(base, "geiger-counter", "settings.json")


def load_settings():
    """The saved settings; none when nothing is saved yet or the file cannot be read."""
    try:
        with open(_settings_path(), encoding="utf-8") as file:
            settings = json.load(file)
    except (OSError, ValueError):
        return {}
    return settings if isinstance(settings, dict) else {}


def save_settings(**changes):
    """Save settings, keeping the others in the file."""
    settings = load_settings()
    settings.update(changes)
    path = _settings_path()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as file:
        json.dump(settings, file, indent=2)


def server_url(text):
    """A server as it was typed, made into a URL: http:// when it has none, no slash at the end; empty is the
    default server."""
    text = text.strip().rstrip("/")
    if not text:
        return DEFAULT_URL
    return text if "://" in text else "http://" + text


# ---------------------------------------------------------------------------
# Prometheus
# ---------------------------------------------------------------------------
def prometheus(url, path, **params):
    """The data of a call of the Prometheus HTTP API, such as query or query_range."""
    request = f"{url.rstrip('/')}/api/v1/{path}?{urllib.parse.urlencode(params)}"
    with urllib.request.urlopen(request, timeout=20) as response:
        try:
            body = json.load(response)
        except ValueError:
            body = None
    if not isinstance(body, dict):
        raise RuntimeError("The server answered, but it is not Prometheus")
    if body.get("status") != "success":
        raise RuntimeError(body.get("error", "Prometheus answered with an error"))
    return body["data"]


def instant(url, expr):
    """The value of an expression now, or None when it has none."""
    result = prometheus(url, "query", query=expr)["result"]
    if not result:
        return None
    value = float(result[0]["value"][1])
    return value if math.isfinite(value) else None


def series(url, expr, start, end, step):
    """The (time, value) pairs of an expression from start to end, every step seconds."""
    result = prometheus(url, "query_range", query=expr, start=start, end=end, step=step)["result"]
    if not result:
        return []
    pairs = ((float(t), float(v)) for t, v in result[0]["values"])
    return [(t, v) for t, v in pairs if math.isfinite(v)]


def step_for(span):
    """The seconds between the points of a chart of span seconds."""
    return next((step for step in STEPS if span / step <= MAX_POINTS), STEPS[-1])


def average_window(step):
    """The seconds each point of the average line averages: an hour, or the step if longer."""
    return max(3600, step)


def run_together(calls):
    """Make the calls at the same time, each in a thread, and return their results; raise the error of one
    that fails. The threads are daemons, so a call that hangs does not keep the program open."""
    results, errors = {}, []

    def run(key, function, args):
        try:
            results[key] = function(*args)
        except Exception as error:
            errors.append(error)

    threads = [threading.Thread(target=run, args=(key, function, args), daemon=True)
               for key, (function, *args) in calls.items()]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    if errors:
        raise errors[0]
    return results


def read_all(url, span):
    """Everything the window shows, read from Prometheus."""
    now = time.time()
    step = step_for(span)
    calls = {
        "reading": (instant, url, "value_per_hour"),
        "counts": (instant, url, "counter"),
        "read_at": (instant, url, "timestamp(value_per_hour)"),
        "hour": (instant, url, "avg_over_time(value_per_hour[1h])"),
        "day": (instant, url, "avg_over_time(value_per_hour[24h])"),
        "low": (instant, url, USUAL_LOW),
        "high": (instant, url, USUAL_HIGH),
        "average": (series, url, f"avg_over_time(value_per_hour[{average_window(step)}s])", now - span, now, step),
    }
    # the readings themselves only up to a day: further back the chart would show a few of them among
    # thousands, and the averages say more
    if span <= 86400:
        calls["readings"] = (series, url, "value_per_hour", now - span, now, step)
    data = run_together(calls)
    data.setdefault("readings", [])
    data.update(span=span, start=now - span, end=now, step=step)
    return data


def describe(error):
    """What stopped a read, in a few words."""
    if isinstance(error, urllib.error.HTTPError):
        return f"HTTP error {error.code}: {error.reason}"
    if isinstance(error, urllib.error.URLError):
        return str(error.reason)
    return str(error) or type(error).__name__


# ---------------------------------------------------------------------------
# Levels, text and axes
# ---------------------------------------------------------------------------
def level_of(value):
    """The level of a dose rate, with its color in the palette. A minute without a single count does not happen
    with a working counter: the counter has just started, or it does not count."""
    if value is None:
        return None, "muted"
    if value <= 0:
        return "No counts: is the counter working?", "warning"
    name, color = LEVELS[0][1:]
    for start, level_name, level_color in LEVELS:
        if value >= start:
            name, color = level_name, level_color
    return name, color


def rate(value):
    """A dose rate in microsieverts per hour, with the 3 decimals that a background rate needs."""
    return "—" if value is None else f"{value:.3f}"


def age(seconds):
    """A time in words: 12 minutes, 3 hours, 2 days."""
    for size, name in ((86400, "day"), (3600, "hour"), (60, "minute")):
        if seconds >= size or size == 60:
            count = max(1, round(seconds / size))
            return f"{count} {name}{'s' if count != 1 else ''}"


def readings_name(step):
    """The name of the readings line in the legend and the tooltip."""
    minutes = step // 60
    return "readings, one a minute" if minutes == 1 else f"readings, one every {minutes} minutes"


def average_name(step):
    """The name of the average line in the legend and the tooltip."""
    window = average_window(step)
    if window == 86400:
        return "daily average"
    if window > 3600 and window % 3600 == 0:
        return f"{window // 3600}-hour average"
    return f"{window // 60}-minute average"


def usual_note(hour, low, high):
    """Where the average of the last hour stands against its usual range, and its color in the palette."""
    if hour is None or low is None or high is None:
        return "", "muted"
    if hour > high:
        return "above its usual range", "warning"
    if hour < low:
        return "below its usual range", "muted"
    return "within its usual range", "success"


def value_axis(maximum, count=5):
    """The top of the value axis, which starts at 0, and its gridlines at round values."""
    if maximum is None or maximum <= 0:
        maximum = 0.1
    raw = maximum / count
    magnitude = 10 ** math.floor(math.log10(raw))
    step = next(factor * magnitude for factor in (1, 2, 2.5, 5, 10) if raw <= factor * magnitude * (1 + 1e-9))
    lines = math.ceil(maximum / step - 1e-9)
    # room above the highest point, so that it does not touch the top
    if lines * step < maximum * 1.04:
        lines += 1
    return lines * step, [round(i * step, 10) for i in range(lines + 1)]


def tick_text(value):
    """A gridline value without trailing zeros: 0, 0.05, 0.1."""
    return f"{value:.4f}".rstrip("0").rstrip(".")


def time_ticks(start, end):
    """Round local times between start and end for the time axis, with their labels."""
    span = end - start
    ticks = []
    if span <= 2 * 86400:
        minutes = next((m for m in (10, 15, 30, 60, 120, 180, 240, 360) if span / (m * 60) <= 7), 360)
        tick = datetime.fromtimestamp(start).replace(hour=0, minute=0, second=0, microsecond=0)
        while tick.timestamp() <= end:
            if tick.timestamp() >= start:
                # a midnight is named by its day
                midnight = (tick.hour, tick.minute) == (0, 0)
                ticks.append((tick.timestamp(), tick.strftime("%d %b" if midnight else "%H:%M")))
            tick += timedelta(minutes=minutes)
    elif span <= 90 * 86400:
        days = next((d for d in (1, 2, 3, 5, 7, 14) if span / (d * 86400) <= 7), 14)
        day = datetime.fromtimestamp(start).replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(days=1)
        while day.timestamp() <= end:
            ticks.append((day.timestamp(), day.strftime("%d %b")))
            day += timedelta(days=days)
    else:
        months = next((m for m in (1, 2, 3, 6) if span / (m * 30.44 * 86400) <= 7), 6)
        first = datetime.fromtimestamp(start)
        month = datetime(first.year, first.month, 1)
        while month.timestamp() <= end:
            if month.timestamp() >= start:
                ticks.append((month.timestamp(), month.strftime("%b %Y")))
            index = month.month - 1 + months
            month = datetime(month.year + index // 12, index % 12 + 1, 1)
    return ticks


def segments(points, step):
    """The points of a line, split where readings are missing, so that the line breaks there."""
    parts = []
    for point in points:
        if parts and point[0] - parts[-1][-1][0] <= 1.5 * step:
            parts[-1].append(point)
        else:
            parts.append([point])
    return parts


# ---------------------------------------------------------------------------
# The system: theme, fonts, title bar
# ---------------------------------------------------------------------------
def _linux_prefers_dark():
    """The light or dark setting of a Linux desktop, or None when it gives none. First the setting that the
    desktop shares with all programs through the XDG desktop portal (GNOME, KDE, Cinnamon and others): 1 prefers
    dark, 2 light, 0 neither. Then GNOME's color scheme, and the theme of GNOME or Cinnamon, dark when its name
    says so, as Mint-Y-Dark-Aqua or Adwaita-dark."""
    try:
        out = subprocess.run(["gdbus", "call", "--session", "--dest", "org.freedesktop.portal.Desktop",
                              "--object-path", "/org/freedesktop/portal/desktop",
                              "--method", "org.freedesktop.portal.Settings.Read",
                              "org.freedesktop.appearance", "color-scheme"],
                             capture_output=True, text=True, timeout=2)
        scheme = re.search(r"uint32 (\d+)", out.stdout)
        if out.returncode == 0 and scheme and scheme.group(1) in ("1", "2"):
            return scheme.group(1) == "1"
    except (OSError, subprocess.SubprocessError):
        pass
    answered = False
    for schema, key in (("org.gnome.desktop.interface", "color-scheme"),
                        ("org.gnome.desktop.interface", "gtk-theme"),
                        ("org.cinnamon.desktop.interface", "gtk-theme")):
        try:
            out = subprocess.run(["gsettings", "get", schema, key], capture_output=True, text=True, timeout=2)
        except (OSError, subprocess.SubprocessError):
            break
        if out.returncode == 0:
            answered = True
            if "dark" in out.stdout.lower():
                return True
    return False if answered else None


def _system_prefers_dark():
    """The light or dark setting of the system (Windows, macOS, Linux desktops); dark when it cannot be read."""
    try:
        if sys.platform == "win32":
            import winreg
            key = winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                                 r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize")
            return winreg.QueryValueEx(key, "AppsUseLightTheme")[0] == 0
        if sys.platform == "darwin":
            out = subprocess.run(["defaults", "read", "-g", "AppleInterfaceStyle"],
                                 capture_output=True, text=True, timeout=2)
            return "dark" in out.stdout.lower()
        dark = _linux_prefers_dark()
        if dark is not None:
            return dark
    except Exception:
        pass
    return True


def _pick_family(root, candidates, fallback="TkDefaultFont"):
    available = set(tkfont.families(root))
    for name in candidates:
        if name in available:
            return name
    return tkfont.nametofont(fallback).actual("family")


def _dark_title_bar(window, dark):
    """Windows 10/11: a title bar in the color of the theme."""
    if sys.platform != "win32":
        return
    try:
        import ctypes
        window.update_idletasks()
        hwnd = ctypes.windll.user32.GetParent(window.winfo_id())
        value = ctypes.c_int(1 if dark else 0)
        for attribute in (20, 19):  # DWMWA_USE_IMMERSIVE_DARK_MODE (and its older number)
            if ctypes.windll.dwmapi.DwmSetWindowAttribute(hwnd, attribute, ctypes.byref(value),
                                                          ctypes.sizeof(value)) == 0:
                break
        # redraw the frame: SWP_NOSIZE | SWP_NOMOVE | SWP_NOZORDER | SWP_FRAMECHANGED
        ctypes.windll.user32.SetWindowPos(hwnd, 0, 0, 0, 0, 0, 0x0001 | 0x0002 | 0x0004 | 0x0020)
    except Exception:
        pass


def _enable_dpi_awareness():
    """Sharp text on high-DPI Windows screens (Tk is otherwise scaled up as a blurry bitmap)."""
    if sys.platform == "win32":
        try:
            import ctypes
            ctypes.windll.shcore.SetProcessDpiAwareness(1)
        except Exception:
            pass


# ---------------------------------------------------------------------------
# Small flat widgets
# ---------------------------------------------------------------------------
class FlatButton(tk.Label):
    """A flat button (a label, which looks the same on every platform) with a hover state."""

    def __init__(self, parent, text, command, primary=True, font=None, padx=14, pady=7):
        super().__init__(parent, text=text, font=font, padx=padx, pady=pady, cursor="hand2")
        self.command = command
        self.set_primary(primary)
        self.bind("<Enter>", lambda e: self.configure(bg=self._hover))
        self.bind("<Leave>", lambda e: self.configure(bg=self._bg))
        self.bind("<Button-1>", lambda e: self.command and self.command())

    def set_primary(self, primary):
        """The accent colors of a main action or of the chosen period, or the plain ones."""
        self._bg, self._hover, self._fg = ((P["accent"], P["accent_hover"], P["on_accent"]) if primary
                                           else (P["button"], P["button_hover"], P["button_text"]))
        self.configure(bg=self._bg, fg=self._fg)


# ---------------------------------------------------------------------------
# Main application window
# ---------------------------------------------------------------------------
class App(tk.Tk):
    def __init__(self, url=None, refresh=60, dark=None):
        super().__init__()
        self.title("Geiger Counter")
        # pixel sizes follow the screen's DPI (1.0 at 96 dpi)
        self.ui_scale = max(1.0, float(self.tk.call("tk", "scaling")) / (96 / 72))

        family = _pick_family(self, ["Segoe UI", "Inter", "SF Pro Text", "Helvetica Neue", "Noto Sans",
                                     "Ubuntu", "Cantarell", "DejaVu Sans"])
        self.f_title = (family, 20, "bold")
        self.f_sub = (family, 10)
        self.f_head = (family, 9, "bold")
        self.f_body = (family, 10)
        self.f_body_bold = (family, 10, "bold")
        self.f_small = (family, 9)
        self.f_stat = (family, 15, "bold")
        self.f_big = (family, 34, "bold")
        self.f_unit = (family, 12)
        self.f_button = (family, 11, "bold")

        # the state of the window, kept when the theme is switched and the widgets are rebuilt
        saved = load_settings().get("url")
        self.url = url or (saved if isinstance(saved, str) and saved else DEFAULT_URL)
        self.refresh = refresh
        self.span = RANGES[2][1]
        self.data = None          # the last readings, from read_all
        self.error = None         # what stopped the last read, when it failed
        self.results = queue.Queue()
        self.busy = False         # a read is running
        self.wanted = False       # read again when it ends: the period or the server has changed
        self.next_read = 0.0
        self.mapping = None       # where the chart shows what, for the pointer
        self._outer = None
        self._settings = None     # the settings dialog, while it is open

        self.dark = _system_prefers_dark() if dark is None else dark
        self._apply_theme()
        # no narrower than the cards need, and the chart can lose height down to a small one
        self.update_idletasks()
        self.minsize(self.winfo_reqwidth(), self.winfo_reqheight() - self._chart.winfo_reqheight() + self.S(120))
        self._bind_keys()
        self.read()
        self._tick()
        self._collect()

    def S(self, pixels):
        return int(pixels * self.ui_scale)

    # ------------------------------------------------------------------ #
    # Theme                                                                #
    # ------------------------------------------------------------------ #
    def _apply_theme(self):
        """Use the palette of self.dark and (re)build the widgets with it; the readings are kept."""
        if self._outer is not None:
            self._outer.destroy()
        P.clear()
        P.update(DARK if self.dark else LIGHT)
        self.configure(bg=P["bg"])
        self._build_ui()
        _dark_title_bar(self, self.dark)

    def toggle_theme(self):
        self.dark = not self.dark
        self._apply_theme()

    # ------------------------------------------------------------------ #
    # UI construction                                                      #
    # ------------------------------------------------------------------ #
    def _card(self, parent, title):
        """A bordered panel with its title in small capitals; card.header is the row of the title."""
        card = tk.Frame(parent, bg=P["card"], highlightthickness=1, highlightbackground=P["border"],
                        padx=self.S(16), pady=self.S(14))
        card.header = tk.Frame(card, bg=P["card"])
        card.header.pack(fill="x", pady=(0, self.S(10)))
        tk.Label(card.header, text=title.upper(), bg=P["card"], fg=P["faint"], font=self.f_head).pack(side="left")
        return card

    def _chip(self, parent, caption, row, column):
        """A value under a small caption, on a recessed panel; returns the labels of the value and its unit."""
        S = self.S
        chip = tk.Frame(parent, bg=P["chip"], padx=S(12), pady=S(8))
        chip.grid(row=row, column=column, sticky="nsew",
                  padx=(0, S(4)) if column == 0 else (S(4), 0), pady=(0 if row == 0 else S(8), 0))
        tk.Label(chip, text=caption, bg=P["chip"], fg=P["faint"], font=self.f_small).pack(anchor="w")
        line = tk.Frame(chip, bg=P["chip"])
        line.pack(anchor="w")
        value = tk.Label(line, text="—", bg=P["chip"], fg=P["text"], font=self.f_stat)
        value.pack(side="left")
        unit = tk.Label(line, text="", bg=P["chip"], fg=P["muted"], font=self.f_small)
        unit.pack(side="left", anchor="s", padx=(S(4), 0), pady=(0, S(4)))
        return value, unit

    def _build_ui(self):
        S = self.S
        card = P["card"]
        outer = tk.Frame(self, bg=P["bg"], padx=S(22), pady=S(18))
        outer.pack(fill="both", expand=True)
        self._outer = outer

        # Header: the title on the left, the settings and the theme on the right
        header = tk.Frame(outer, bg=P["bg"])
        header.pack(fill="x", pady=(0, S(14)))
        titles = tk.Frame(header, bg=P["bg"])
        titles.pack(side="left")
        tk.Label(titles, text="Geiger Counter", font=self.f_title, bg=P["bg"], fg=P["text"]).pack(anchor="w")
        tk.Label(titles, text="Background radiation, measured every minute by the Geiger counter.",
                 font=self.f_sub, bg=P["bg"], fg=P["muted"]).pack(anchor="w")
        header_button = dict(primary=False, font=self.f_body_bold, padx=S(12), pady=S(5))
        FlatButton(header, "☀  Light" if self.dark else "☾  Dark", self.toggle_theme, **header_button).pack(
            side="right", anchor="n", pady=(S(4), 0))
        FlatButton(header, "⚙  Settings", self.open_settings, **header_button).pack(
            side="right", anchor="n", pady=(S(4), 0), padx=(0, S(8)))

        # ── Top row ──────────────────────────────────────────────────────
        top = tk.Frame(outer, bg=P["bg"])
        top.pack(fill="x")
        # widths that fit the readings, so that the window keeps its size as the texts change
        for column, width in enumerate((284, 440, 234)):
            top.columnconfigure(column, weight=1, minsize=S(width))

        # Last minute: the reading, big, and its level
        now = self._card(top, "Last minute")
        now.grid(row=0, column=0, sticky="nsew", padx=(0, S(12)))
        line = tk.Frame(now, bg=card)
        line.pack(anchor="w")
        self._reading_lbl = tk.Label(line, text="—", font=self.f_big, bg=card, fg=P["strong"])
        self._reading_lbl.pack(side="left")
        tk.Label(line, text=UNIT, font=self.f_unit, bg=card, fg=P["muted"]).pack(
            side="left", anchor="s", padx=(S(6), 0), pady=(0, S(10)))
        self._counts_lbl = tk.Label(now, text="", font=self.f_body, bg=card, fg=P["text"])
        self._counts_lbl.pack(anchor="w")
        self._level_lbl = tk.Label(now, text="", font=self.f_body_bold, bg=card, fg=P["muted"], justify="left",
                                   wraplength=S(230))
        self._level_lbl.pack(anchor="w", pady=(S(8), 0))
        for text in (f"Natural background is 0.05–0.3 {UNIT} in most places.",
                     f"151 counts a minute make 1 {UNIT}."):
            tk.Label(now, text=text, font=self.f_small, bg=card, fg=P["faint"], justify="left",
                     wraplength=S(230)).pack(anchor="w", pady=(S(4), 0))

        # Averages: the last hour and the last day, against the usual range
        averages = self._card(top, "Averages")
        averages.grid(row=0, column=1, sticky="nsew", padx=(0, S(12)))
        chips = tk.Frame(averages, bg=card)
        chips.pack(fill="x")
        chips.columnconfigure((0, 1), weight=1, uniform="chip")
        self._chips = {}
        for i, (key, caption) in enumerate((("hour", "Last hour"), ("day", "Last 24 hours"),
                                            ("usual", "Usual range"), ("year", "A year at the 24-hour rate"))):
            self._chips[key] = self._chip(chips, caption, row=i // 2, column=i % 2)
        self._usual_lbl = tk.Label(averages, text="", font=self.f_body_bold, bg=card, fg=P["muted"])
        self._usual_lbl.pack(anchor="w", pady=(S(10), 0))
        tk.Label(averages, text="Usual range: the middle 90% of the last 30 days' hourly averages.",
                 font=self.f_small, bg=card, fg=P["faint"], justify="left", wraplength=S(390)).pack(
            anchor="w", pady=(S(4), 0))

        # Server: the state of the readings, and a refresh now
        server = self._card(top, "Server")
        server.grid(row=0, column=2, sticky="nsew")
        self._state_lbl = tk.Label(server, text="", font=self.f_body_bold, bg=card, fg=P["muted"], justify="left",
                                   wraplength=S(200))
        self._state_lbl.pack(anchor="w")
        self._detail_lbl = tk.Label(server, text="", font=self.f_small, bg=card, fg=P["muted"], justify="left",
                                    wraplength=S(200))
        self._detail_lbl.pack(anchor="w", pady=(S(2), 0))
        self._url_lbl = tk.Label(server, text=self.url, font=self.f_small, bg=card, fg=P["faint"],
                                 justify="left", wraplength=S(200))
        self._url_lbl.pack(anchor="w", pady=(S(6), 0))
        FlatButton(server, "↻  Refresh", self.refresh_now, font=self.f_button, pady=S(8)).pack(
            side="bottom", fill="x", pady=(S(12), 0))

        # ── History ──────────────────────────────────────────────────────
        history = self._card(outer, "History")
        history.pack(fill="both", expand=True, pady=(S(14), 0))
        ranges = tk.Frame(history.header, bg=card)
        ranges.pack(side="right")
        self._range_buttons = {}
        for name, span in RANGES:
            button = FlatButton(ranges, name, lambda span=span: self.choose(span), primary=span == self.span,
                                font=self.f_body_bold, padx=S(10), pady=S(4))
            button.pack(side="left", padx=(S(6), 0))
            self._range_buttons[span] = button
        tk.Label(history, text="1–6 period  ·  R refresh  ·  S settings  ·  T theme", bg=card, fg=P["faint"],
                 font=self.f_small).pack(side="bottom", pady=(S(10), 0))
        self._chart = tk.Canvas(history, bg=card, highlightthickness=0, width=S(820), height=S(210))
        self._chart.pack(fill="both", expand=True)
        self._chart.bind("<Configure>", lambda e: self._draw())
        self._chart.bind("<Motion>", self._hover)
        self._chart.bind("<Leave>", lambda e: self._chart.delete("hover"))

        self._show()

    def _bind_keys(self):
        for number, (_, span) in enumerate(RANGES, start=1):
            self.bind(f"<KeyPress-{number}>", lambda e, span=span: self.choose(span))
        for key, action in (("r", self.refresh_now), ("s", self.open_settings), ("t", self.toggle_theme)):
            self.bind(f"<KeyPress-{key}>", lambda e, action=action: action())
            self.bind(f"<KeyPress-{key.upper()}>", lambda e, action=action: action())

    def choose(self, span):
        """Show another period in the chart."""
        if span == self.span:
            return
        self.span = span
        for other, button in self._range_buttons.items():
            button.set_primary(other == span)
        self._draw()
        self.read()

    # ------------------------------------------------------------------ #
    # Settings                                                             #
    # ------------------------------------------------------------------ #
    def open_settings(self):
        """A dialog to choose the Prometheus server; the choice is kept for the next start."""
        if self._settings is not None and self._settings.winfo_exists():
            self._settings.lift()
            return
        S = self.S
        window = tk.Toplevel(self)
        self._settings = window
        window.title("Settings")
        window.configure(bg=P["bg"])
        window.resizable(False, False)
        window.transient(self)

        box = tk.Frame(window, bg=P["bg"], padx=S(22), pady=S(18))
        box.pack(fill="both", expand=True)
        card = self._card(box, "Prometheus server")
        card.pack(fill="x")
        url = tk.StringVar(value=self.url)
        field = tk.Frame(card, bg=P["chip"], highlightthickness=1, highlightbackground=P["border"])
        field.pack(fill="x")
        entry = tk.Entry(field, textvariable=url, width=46, font=self.f_body, bg=P["chip"], fg=P["text"],
                         insertbackground=P["text"], selectbackground=P["accent"], selectforeground=P["on_accent"],
                         relief="flat", bd=0, highlightthickness=0)
        entry.pack(fill="x", padx=S(10), pady=S(8))
        entry.bind("<FocusIn>", lambda e: field.configure(highlightbackground=P["accent"]))
        entry.bind("<FocusOut>", lambda e: field.configure(highlightbackground=P["border"]))
        tk.Label(card, text="The Prometheus server that keeps the readings of geiger.py, such as "
                            "http://localhost:9090 on the board itself.",
                 bg=P["card"], fg=P["muted"], font=self.f_small, justify="left", wraplength=S(400)).pack(
            anchor="w", pady=(S(8), 0))
        tk.Label(card, text=f"Default: {DEFAULT_URL}", bg=P["card"], fg=P["faint"], font=self.f_small).pack(
            anchor="w", pady=(S(2), 0))
        message = tk.Label(card, text="", bg=P["card"], fg=P["danger"], font=self.f_small, justify="left",
                           wraplength=S(400))

        def save():
            new = server_url(url.get())
            try:
                save_settings(url=new)
            except OSError as error:
                message.configure(text=f"The server could not be saved: {error}")
                message.pack(anchor="w", pady=(S(8), 0))
                return
            window.destroy()
            self.set_url(new)

        buttons = tk.Frame(box, bg=P["bg"])
        buttons.pack(fill="x", pady=(S(14), 0))
        FlatButton(buttons, "Use default", lambda: url.set(DEFAULT_URL), primary=False,
                   font=self.f_body_bold).pack(side="left")
        FlatButton(buttons, "Save", save, font=self.f_body_bold).pack(side="right")
        FlatButton(buttons, "Cancel", window.destroy, primary=False, font=self.f_body_bold).pack(
            side="right", padx=(0, S(8)))
        window.bind("<Return>", lambda e: save())
        window.bind("<Escape>", lambda e: window.destroy())

        # over the main window, and modal
        window.update_idletasks()
        x = self.winfo_rootx() + (self.winfo_width() - window.winfo_reqwidth()) // 2
        y = self.winfo_rooty() + (self.winfo_height() - window.winfo_reqheight()) // 3
        window.geometry(f"+{max(x, 0)}+{max(y, 0)}")
        _dark_title_bar(window, self.dark)
        entry.focus_set()
        entry.icursor("end")
        try:
            window.wait_visibility()
            window.grab_set()
        except tk.TclError:
            pass

    def set_url(self, url):
        """Read from another server: its readings replace those of the last one."""
        if url == self.url:
            self.refresh_now()
            return
        self.url = url
        self.data = self.error = None
        self._url_lbl.configure(text=url)
        self._show()
        self.read()

    # ------------------------------------------------------------------ #
    # Reading, in a thread, as it waits for the network                    #
    # ------------------------------------------------------------------ #
    def read(self):
        if self.busy:
            self.wanted = True
            return
        self.busy = True
        self.next_read = time.time() + self.refresh
        threading.Thread(target=self._read_in_thread, args=(self.url, self.span), daemon=True).start()
        self._show_status()

    def refresh_now(self):
        if not self.busy:
            self.read()

    def _read_in_thread(self, url, span):
        try:
            self.results.put((url, read_all(url, span), None))
        except Exception as error:  # whatever stops a read is shown in the window
            self.results.put((url, None, error))

    def _collect(self):
        """Take the results of the reads in the thread of Tkinter, the only one that may draw."""
        try:
            while True:
                url, data, error = self.results.get_nowait()
                self.busy = False
                if url != self.url:
                    continue  # read from the server before the settings changed it
                if error is None:
                    self.data, self.error = data, None
                else:
                    self.error = error
                self._show()
        except queue.Empty:
            pass
        if self.wanted and not self.busy:
            self.wanted = False
            self.read()
        self.after(100, self._collect)

    def _tick(self):
        if time.time() >= self.next_read and not self.busy:
            self.read()
        self._show_status()
        self.after(1000, self._tick)

    # ------------------------------------------------------------------ #
    # Showing the readings                                                 #
    # ------------------------------------------------------------------ #
    def _fresh(self):
        """Whether the readings are up to date: read without an error, and the last one recent."""
        data = self.data
        return (self.error is None and data is not None and data["read_at"] is not None
                and time.time() - data["read_at"] <= STALE_SECONDS)

    def _set_chip(self, key, text, unit, color):
        value, unit_lbl = self._chips[key]
        value.configure(text="—" if text is None else text, fg=P[color])
        unit_lbl.configure(text="" if text is None else unit)

    def _show(self):
        """Fill the window with the last readings. A rate above normal background is in the color of its level;
        readings that are not up to date are dimmed."""
        data = self.data or {}
        fresh = self._fresh()

        def color_of(value):
            if not fresh:
                return "muted"
            color = level_of(value)[1]
            return "text" if color == "success" else color

        reading = data.get("reading")
        level, level_color = level_of(reading)
        big = color_of(reading)
        self._reading_lbl.configure(text=rate(reading), fg=P["strong"] if big == "text" else P[big])
        self._level_lbl.configure(text=f"●  {level}" if level else "", fg=P[level_color if fresh else "muted"])
        counts, read_at = data.get("counts"), data.get("read_at")
        counts_text = "" if counts is None else f"{counts:.0f} counts a minute"
        if read_at is not None:
            counts_text += f"  ·  at {datetime.fromtimestamp(read_at):%H:%M}"
        self._counts_lbl.configure(text=counts_text)

        hour, day, low, high = (data.get(key) for key in ("hour", "day", "low", "high"))
        self._set_chip("hour", None if hour is None else rate(hour), UNIT, color_of(hour))
        self._set_chip("day", None if day is None else rate(day), UNIT, color_of(day))
        self._set_chip("usual", None if low is None or high is None else f"{rate(low)}–{rate(high)}", UNIT,
                       "text" if fresh else "muted")
        # the dose of a year at that rate: 24 hours by 365.25 days, from micro to millisieverts
        self._set_chip("year", None if day is None else f"{day * 8766 / 1000:.2f}", "mSv",
                       "text" if fresh else "muted")
        note, note_color = usual_note(hour, low, high)
        self._usual_lbl.configure(text=f"●  The last hour is {note}." if note else "",
                                  fg=P[note_color if fresh else "muted"])
        self._show_status()
        self._draw()

    def _show_status(self):
        """The state of the readings in the Server card, and when the next read comes."""
        data, error = self.data, self.error
        if error is not None:
            state, color, detail = "No answer from the server", "danger", describe(error)
        elif data is None:
            state, color, detail = "Reading…", "muted", None
        elif data["read_at"] is None:
            state, color = "No Geiger readings", "warning"
            detail = "This server has no value_per_hour of the last 5 minutes."
        elif time.time() - data["read_at"] > STALE_SECONDS:
            state, color = "No new readings", "warning"
            detail = f"The last reading is {age(time.time() - data['read_at'])} old: is geiger.py running?"
        else:
            state, color = "Up to date", "success"
            detail = f"Updated at {datetime.fromtimestamp(data['end']):%H:%M:%S}"
        lines = [detail] if detail else []
        if data is not None or error is not None:
            next_in = f"{max(0, self.next_read - time.time()):.0f} s"
            lines.append("Reading…" if self.busy else
                         (f"Next try in {next_in}" if error is not None else f"Next read in {next_in}"))
        self._state_lbl.configure(text=f"●  {state}", fg=P[color])
        self._detail_lbl.configure(text="\n".join(lines))

    def _draw(self):
        """The chart of the chosen period: the readings, their average, and the axes of time and value."""
        canvas = self._chart
        canvas.delete("all")
        self.mapping = None
        width, height = canvas.winfo_width(), canvas.winfo_height()
        if width < 100 or height < 80:
            return
        S = self.S
        data = self.data
        note = None
        if data is None or data["span"] != self.span:
            note = "No readings" if self.error is not None and not self.busy else "Reading…"
        elif not data["readings"] and not data["average"]:
            note = "No readings in this period"
        if note:
            canvas.create_text(width / 2, height / 2, text=note, fill=P["faint"], font=self.f_body)
            return
        x0, x1, y0, y1 = S(46), width - S(4), S(30), height - S(22)
        start, end, step = data["start"], data["end"], data["step"]
        top, gridlines = value_axis(max(v for _, v in data["readings"] + data["average"]))

        def x_of(t):
            return x0 + (t - start) / (end - start) * (x1 - x0)

        def y_of(v):
            return y1 - v / top * (y1 - y0)

        for value in gridlines:
            y = y_of(value)
            canvas.create_line(x0, y, x1, y, fill=P["border"])
            canvas.create_text(x0 - S(8), y, text=tick_text(value), anchor="e", fill=P["muted"], font=self.f_small)
        for t, text in time_ticks(start, end):
            x = x_of(t)
            canvas.create_line(x, y1, x, y1 + S(4), fill=P["border"])
            item = canvas.create_text(x, y1 + S(6), text=text, anchor="n", fill=P["muted"], font=self.f_small)
            box = canvas.bbox(item)
            if box[0] < 0 or box[2] > width:  # a label that the edge would cut
                canvas.delete(item)

        lines = []
        if data["readings"]:
            lines.append((readings_name(step), data["readings"], P["faint"], 1))
        lines.append((average_name(step), data["average"], P["accent"], max(2, S(2))))
        for _, points, color, line_width in lines:
            for part in segments(points, step):
                coords = [c for t, v in part for c in (x_of(t), y_of(v))]
                if len(part) > 1:
                    canvas.create_line(*coords, fill=color, width=line_width)
                else:
                    r = line_width
                    canvas.create_oval(coords[0] - r, coords[1] - r, coords[0] + r, coords[1] + r,
                                       fill=color, outline="")

        # the unit of the values, and the legend of the lines, above the chart
        y = S(10)
        canvas.create_text(x0 - S(8), y, text=UNIT, anchor="e", fill=P["faint"], font=self.f_small)
        x = x0
        for name, _, color, line_width in lines:
            canvas.create_line(x, y, x + S(20), y, fill=color, width=line_width + 1)
            item = canvas.create_text(x + S(26), y, text=name, anchor="w", fill=P["muted"], font=self.f_small)
            x = canvas.bbox(item)[2] + S(18)
        self.mapping = (x0, x1, y0, y1, start, end, step, x_of, y_of, lines)

    def _hover(self, event):
        """A line at the time under the pointer, and the values of the lines at that time."""
        canvas = self._chart
        canvas.delete("hover")
        if self.mapping is None:
            return
        x0, x1, y0, y1, start, end, step, x_of, y_of, lines = self.mapping
        if not x0 <= event.x <= x1:
            return
        t = start + (event.x - x0) / (x1 - x0) * (end - start)
        found = []
        for name, points, color, _ in lines:
            if points:
                nearest = min(points, key=lambda point: abs(point[0] - t))
                if abs(nearest[0] - t) <= 1.5 * step:
                    found.append((name, nearest, color))
        if not found:
            return
        S = self.S
        when = found[-1][1][0]
        canvas.create_line(x_of(when), y0, x_of(when), y1, fill=P["faint"], dash=(2, 3), tags="hover")
        for _, (moment, value), color in found:
            x, y, r = x_of(moment), y_of(value), S(4)
            canvas.create_oval(x - r, y - r, x + r, y + r, outline=color, width=2, fill=P["card"], tags="hover")
        stamp = datetime.fromtimestamp(when).strftime("%d %b %Y" if step >= 86400 else "%d %b %Y  %H:%M")
        text = "\n".join([stamp] + [f"{name}: {rate(value)} {UNIT}" for name, (_, value), _ in found])
        item = canvas.create_text(0, 0, text=text, anchor="nw", fill=P["text"], font=self.f_small, tags="hover")
        box = canvas.bbox(item)
        box_width = box[2] - box[0]
        # beside the pointer, on the side with room
        x = event.x + S(14) if event.x + S(14) + box_width + S(12) < x1 else event.x - S(14) - box_width - S(12)
        canvas.coords(item, x + S(6), y0 + S(6))
        box = canvas.bbox(item)
        background = canvas.create_rectangle(box[0] - S(6), box[1] - S(5), box[2] + S(6), box[3] + S(5),
                                             fill=P["chip"], outline=P["border"], tags="hover")
        canvas.tag_lower(background, item)


# ---------------------------------------------------------------------------
def main():
    parser = argparse.ArgumentParser(description="A desktop window for the readings of the Geiger counter.")
    parser.add_argument("--url", help="the Prometheus server, for this run only (default: the one chosen in "
                                      f"Settings, at first {DEFAULT_URL})")
    parser.add_argument("--refresh", type=int, default=60, help="seconds between reads, 10 or more (default 60)")
    args = parser.parse_args()
    _enable_dpi_awareness()
    app = App(server_url(args.url) if args.url else None, max(10, args.refresh))
    # Ctrl+C in the terminal closes the window too
    signal.signal(signal.SIGINT, lambda *_: app.destroy())
    app.mainloop()


if __name__ == "__main__":
    main()
