# -*- coding: utf-8 -*-
"""
eyes_panel_ctk.py - the "Test Eyes" page, rebuilt with CustomTkinter.

Everything from eyes_panel.py is here - emotion buttons, look pad, toggles,
colours, demo, OLED streaming - but with the new rounded "soft card" look.
The eyes are drawn INSIDE the page (no separate pygame window) and a "Return"
button hands control back to the launcher (pi_control_ctk.py).

This file also holds the SHARED THEME (colours + small widget helpers) that
pi_control_ctk.py imports, so the whole app looks the same. To restyle the app,
change the colours in the "THEME" block below.

Needs roboeyes_emotions.py in the same folder.
Requires:  pip install customtkinter pygame      Optional: pip install numpy (faster frame packing)

You can also run this file on its own to try the page:   python eyes_panel_ctk.py
"""
import functools
import os
import socket
import threading
import time
import tkinter as tk
from tkinter import colorchooser

import customtkinter as ctk

os.environ.setdefault("SDL_VIDEODRIVER", "dummy")      # pygame only draws into memory here
os.environ.setdefault("SDL_AUDIODRIVER", "dummy")
os.environ.setdefault("PYGAME_HIDE_SUPPORT_PROMPT", "1")
import pygame

try:
    import numpy as np
except ImportError:                                      # still works, just slower
    np = None

import roboeyes_emotions as R

try:
    from matplotlib.figure import Figure
    from matplotlib.backends.backend_tkagg import FigureCanvasTkAgg
    _HAS_MPL = True
except ImportError:
    _HAS_MPL = False

try:
    from mpu_receiver import MPUReceiver
except ImportError:
    MPUReceiver = None

# ======================================================================
# THEME - shared with pi_control_ctk.py (change colours here)
# ======================================================================
BEZEL = "#4b4e4d"        # dark frame around the whole window
SCREEN = "#dddcd4"       # main background (warm grey)
CARD = "#ecebe5"         # soft rounded cards
WHITE = "#ffffff"
DARK = "#2a2e2d"         # dark pills / dock
DARK_HOVER = "#41474a"
ACCENT = "#eefc45"       # neon yellow-green highlight
ACCENT_HOVER = "#dfee2e"
GHOST = "#cfcec6"        # inactive pills
GHOST_HOVER = "#c3c2b9"
TEXT = "#23282a"
MUTED = "#7d807a"
LINE = "#d6d4cb"

GREY, ORANGE, GREEN, RED, BLUE = "#777777", "#c77700", "#1a8a2e", "#c62828", "#1565c0"

_PILL_STYLES = {                                          # kind -> (fill, hover, text colour)
    "light": (WHITE, "#f4f3ee", TEXT),
    "dark": (DARK, DARK_HOVER, WHITE),
    "accent": (ACCENT, ACCENT_HOVER, DARK),
    "ghost": (GHOST, GHOST_HOVER, "#4a4d4a"),
    "danger": ("#d9483b", "#c13a2e", WHITE),
}


@functools.lru_cache(maxsize=None)
def font(size=13, bold=False):
    """Cached CTkFont (must be called after the window exists, i.e. while building widgets)."""
    return ctk.CTkFont(size=size, weight="bold" if bold else "normal")


def make_card(parent, **kw):
    """A soft rounded card."""
    kw.setdefault("fg_color", CARD)
    kw.setdefault("corner_radius", 20)
    return ctk.CTkFrame(parent, **kw)


def pill(parent, text, command=None, kind="light", **kw):
    """A rounded pill button. kind = light | dark | accent | ghost | danger."""
    fill, hover, fg = _PILL_STYLES[kind]
    var = kw.pop("textvariable", None)                    # button text that follows a tk variable
    opts = dict(text=text, command=command, fg_color=fill, hover_color=hover, text_color=fg,
                height=32, corner_radius=16, font=font(13))
    opts.update(kw)
    btn = ctk.CTkButton(parent, **opts)
    if var is not None:
        btn.configure(text=var.get())
        var.trace_add("write", lambda *_: btn.configure(text=var.get()))
    return btn


def card_title(parent, text, badge=None, sub=None):
    """Card heading: optional yellow number badge + title + small grey sub-title."""
    row = ctk.CTkFrame(parent, fg_color="transparent")
    if badge is not None:
        ctk.CTkLabel(row, text=str(badge), width=26, height=26, corner_radius=13, fg_color=ACCENT,
                     text_color=DARK, font=font(14, True)).pack(side="left", padx=(0, 6))
    ctk.CTkLabel(row, text=text, text_color=TEXT, font=font(16)).pack(side="left")
    if sub:
        ctk.CTkLabel(row, text=sub, text_color=MUTED, font=font(12)).pack(side="left", padx=(6, 0), pady=(2, 0))
    return row


def entry(parent, **kw):
    opts = dict(fg_color=WHITE, border_color=LINE, border_width=1, text_color=TEXT, corner_radius=12,
                height=32, font=font(13), placeholder_text_color=MUTED)
    opts.update(kw)
    return ctk.CTkEntry(parent, **opts)


def switch(parent, text, **kw):
    opts = dict(text=text, text_color=TEXT, font=font(13), progress_color=DARK, fg_color="#c9c8bf",
                button_color=WHITE, button_hover_color="#f2f2f2")
    opts.update(kw)
    return ctk.CTkSwitch(parent, **opts)


# ======================================================================
# eyes / OLED settings (same as eyes_panel.py)
# ======================================================================
EMOJI = {
    "neutral": "😐", "smile": "😊", "laugh": "😂", "angry": "😠", "tired": "🥱",
    "sad": "😢", "surprised": "😲", "scared": "😨", "confused": "😕", "sleep": "😴",
    "love": "😍", "flirt": "😉", "starstruck": "🤩", "dizzy": "😵‍💫", "dead": "💀",
    "cry": "😭", "nervous": "😅", "suspicious": "🤨", "smug": "😏", "evil": "😈",
    "rage": "🤬", "meh": "😑", "bliss": "☺️", "music": "🎵", "thinking": "🤔",
    "alert": "❗", "shy": "🙈", "glitch": "👾", "boot": "⚡", "eyeroll": "🙄",
}
COLS = 3                         # emotion buttons per row
PREVIEW_SCALE = 3                # preview = 128*3 x 64*3 pixels
UI_MS = 25                       # page refresh period (~40 fps)

OLED_HOST = "pi-eyes.local"      # or the IP shown on the OLED, e.g. "192.168.1.50"
OLED_PORT = 4210
OLED_FPS = 40                    # default frames per second sent to the OLED (adjustable)
FRAME_BYTES = 128 * 64 // 8      # 1024 - the ESP32 only accepts packets of exactly this size


# ----------------------------------------------------------------------
# frame conversion
# ----------------------------------------------------------------------
def pack_frame(surf, thr=60, flip=False):
    """128x64 pygame surface -> 1024 bytes in SSD1306 page layout (what the ESP32 expects)."""
    w, h = surf.get_size()
    if np is not None and h % 8 == 0:                        # fast path
        lit = (pygame.surfarray.array3d(surf) > thr).any(axis=2).T      # (h, w)
        if flip:
            lit = lit[::-1, ::-1]
        weights = (1 << np.arange(8, dtype=np.uint16))[None, :, None]
        pages = (lit.reshape(h // 8, 8, w) * weights).sum(axis=1)
        return pages.astype(np.uint8).tobytes()
    raw = _surface_bytes(surf)
    buf = bytearray(w * h // 8)
    for y in range(h):
        yy = h - 1 - y if flip else y
        base, bit, row = (yy >> 3) * w, 1 << (yy & 7), y * w * 3
        for x in range(w):
            i = row + x * 3
            if raw[i] > thr or raw[i + 1] > thr or raw[i + 2] > thr:
                buf[base + (w - 1 - x if flip else x)] |= bit
    return bytes(buf)


def unpack_frame(buf, w=128, h=64):
    """Packed OLED bytes -> white-on-black pygame surface (the OLED preview)."""
    raw = bytearray(w * h * 3)
    for y in range(h):
        base, bit = (y >> 3) * w, y & 7
        for x in range(w):
            if (buf[base + x] >> bit) & 1:
                i = (y * w + x) * 3
                raw[i:i + 3] = b"\xff\xff\xff"
    return pygame.image.frombuffer(bytes(raw), (w, h), "RGB")


def _surface_bytes(surf):
    try:
        return pygame.image.tobytes(surf, "RGB")
    except AttributeError:                                   # older pygame
        return pygame.image.tostring(surf, "RGB")


# ----------------------------------------------------------------------
# UDP link to the ESP32
# ----------------------------------------------------------------------
class OledLink:
    """Streams frames to the ESP32 over UDP. Name lookup runs in a thread so the GUI never freezes."""

    DISCOVER_PORT = 4210
    DISCOVER_MAGIC = b"DISC"

    def __init__(self):
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.addr = None
        self.host = ""
        self.msg = "Not connected"
        self.msg_new = False
        self._last_frame = None
        self._last_sent = 0.0
        self._next_send = 0.0
        self._gen = 0                    # bumped on every connect/disconnect so stale lookups are ignored
        self.fps = OLED_FPS
        self.searching = False
        self.sent = 0                    # frames actually handed to the network
        self.discovered_ip = None        # IP found via UDP discovery
        self.discovered_info = ""        # extra info from discovery response

    @property
    def connected(self):
        return self.addr is not None

    @property
    def active(self):
        """True while connected OR still trying to find the ESP32."""
        return self.addr is not None or self.searching

    def _set_msg(self, text):
        self.msg, self.msg_new = text, True

    def connect(self, host):
        host = host.strip()
        if not host:
            self._set_msg("Enter the ESP32 address first")
            return
        self.host = host
        self._gen += 1
        gen = self._gen
        self.searching = True
        self.sent = 0
        self._set_msg("Looking for %s ..." % host)

        def work():
            tries = 0
            while gen == self._gen:
                tries += 1
                try:
                    addr = socket.gethostbyname(host)
                except OSError:
                    self._set_msg("Cannot find %s yet (try %d) - retrying. Or type the IP shown on the OLED."
                                  % (host, tries))
                    time.sleep(3)
                    continue
                if gen == self._gen:                             # ignore if user pressed Disconnect meanwhile
                    self.addr = addr
                    self.searching = False
                    self._last_frame = None
                    self._set_msg("Connected: sending to %s:%d" % (addr, OLED_PORT))
                return
        threading.Thread(target=work, daemon=True).start()

    def disconnect(self, blank=True):
        self._gen += 1
        if blank:
            self.clear()
        self.addr = None
        self.searching = False
        self._last_frame = None
        self._set_msg("Not connected")

    def clear(self):
        """Blank the OLED (the ESP32 keeps showing the last frame it got)."""
        self.send_now(bytes(FRAME_BYTES))

    def send_now(self, frame):
        if self.addr is None:
            return
        try:
            self.sock.sendto(frame, (self.addr, OLED_PORT))
            self._last_frame = None
        except OSError as e:
            self._set_msg("Send failed: %s" % e)

    def due(self, now):
        return self.addr is not None and now >= self._next_send

    def send(self, frame, now):
        step = 1.0 / self.fps                                     # drift-corrected average rate
        self._next_send = now if now - self._next_send > step else self._next_send + step
        if frame == self._last_frame and now - self._last_sent < 1.0:   # skip unchanged, 1 s keep-alive
            return
        try:
            self.sock.sendto(frame, (self.addr, OLED_PORT))
            self.sent += 1
            self._last_frame, self._last_sent = frame, now
        except OSError as e:
            self._set_msg("Send failed: %s" % e)

    def close(self):
        try:
            self.sock.close()
        except OSError:
            pass

    def discover(self, callback=None):
        """Send UDP broadcast to find the ESP32. Runs in a thread.
        callback(ip, info) is called on the main thread data if found."""
        self._set_msg("Searching for Mr. Pi on the network…")
        self.searching = True
        def work():
            found_ip = None
            try:
                ds = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
                ds.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
                ds.settimeout(1.5)
                targets = ["255.255.255.255"]
                try:
                    local_ip = socket.gethostbyname(socket.gethostname())
                    parts = local_ip.split(".")
                    if len(parts) == 4:
                        targets.append(parts[0] + "." + parts[1] + "." + parts[2] + ".255")
                except OSError:
                    pass
                for attempt in range(3):
                    for target in targets:
                        try:
                            ds.sendto(self.DISCOVER_MAGIC, (target, self.DISCOVER_PORT))
                        except OSError:
                            pass
                    try:
                        data, addr = ds.recvfrom(256)
                    except socket.timeout:
                        continue
                    text = data.decode("utf-8", "replace").strip()
                    if text.startswith("PIEYES"):
                        lines = text.split("\n")
                        found_ip = lines[2] if len(lines) > 2 else addr[0]
                        info = lines[3] if len(lines) > 3 else ""
                        self.discovered_ip = found_ip
                        self.discovered_info = info
                        break
                ds.close()
            except OSError:
                pass
            self.searching = False
            if found_ip:
                self._set_msg("Found Mr. Pi at %s" % found_ip)
                if callback:
                    callback(found_ip, self.discovered_info)
            else:
                self._set_msg("Mr. Pi not found on the network")
        threading.Thread(target=work, daemon=True).start()


# ----------------------------------------------------------------------
# the page
# ----------------------------------------------------------------------
class EyesPanel(ctk.CTkFrame):
    def __init__(self, parent, on_return=None, settings=None):
        super().__init__(parent, fg_color="transparent")
        settings = settings or {}
        self.on_return = on_return

        # ---- pygame draws into memory only ----
        if not pygame.get_init():
            pygame.init()
        if pygame.display.get_surface() is None:
            pygame.display.set_mode((1, 1))
        self.eyes = R.RoboEyes()
        self.pw, self.ph = self.eyes.sw * PREVIEW_SCALE, self.eyes.sh * PREVIEW_SCALE

        # (named estate, not state, so it never clashes with a widget attribute)
        self.estate = {"autoblink": True, "idle": False, "curiosity": False, "cyclops": False,
                       "tint": True, "color": R.CYAN, "demo": False, "demo_i": 0, "demo_t": 0.0}
        self.eyes.set_autoblink(True, 3, 2)
        self.oled = OledLink()
        self.test_until = 0.0
        self.test_surf_blank = False
        self.test_surf = self._make_test_surface()
        self._cnt_t = 0.0
        self._cnt_n = 0
        self._gaze = None
        self._ep_visible = False
        self._ep_job = None
        self.last = time.perf_counter()

        # MPU-6050 sensor
        self._shake_flag = False
        self._shake_revert = None
        self._mpu_tick = 0
        self.mpu = None
        if MPUReceiver is not None:
            self.mpu = MPUReceiver(on_shake=self._on_shake_thread)

        # ---- tk variables ----
        self.status = tk.StringVar(value="Ready - click an emotion")
        self.follow = tk.BooleanVar(value=False)
        self.toggles = {}
        self.host_var = tk.StringVar(value=settings.get("host") or OLED_HOST)
        self.flip_var = tk.BooleanVar(value=bool(settings.get("flip", False)))
        self.preview_var = tk.BooleanVar(value=False)
        self.thr_var = tk.IntVar(value=int(settings.get("threshold", 60)))
        self.fps_var = tk.IntVar(value=int(settings.get("fps", OLED_FPS)))
        self.oled_msg = tk.StringVar(value="Not connected")
        self.oled_btn = tk.StringVar(value="Connect")
        self._build_ui()

    # ------------------------------------------------------------------
    # layout
    # ------------------------------------------------------------------
    def _build_ui(self):
        self.grid_columnconfigure(0, weight=1)
        self.grid_rowconfigure(1, weight=1)

        # header with the RETURN button
        head = ctk.CTkFrame(self, fg_color="transparent")
        head.grid(row=0, column=0, sticky="ew", pady=(0, 5))
        pill(head, "←  Return", self._return, kind="dark", width=104, height=34, corner_radius=17).pack(side="left")
        ctk.CTkLabel(head, text="Test Eyes", font=font(20), text_color=TEXT).pack(side="left", padx=11)
        ctk.CTkLabel(head, textvariable=self.status, font=font(13), text_color=TEXT, fg_color=CARD,
                     corner_radius=15, height=30, anchor="w", padx=10).pack(side="right")

        body = ctk.CTkScrollableFrame(self, fg_color="transparent", scrollbar_button_color=GHOST,
                                      scrollbar_button_hover_color=MUTED)
        body.grid(row=1, column=0, sticky="nsew")
        body.grid_columnconfigure(2, weight=1)

        # ---------------- column 0: preview, actions, OLED ----------------
        c0 = ctk.CTkFrame(body, fg_color="transparent")
        c0.grid(row=0, column=0, sticky="n", padx=(0, 6))

        pcard = make_card(c0)
        pcard.pack(fill="x")
        frame = ctk.CTkFrame(pcard, fg_color="black", corner_radius=20)
        frame.pack(padx=8, pady=8)
        self.photo = tk.PhotoImage(width=self.pw, height=self.ph)
        self.preview = tk.Label(frame, image=self.photo, bg="black", bd=0, highlightthickness=0,
                                width=self.pw, height=self.ph)
        self.preview.pack(padx=6, pady=6)
        self.preview.bind("<Motion>", self._on_mouse)

        act = make_card(c0)
        act.pack(fill="x", pady=(6, 0))
        card_title(act, "Actions").pack(anchor="w", padx=11, pady=(8, 4))
        arow = ctk.CTkFrame(act, fg_color="transparent")
        arow.pack(fill="x", padx=7, pady=(0, 8))
        for i, (label, c) in enumerate([("👁 Blink", "blink"), ("😉 Wink", "wink"),
                                        ("🎲 Random", "random"), ("▶ Demo", "demo"), ("■ Stop", "stop")]):
            pill(arow, label, lambda c=c: self.cmd(c), kind="dark" if c == "demo" else "light",
                 width=10, height=30, corner_radius=15, font=font(12)).grid(row=0, column=i, padx=2, sticky="ew")
            arow.grid_columnconfigure(i, weight=1)

        oled = make_card(c0)
        oled.pack(fill="x", pady=(6, 0))
        card_title(oled, "OLED", sub="ESP32 over WiFi").pack(anchor="w", padx=11, pady=(8, 4))
        r0 = ctk.CTkFrame(oled, fg_color="transparent")
        r0.pack(fill="x", padx=8)
        host_entry = entry(r0, textvariable=self.host_var)
        host_entry.pack(side="left", fill="x", expand=True)
        host_entry.bind("<Return>", lambda e: self.toggle_oled())
        pill(r0, "", self.toggle_oled, kind="accent", textvariable=self.oled_btn, width=110).pack(side="left", padx=(5, 0))

        r1 = ctk.CTkFrame(oled, fg_color="transparent")
        r1.pack(fill="x", padx=8, pady=(6, 0))
        switch(r1, "Flip 180°", variable=self.flip_var).pack(side="left")
        switch(r1, "Preview as OLED", variable=self.preview_var).pack(side="right")

        r2 = ctk.CTkFrame(oled, fg_color="transparent")
        r2.pack(fill="x", padx=8, pady=(6, 0))
        ctk.CTkLabel(r2, text="Cut-off", width=60, anchor="w", font=font(13), text_color=TEXT).pack(side="left")
        self.thr_slider = ctk.CTkSlider(r2, from_=10, to=200, number_of_steps=190, width=150, height=16,
                                        progress_color=DARK, button_color=DARK, button_hover_color=DARK_HOVER,
                                        fg_color="#c9c8bf", command=lambda v: self.thr_var.set(int(float(v))))
        self.thr_slider.set(self.thr_var.get())
        self.thr_slider.pack(side="left", padx=2)
        ctk.CTkLabel(r2, textvariable=self.thr_var, width=34, font=font(12), text_color=MUTED).pack(side="left")

        r3 = ctk.CTkFrame(oled, fg_color="transparent")
        r3.pack(fill="x", padx=8, pady=(5, 0))
        ctk.CTkLabel(r3, text="FPS", width=60, anchor="w", font=font(13), text_color=TEXT).pack(side="left")
        self.fps_slider = ctk.CTkSlider(r3, from_=10, to=60, number_of_steps=50, width=150, height=16,
                                        progress_color=DARK, button_color=DARK, button_hover_color=DARK_HOVER,
                                        fg_color="#c9c8bf", command=lambda v: self.fps_var.set(int(float(v))))
        self.fps_slider.set(self.fps_var.get())
        self.fps_slider.pack(side="left", padx=2)
        ctk.CTkLabel(r3, textvariable=self.fps_var, width=34, font=font(12), text_color=MUTED).pack(side="left")

        r4 = ctk.CTkFrame(oled, fg_color="transparent")
        r4.pack(fill="x", padx=8, pady=(6, 0))
        pill(r4, "Test pattern", self.test_oled, kind="light", width=10, height=30, corner_radius=15,
             font=font(12)).pack(side="left", fill="x", expand=True, padx=(0, 2))
        pill(r4, "Clear", self.clear_oled, kind="light", width=10, height=30, corner_radius=15,
             font=font(12)).pack(side="left", fill="x", expand=True, padx=(2, 0))
        ctk.CTkLabel(oled, textvariable=self.oled_msg, wraplength=370, justify="left", anchor="w",
                     font=font(12), text_color=MUTED).pack(fill="x", padx=11, pady=(5, 8))

        # ---- sensor plot (MPU-6050) ----
        if _HAS_MPL and self.mpu is not None:
            sensor_card = make_card(c0)
            sensor_card.pack(fill="x", pady=(6, 0))
            card_title(sensor_card, "Sensor", sub="MPU-6050 accelerometer").pack(
                anchor="w", padx=11, pady=(8, 4))
            fig = Figure(figsize=(4.2, 1.4), dpi=80, facecolor=CARD)
            fig.subplots_adjust(left=0.12, right=0.95, top=0.88, bottom=0.20)
            self._mpu_ax = fig.add_subplot(111)
            self._mpu_ax.set_facecolor("#14181c")
            self._mpu_ax.tick_params(colors="#999999", labelsize=7)
            for sp in self._mpu_ax.spines.values():
                sp.set_color("#444444")
            self._mpu_ax.set_ylabel("g", fontsize=8, color="#999999")
            self._mpu_ax.set_ylim(-3, 3)
            self._mpu_lines = {
                "X": self._mpu_ax.plot([], [], color="#ff4444", linewidth=1, label="X")[0],
                "Y": self._mpu_ax.plot([], [], color="#44ff44", linewidth=1, label="Y")[0],
                "Z": self._mpu_ax.plot([], [], color="#4488ff", linewidth=1, label="Z")[0],
            }
            self._mpu_ax.legend(loc="upper left", fontsize=7, facecolor="#2a2d31",
                                edgecolor="#444", labelcolor="#cccccc")
            self._mpu_canvas = FigureCanvasTkAgg(fig, master=sensor_card)
            self._mpu_canvas.get_tk_widget().pack(fill="x", padx=8, pady=(2, 2))
            self._mpu_lbl = ctk.CTkLabel(sensor_card, text="Waiting for sensor data\u2026",
                                          font=font(12), text_color=MUTED, anchor="w")
            self._mpu_lbl.pack(fill="x", padx=11, pady=(0, 8))

        # ---------------- column 1: look, toggles, colours ----------------
        c1 = ctk.CTkFrame(body, fg_color="transparent")
        c1.grid(row=0, column=1, sticky="n", padx=(0, 6))

        look = make_card(c1)
        look.pack(fill="x")
        card_title(look, "Look").pack(anchor="w", padx=11, pady=(8, 4))
        grid = ctk.CTkFrame(look, fg_color="transparent")
        grid.pack(padx=11)
        pad_layout = [("↖", "nw"), ("↑", "n"), ("↗", "ne"),
                      ("←", "w"), ("●", "center"), ("→", "e"),
                      ("↙", "sw"), ("↓", "s"), ("↘", "se")]
        for i, (sym, d) in enumerate(pad_layout):
            pill(grid, sym, lambda d=d: self.cmd(f"look {d}"), kind="dark" if d == "center" else "light",
                 width=42, height=42, corner_radius=21, font=font(16)).grid(row=i // 3, column=i % 3, padx=2, pady=2)
        #switch(look, "Follow mouse", variable=self.follow).pack(anchor="w", padx=12, pady=(5, 10))

        tog = make_card(c1)
        tog.pack(fill="x", pady=(6, 0))
        card_title(tog, "Toggles").pack(anchor="w", padx=11, pady=(8, 4))
        for key in ["autoblink", "idle", "curiosity", "cyclops", "tint"]:
            var = tk.BooleanVar(value=self.estate[key])
            self.toggles[key] = var
            switch(tog, key.capitalize(), variable=var,
                   command=lambda k=key, v=var: self.cmd(f"{k} {'on' if v.get() else 'off'}")
                   ).pack(anchor="w", padx=12, pady=2)
        ctk.CTkFrame(tog, fg_color="transparent", height=8).pack()

        col = make_card(c1)
        col.pack(fill="x", pady=(6, 0))
        card_title(col, "Eye colour").pack(anchor="w", padx=11, pady=(8, 4))
        cg = ctk.CTkFrame(col, fg_color="transparent")
        cg.pack(padx=8)
        for i, (name, rgb) in enumerate(R.COLORS.items()):
            hexc = "#%02x%02x%02x" % rgb
            ctk.CTkButton(cg, text="", width=30, height=30, corner_radius=15, fg_color=hexc, hover_color=hexc,
                          border_width=2, border_color=WHITE,
                          command=lambda n=name: self.cmd(f"color {n}")).grid(row=i // 5, column=i % 5, padx=2, pady=2)
        pill(col, "Custom colour…", self.pick_color, kind="light", height=30, corner_radius=15,
             font=font(12)).pack(fill="x", padx=11, pady=(5, 10))

        # ---------------- column 2: emotions ----------------
        c2 = ctk.CTkFrame(body, fg_color="transparent")
        c2.grid(row=0, column=2, sticky="new")

        def emotion_card(title, names):
            card = make_card(c2)
            card.pack(fill="x", pady=(0, 6))
            card_title(card, title).pack(anchor="w", padx=11, pady=(8, 4))
            g = ctk.CTkFrame(card, fg_color="transparent")
            g.pack(fill="x", padx=7, pady=(0, 8))
            for i, name in enumerate(names):
                pill(g, f"{EMOJI.get(name, '')} {name.capitalize()}", lambda n=name: self.cmd(n),
                     width=10, height=30, corner_radius=15, font=font(13)).grid(
                    row=i // COLS, column=i % COLS, padx=2, pady=2, sticky="ew")
            for c in range(COLS):
                g.grid_columnconfigure(c, weight=1, uniform="emo")

        emotion_card("Basic emotions", R.BASIC)
        emotion_card("Creative emotions", R.EXTRA)

    # ------------------------------------------------------------------
    # page lifecycle (called by the launcher)
    # ------------------------------------------------------------------
    def set_host(self, host):
        if host:
            self.host_var.set(host)

    def get_settings(self):
        return {"host": self.host_var.get().strip(), "flip": bool(self.flip_var.get()),
                "threshold": int(self.thr_var.get()), "fps": int(self.fps_var.get())}

    def on_show(self):
        self._ep_visible = True
        self.last = time.perf_counter()
        if self.mpu is not None:
            self.mpu.start()
        if not self.oled.active:
            host = self.host_var.get().strip()
            if host:
                self.oled.connect(host)
                self.oled_btn.set("Disconnect")
            else:
                # Try auto-discovery
                def on_found(ip, info):
                    self.host_var.set(ip)
                    self.oled.connect(ip)
                    self.oled_btn.set("Disconnect")
                self.oled.discover(callback=on_found)
        if self._ep_job is None:
            self._ep_job = self.after(UI_MS, self._tick)

    def on_hide(self):
        """Leaving the page: stop drawing and stop sending (the server takes over the OLED)."""
        self._ep_visible = False
        if self._ep_job is not None:
            self.after_cancel(self._ep_job)
            self._ep_job = None
        self.oled.disconnect(blank=False)
        self.oled_btn.set("Connect")

    def shutdown(self):
        self.on_hide()
        self.oled.close()
        if self.mpu is not None:
            self.mpu.stop()

    def _return(self):
        if self.on_return:
            self.on_return()

    # ------------------------------------------------------------------
    # actions
    # ------------------------------------------------------------------
    def cmd(self, text):
        reply = R.run_command(self.eyes, text, self.estate)
        if reply is None:                                       # "quit" typed - just ignore here
            return
        if reply.strip():
            self.status.set(reply.strip())
        for k, v in self.toggles.items():                       # keep switches in sync
            v.set(self.estate[k])

    def _on_mouse(self, ev):
        w, h = max(1, self.preview.winfo_width()), max(1, self.preview.winfo_height())
        self._gaze = (max(-1.0, min(1.0, ev.x / w * 2 - 1)), max(-1.0, min(1.0, ev.y / h * 2 - 1)))

    def toggle_oled(self):
        if self.oled.active:
            self.oled.disconnect()
            self.oled_btn.set("Connect")
        else:
            self.oled.connect(self.host_var.get())
            self.oled_btn.set("Disconnect")

    @staticmethod
    def _make_test_surface():
        s = pygame.Surface((128, 64))
        s.fill((0, 0, 0))
        w = (255, 255, 255)
        pygame.draw.rect(s, w, (0, 0, 128, 64), 2)
        pygame.draw.line(s, w, (0, 0), (127, 63), 1)
        pygame.draw.line(s, w, (0, 63), (127, 0), 1)
        pygame.draw.rect(s, w, (4, 4, 14, 14))          # solid square top-left: shows rotation/flip
        return s

    def test_oled(self):
        if not self.oled.connected:
            self.oled_msg.set("Press Connect first, then Test")
            return
        self.test_until = time.perf_counter() + 3.0
        self.test_surf_blank = False
        self.oled_msg.set("Test pattern sent for 3 s: border, X and a square top-left")

    def clear_oled(self):
        if not self.oled.connected:
            self.oled_msg.set("Not connected")
            return
        self.oled.clear()
        self.test_until = time.perf_counter() + 2.0      # keep it blank for a moment
        self.test_surf_blank = True
        self.oled_msg.set("OLED cleared (eyes resume in 2 s)")

    def pick_color(self):
        rgb, hexc = colorchooser.askcolor(title="Pick eye colour")
        if hexc:
            self.cmd(f"color {hexc}")

    # ------------------------------------------------------------------
    # MPU-6050 shake
    # ------------------------------------------------------------------
    def _on_shake_thread(self):
        """Called from the receiver thread - sets a flag for the main thread."""
        self._shake_flag = True

    def _update_mpu_plot(self):
        """Redraw the accelerometer plot with the latest history."""
        hist = list(self.mpu.history)
        if not hist:
            return
        t0 = hist[0][0]
        ts = [h[0] - t0 for h in hist]
        sc = 16384.0
        xs = [h[1] / sc for h in hist]
        ys = [h[2] / sc for h in hist]
        zs = [h[3] / sc for h in hist]
        self._mpu_lines["X"].set_data(ts, xs)
        self._mpu_lines["Y"].set_data(ts, ys)
        self._mpu_lines["Z"].set_data(ts, zs)
        self._mpu_ax.set_xlim(ts[0], max(ts[-1], ts[0] + 0.1))
        self._mpu_canvas.draw_idle()
        ax, ay, az = self.mpu.latest[:3]
        self._mpu_lbl.configure(text="X: %.2fg   Y: %.2fg   Z: %.2fg" % (ax / sc, ay / sc, az / sc))

    # ------------------------------------------------------------------
    # main loop
    # ------------------------------------------------------------------
    def _show_frame(self, surf):
        big = pygame.transform.scale(surf, (self.pw, self.ph))
        self.photo.configure(data=b"P6 %d %d 255\n" % (self.pw, self.ph) + _surface_bytes(big))

    def _tick(self):
        self._ep_job = None
        if not self._ep_visible:
            return
        now = time.perf_counter()
        dt = min(now - self.last, 0.05)
        self.last = now

        if self.follow.get() and self._gaze:
            self.eyes.set_gaze(*self._gaze)

        R.tick_demo(self.eyes, self.estate, dt)
        self.eyes.update(dt)
        small = self.eyes.render()
        if now < self.test_until:                        # Test / Clear override the eyes briefly
            if self.test_surf_blank:
                small = pygame.Surface(small.get_size())
                small.fill((0, 0, 0))
            else:
                small = self.test_surf
        else:
            self.test_surf_blank = False

        shown = small
        if self.oled.msg_new:
            self.oled.msg_new = False
            self.oled_msg.set(self.oled.msg)
            if not self.oled.active:
                self.oled_btn.set("Connect")
        elif self.oled.connected and now >= self.test_until and now - self._cnt_t > 0.5:
            rate = (self.oled.sent - self._cnt_n) / (now - self._cnt_t) if self._cnt_t else 0
            self._cnt_t, self._cnt_n = now, self.oled.sent
            self.oled_msg.set("Connected to %s - sending %.0f fps (total %d)" % (self.oled.addr, rate, self.oled.sent))
        self.oled.fps = max(5, int(self.fps_var.get()))
        preview = self.preview_var.get()
        if preview or self.oled.due(now):
            frame = pack_frame(small, self.thr_var.get(), self.flip_var.get())
            if self.oled.due(now):
                self.oled.send(frame, now)
            if preview:
                shown = unpack_frame(frame)

        self._show_frame(shown)

        # ---- MPU-6050 update ----
        if self.mpu is not None and self.mpu.active:
            if self._shake_flag:
                self._shake_flag = False
                self.cmd("dizzy")
                if self._shake_revert:
                    self.after_cancel(self._shake_revert)
                self._shake_revert = self.after(4000, lambda: self.cmd("neutral"))
            self._mpu_tick += 1
            if hasattr(self, "_mpu_canvas") and self._mpu_tick % 4 == 0:
                self._update_mpu_plot()

        self._ep_job = self.after(UI_MS, self._tick)


if __name__ == "__main__":                                      # stand-alone test of the page
    ctk.set_appearance_mode("light")
    root = ctk.CTk(fg_color=SCREEN)
    root.title("Test Eyes")
    root.geometry("1200x800")
    panel = EyesPanel(root, on_return=root.destroy)
    panel.pack(fill="both", expand=True, padx=10, pady=10)
    panel.on_show()
    root.protocol("WM_DELETE_WINDOW", lambda: (panel.shutdown(), root.destroy()))
    root.mainloop()
