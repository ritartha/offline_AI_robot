# -*- coding: utf-8 -*-
"""
eyes_panel.py - the "Test Eyes" page (roboeyes_gui.py as a panel inside pi_control.py)

Everything from roboeyes_gui.py is here - emotion buttons, look pad, toggles,
colours, demo - but the eyes are drawn INSIDE the page (no separate pygame
window) and a "Return" button hands control back to the launcher.
It also streams every frame to the OLED over WiFi (UDP), like roboeyes_gui.py.

Needs roboeyes_emotions.py in the same folder.
Requires:  pip install pygame      Optional: pip install numpy (faster frame packing)

You can also run this file on its own to try the page:   python eyes_panel.py
"""
import os
import socket
import threading
import time
import tkinter as tk
from tkinter import colorchooser, ttk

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

EMOJI = {
    "neutral": "😐", "smile": "😊", "laugh": "😂", "angry": "😠", "tired": "🥱",
    "sad": "😢", "surprised": "😲", "scared": "😨", "confused": "😕", "sleep": "😴",
    "love": "😍", "flirt": "😉", "starstruck": "🤩", "dizzy": "😵‍💫", "dead": "💀",
    "cry": "😭", "nervous": "😅", "suspicious": "🤨", "smug": "😏", "evil": "😈",
    "rage": "🤬", "meh": "😑", "bliss": "☺️", "music": "🎵", "thinking": "🤔",
    "alert": "❗", "shy": "🙈", "glitch": "👾", "boot": "⚡", "eyeroll": "🙄",
}
COLS = 4                         # emotion buttons per row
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
                # Try broadcast and common subnet addresses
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
class EyesPanel(ttk.Frame):
    def __init__(self, parent, on_return=None, settings=None):
        super().__init__(parent)
        settings = settings or {}
        self.on_return = on_return

        # ---- pygame draws into memory only ----
        if not pygame.get_init():
            pygame.init()
        if pygame.display.get_surface() is None:
            pygame.display.set_mode((1, 1))
        self.eyes = R.RoboEyes()
        self.pw, self.ph = self.eyes.sw * PREVIEW_SCALE, self.eyes.sh * PREVIEW_SCALE

        self.state = {"autoblink": True, "idle": False, "curiosity": False, "cyclops": False,
                      "tint": True, "color": R.CYAN, "demo": False, "demo_i": 0, "demo_t": 0.0}
        self.eyes.set_autoblink(True, 3, 2)
        self.oled = OledLink()
        self.test_until = 0.0
        self.test_surf_blank = False
        self.test_surf = self._make_test_surface()
        self._cnt_t = 0.0
        self._cnt_n = 0
        self._gaze = None
        self._visible = False
        self._job = None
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
        pad = dict(padx=6, pady=4)
        self.columnconfigure(1, weight=1)

        # header with the RETURN button
        head = ttk.Frame(self)
        head.grid(row=0, column=0, columnspan=2, sticky="ew", **pad)
        ttk.Button(head, text="←  RETURN", width=14, command=self._return).pack(side="left")
        ttk.Label(head, text="Test Eyes", font=("TkDefaultFont", 13, "bold")).pack(side="left", padx=14)

        # ---------------- left column ----------------
        left = ttk.Frame(self)
        left.grid(row=1, column=0, sticky="n", **pad)

        self.photo = tk.PhotoImage(width=self.pw, height=self.ph)
        self.preview = tk.Label(left, image=self.photo, bg="black", bd=2, relief="sunken",
                                width=self.pw, height=self.ph)
        self.preview.pack()
        self.preview.bind("<Motion>", self._on_mouse)

        act = ttk.LabelFrame(left, text="Actions")
        act.pack(fill="x", pady=(6, 0))
        for i, (label, c) in enumerate([("👁 Blink", "blink"), ("😉 Wink", "wink"),
                                        ("🎲 Random", "random"), ("▶ Demo", "demo"),
                                        ("■ Stop", "stop")]):
            ttk.Button(act, text=label, width=8, command=lambda c=c: self.cmd(c)).grid(
                row=0, column=i, padx=2, pady=2, sticky="ew")
            act.columnconfigure(i, weight=1)

        mid = ttk.Frame(left)
        mid.pack(fill="x", pady=(6, 0))

        look = ttk.LabelFrame(mid, text="Look")
        look.pack(side="left", fill="y")
        pad_layout = [("↖", "nw"), ("↑", "n"), ("↗", "ne"),
                      ("←", "w"), ("●", "center"), ("→", "e"),
                      ("↙", "sw"), ("↓", "s"), ("↘", "se")]
        for i, (sym, d) in enumerate(pad_layout):
            ttk.Button(look, text=sym, width=3,
                       command=lambda d=d: self.cmd(f"look {d}")).grid(row=i // 3, column=i % 3, padx=2, pady=2)
        ttk.Checkbutton(look, text="Follow mouse", variable=self.follow).grid(
            row=3, column=0, columnspan=3, pady=(4, 2))

        right = ttk.Frame(mid)
        right.pack(side="left", fill="both", expand=True, padx=(6, 0))
        tog = ttk.LabelFrame(right, text="Toggles")
        tog.pack(fill="x")
        for i, key in enumerate(["autoblink", "idle", "curiosity", "cyclops", "tint"]):
            var = tk.BooleanVar(value=self.state[key])
            self.toggles[key] = var
            ttk.Checkbutton(tog, text=key.capitalize(), variable=var,
                            command=lambda k=key, v=var: self.cmd(f"{k} {'on' if v.get() else 'off'}")
                            ).grid(row=i // 2, column=i % 2, sticky="w", padx=6, pady=1)
        col = ttk.LabelFrame(right, text="Eye colour")
        col.pack(fill="x", pady=(6, 0))
        for i, (name, rgb) in enumerate(R.COLORS.items()):
            hexc = "#%02x%02x%02x" % rgb
            fg = "black" if sum(rgb) > 380 else "white"
            tk.Button(col, text="", bg=hexc, fg=fg, width=3, relief="raised",
                      command=lambda n=name: self.cmd(f"color {n}")).grid(
                row=i // 5, column=i % 5, padx=2, pady=2)
        ttk.Button(col, text="Custom…", command=self.pick_color).grid(row=2, column=0, columnspan=3, pady=2)

        # OLED
        oled = ttk.LabelFrame(left, text="OLED (ESP32)")
        oled.pack(fill="x", pady=(6, 0))
        ttk.Label(oled, text="Address:").grid(row=0, column=0, padx=(6, 2), pady=3)
        host_entry = ttk.Entry(oled, textvariable=self.host_var, width=20)
        host_entry.grid(row=0, column=1, padx=2, pady=3)
        host_entry.bind("<Return>", lambda e: self.toggle_oled())
        ttk.Button(oled, textvariable=self.oled_btn, width=11, command=self.toggle_oled).grid(
            row=0, column=2, padx=4, pady=3)
        ttk.Checkbutton(oled, text="Flip 180°", variable=self.flip_var).grid(row=1, column=0, columnspan=2, sticky="w", padx=6)
        ttk.Checkbutton(oled, text="Preview as OLED (black & white)", variable=self.preview_var).grid(
            row=1, column=1, columnspan=2, sticky="e", padx=6)
        ttk.Label(oled, text="Cut-off:").grid(row=2, column=0, sticky="e", padx=(6, 2))
        ttk.Scale(oled, from_=10, to=200, orient="horizontal", variable=self.thr_var, length=150,
                  command=lambda v: self.thr_var.set(int(float(v)))).grid(row=2, column=1, sticky="w")
        ttk.Label(oled, text="FPS:").grid(row=3, column=0, sticky="e", padx=(6, 2))
        ttk.Scale(oled, from_=10, to=60, orient="horizontal", variable=self.fps_var, length=150,
                  command=lambda v: self.fps_var.set(int(float(v)))).grid(row=3, column=1, sticky="w")
        ttk.Label(oled, textvariable=self.fps_var, width=3).grid(row=3, column=2, sticky="w")
        btns = ttk.Frame(oled)
        btns.grid(row=2, column=2, sticky="w", padx=4)
        ttk.Button(btns, text="Test", width=6, command=self.test_oled).pack(side="left", padx=(0, 3))
        ttk.Button(btns, text="Clear", width=6, command=self.clear_oled).pack(side="left")
        ttk.Label(oled, textvariable=self.oled_msg, wraplength=380, justify="left").grid(
            row=4, column=0, columnspan=3, sticky="w", padx=6, pady=(2, 4))

        # ---- sensor plot (MPU-6050) ----
        if _HAS_MPL and self.mpu is not None:
            sensor = ttk.LabelFrame(left, text="Sensor (MPU-6050)")
            sensor.pack(fill="x", pady=(6, 0))
            fig = Figure(figsize=(4.2, 1.4), dpi=80, facecolor="#f0f0f0")
            fig.subplots_adjust(left=0.12, right=0.95, top=0.88, bottom=0.20)
            self._mpu_ax = fig.add_subplot(111)
            self._mpu_ax.set_facecolor("#1a1d21")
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
            self._mpu_canvas = FigureCanvasTkAgg(fig, master=sensor)
            self._mpu_canvas.get_tk_widget().pack(fill="x", padx=4, pady=(2, 2))
            self._mpu_lbl = ttk.Label(sensor, text="Waiting for sensor data\u2026",
                                       font=("TkDefaultFont", 8))
            self._mpu_lbl.pack(fill="x", padx=6, pady=(0, 4))

        # ---------------- right column: emotions ----------------
        emo = ttk.Frame(self)
        emo.grid(row=1, column=1, sticky="nsew", **pad)

        def emotion_buttons(parent, names):
            for i, name in enumerate(names):
                ttk.Button(parent, text=f"{EMOJI.get(name, '')} {name.capitalize()}", width=13,
                           command=lambda n=name: self.cmd(n)).grid(
                    row=i // COLS, column=i % COLS, padx=2, pady=2, sticky="ew")
            for c in range(COLS):
                parent.columnconfigure(c, weight=1)

        basic = ttk.LabelFrame(emo, text="Basic emotions")
        basic.pack(fill="x")
        emotion_buttons(basic, R.BASIC)
        extra = ttk.LabelFrame(emo, text="Creative emotions")
        extra.pack(fill="x", pady=(6, 0))
        emotion_buttons(extra, R.EXTRA)

        ttk.Label(self, textvariable=self.status, relief="sunken", anchor="w").grid(
            row=2, column=0, columnspan=2, sticky="ew", padx=6, pady=(2, 6))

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
        self._visible = True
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
        if self._job is None:
            self._job = self.after(UI_MS, self._tick)

    def on_hide(self):
        """Leaving the page: stop drawing and stop sending (the server takes over the OLED)."""
        self._visible = False
        if self._job is not None:
            self.after_cancel(self._job)
            self._job = None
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
        reply = R.run_command(self.eyes, text, self.state)
        if reply is None:                                       # "quit" typed - just ignore here
            return
        if reply.strip():
            self.status.set(reply.strip())
        for k, v in self.toggles.items():                       # keep checkboxes in sync
            v.set(self.state[k])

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
        self._job = None
        if not self._visible:
            return
        now = time.perf_counter()
        dt = min(now - self.last, 0.05)
        self.last = now

        if self.follow.get() and self._gaze:
            self.eyes.set_gaze(*self._gaze)

        R.tick_demo(self.eyes, self.state, dt)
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

        self._job = self.after(UI_MS, self._tick)


if __name__ == "__main__":                                      # stand-alone test of the page
    root = tk.Tk()
    root.title("Test Eyes")
    panel = EyesPanel(root, on_return=root.destroy)
    panel.pack(fill="both", expand=True)
    panel.on_show()
    root.protocol("WM_DELETE_WINDOW", lambda: (panel.shutdown(), root.destroy()))
    root.mainloop()
