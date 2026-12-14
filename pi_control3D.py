# -*- coding: utf-8 -*-
"""
pi_control3D.py - Mr. Pi control centre (CustomTkinter edition) + 3D MPU-6050 viewer

  Setup    1. The ESP32 is auto-detected and connected (or pick the COM port by hand; replaces the Arduino Serial Monitor).
           2. Choose your WiFi network from the list, type the password, "Connect WiFi".
           3. Press START SERVER to run chat_eyes_stream.py.
  Chat     Talk to Pi right here - no browser needed (needs the server running).
  Test Eyes  Try every emotion on the OLED.
  Console  The ESP32's messages and the server log.
  3D Model Load an .fbx / .dae / .obj model; it is rotated live by the MPU-6050 on the ESP32
           (three.js running in an embedded browser view).

Put this file in the SAME folder as   eyes_panel_ctk.py, roboeyes_emotions.py
and chat_eyes_stream.py, then run:

    pip install customtkinter pyserial pygame        (numpy is optional, makes the eyes smoother)
    pip install tkwebview2                           (embeds the 3D view in the window; Windows + Edge WebView2)
    python pi_control3D.py

The ESP32 (pi_eyes_stream.ino) sends the MPU-6050 over WiFi as binary UDP packets to port 4211; they are received by
mpu_receiver.py, shared with the Test Eyes tab. Text lines over USB (115200 baud) also work, e.g.
    ax:0.12 ay:-0.03 az:9.78 gx:0.001 gy:0.002 gz:-0.001
(see parse_imu_line() below for every accepted format).
The first start of the 3D tab downloads three.js from jsDelivr into ./web_cache (then it works offline).
"""
import collections
import json
import math
import mimetypes
import os
import queue
import re
import socket
import subprocess
import sys
import threading
import time
import tkinter as tk
import urllib.request
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from tkinter import filedialog, messagebox
from urllib.parse import quote, unquote, urlsplit

try:
    from PIL import Image
except ImportError:
    Image = None

try:
    import serial
    from serial.tools import list_ports
except ImportError:
    serial = None
    list_ports = None

# the UI library + theme live in eyes_panel_ctk.py; if anything is missing main() explains it
UI_IMPORT_ERROR = None
try:
    from eyes_panel_ctk import (ctk, EyesPanel, BEZEL, SCREEN, CARD, WHITE, DARK, DARK_HOVER, ACCENT, GHOST,
                                MUTED, TEXT, LINE, GREY, ORANGE, GREEN, RED, BLUE,
                                font, make_card, pill, card_title, entry, switch)
except ImportError as _e:
    UI_IMPORT_ERROR = _e

HERE = os.path.dirname(os.path.abspath(__file__))
SETTINGS_FILE = os.path.join(HERE, "pi_control_settings.json")     # same file as before: your settings carry over
SERVER_SCRIPT = "chat_eyes_stream.py"
SERVER_URL = "http://127.0.0.1:8000"                               # the chat window talks to the server here
BAUD = 115200
AUTO_SCAN_MS = 2000          # how often we look for an ESP32 while not connected
AUTO_RETRY_S = 10            # wait this long before retrying a port that failed to open

# USB vendor IDs of the usual ESP32 dev-board bridges
ESP_VIDS = {
    0x10C4: "Silicon Labs CP210x",
    0x1A86: "WCH CH340/CH9102",
    0x0403: "FTDI",
    0x303A: "Espressif native USB",
}
ESP_WORDS = ("cp210", "ch340", "ch910", "ftdi", "esp32", "espressif", "usb to uart", "usb-serial", "usb serial")

# lines printed by pi_eyes_stream.ino
NET_RE = re.compile(r"^\s*(\d+)\)\s(.*)\s{3}\((-?\d+) dBm, (open|secured)\)\s*$")
IP_RE = re.compile(r"IP(?: address)?:\s*(\d+\.\d+\.\d+\.\d+)")

# brighter versions of the status colours for the dark bar at the bottom
DOCK_COLORS = {GREY: "#9a9d97", ORANGE: "#ffb14a", GREEN: "#6be37f", RED: "#ff7b6e", BLUE: "#7ab8ff"} \
    if UI_IMPORT_ERROR is None else {}

ROBO_IMAGE = os.path.join(HERE, "BitsAndVoltsLogo.png")   # the Bits & Volts logo
ROBO_DP = os.path.join(HERE, "RoboDP.png")        # Mr. Pi DP

CREATOR = {"name": "Ritartha Chaki",
           "github": "https://github.com/ritartha",
           "email": "ritartha@gmail.com"}

NAV = [("setup", "⚙  Setup"), ("chat", "💬  Chat"), ("eyes", "👁  Test Eyes"), ("imu", "🎲  3D Model"),
       ("console", "▤  Console")]

# ---- 3D viewer ----
VIEWER_PORT = 8765                                   # local page server (127.0.0.1 only); a free port is used if busy
IMU_UDP_PORT = 4211                                  # the board may also send MPU lines here over WiFi
THREE_VERSION = "0.160.0"
THREE_CDN = "https://cdn.jsdelivr.net/npm/three@%s/" % THREE_VERSION
WEB_CACHE = os.path.join(HERE, "web_cache")          # three.js is downloaded here once
MODEL_EXTS = (".fbx", ".dae", ".obj")
# name -> (angle unit, divider). "raw" = the MPU-6050's integer readings at the given full-scale range
GYRO_UNITS = {
    "deg/s": ("deg", 1.0),
    "rad/s": ("rad", 1.0),
    "raw ±250°/s": ("deg", 131.0),
    "raw ±500°/s": ("deg", 65.5),
    "raw ±1000°/s": ("deg", 32.8),
    "raw ±2000°/s": ("deg", 16.4),
}
IMU_MODE_NAMES = {"raw": "accel + gyro", "euler": "roll / pitch / yaw", "quat": "quaternion", "demo": "demo motion"}


def short(text, n=20):
    text = text or "—"
    return text if len(text) <= n else text[:n - 1] + "…"


# ======================================================================
# 3D viewer support: MPU-6050 parsing + sensor fusion, and the little web server behind the 3D tab
# ======================================================================
_NUM = r"[-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?"
_KV_RE = re.compile(r"([A-Za-z_][A-Za-z0-9_.]*)\s*[:=]\s*(%s)" % _NUM)
_PREFIX_RE = re.compile(r"^\s*(?:mpu6050|mpu|imu|data)\s*[:,]\s*", re.I)


def _build_alias():
    a = {}
    for ch in "xyz":
        for p in ("a", "ac", "acc", "acl", "accel", "acceleration", "accelerometer"):
            a[p + ch] = "a" + ch
        for p in ("g", "gy", "gyr", "gyro", "gyroscope", "rot", "rotation"):
            a[p + ch] = "g" + ch
    a.update({"roll": "roll", "pitch": "pitch", "yaw": "yaw",
              "qw": "qw", "qx": "qx", "qy": "qy", "qz": "qz",
              "q0": "qw", "q1": "qx", "q2": "qy", "q3": "qz",
              "quatw": "qw", "quatx": "qx", "quaty": "qy", "quatz": "qz"})
    return a


IMU_ALIAS = _build_alias()
IMU_WRAPPERS = ("mpu6050", "mpu", "imu", "data", "raw")


def _norm_key(k):
    return re.sub(r"[^a-z0-9]", "", str(k).lower())


def _flatten(obj, prefix, out):
    """Flatten parsed JSON into {normalised_key: float}."""
    if isinstance(obj, dict):
        for k, v in obj.items():
            _flatten(v, prefix + _norm_key(k), out)
    elif isinstance(obj, (list, tuple)):
        n = len(obj)
        if prefix in ("q", "quat", "quaternion") and n == 4:
            names = ("qw", "qx", "qy", "qz")
        elif prefix in ("rpy", "euler") and n == 3:
            names = ("roll", "pitch", "yaw")
        elif n == 3:
            names = tuple(prefix + c for c in "xyz")
        elif n == 6 and prefix in IMU_WRAPPERS:
            names = ("ax", "ay", "az", "gx", "gy", "gz")
        else:
            return
        for name, v in zip(names, obj):
            if isinstance(v, (int, float)) and not isinstance(v, bool):
                out[name] = float(v)
    elif isinstance(obj, (int, float)) and not isinstance(obj, bool):
        out[prefix] = float(obj)


def parse_imu_line(line):
    """One line from the board -> a sample dict, or None if it is not MPU data.

    Understood (one sample per line):
      JSON         {"ax":..,"ay":..,"az":..,"gx":..,"gy":..,"gz":..}   {"roll":..,"pitch":..,"yaw":..}   {"q":[w,x,y,z]}
      key:value    ax:0.1 ay:0.0 az:9.8 gx:0.01 gy:0 gz:0     AcX=123, AcY=...     Roll: 3.2 Pitch: -1 Yaw: 90
      numbers      3 numbers = roll,pitch,yaw (deg)   4 = quaternion w,x,y,z   6 = ax,ay,az,gx,gy,gz
                   (optionally starting with MPU: / IMU: / DATA:)
    If a line holds more than one kind, quaternion wins over roll/pitch/yaw, which wins over raw accel/gyro.
    """
    if not line or len(line) > 600:
        return None
    s = line.strip()
    vals = {}
    if s.startswith("{"):
        try:
            _flatten(json.loads(s), "", vals)
        except ValueError:
            return None
        keys = {}
        for k, v in vals.items():
            c = IMU_ALIAS.get(k)
            if c is None:
                for pre in IMU_WRAPPERS:
                    if k.startswith(pre) and k[len(pre):] in IMU_ALIAS:
                        c = IMU_ALIAS[k[len(pre):]]
                        break
            if c:
                keys[c] = v
    else:
        keys = {}
        for name, v in _KV_RE.findall(s):
            c = IMU_ALIAS.get(_norm_key(name))
            if c:
                keys[c] = float(v)
        if not keys:
            body = _PREFIX_RE.sub("", s)
            parts = [p for p in re.split(r"[,;\s]+", body) if p]
            if len(parts) in (3, 4, 6):
                try:
                    nums = [float(p) for p in parts]
                except ValueError:
                    return None
                if not all(math.isfinite(n) for n in nums):
                    return None
                if len(nums) == 3:
                    keys = dict(zip(("roll", "pitch", "yaw"), nums))
                elif len(nums) == 4:
                    keys = dict(zip(("qw", "qx", "qy", "qz"), nums))
                else:
                    keys = dict(zip(("ax", "ay", "az", "gx", "gy", "gz"), nums))
    if not keys or not all(math.isfinite(v) for v in keys.values()):
        return None
    if all(k in keys for k in ("qw", "qx", "qy", "qz")):
        return {"kind": "quat", "q": (keys["qw"], keys["qx"], keys["qy"], keys["qz"])}
    if "roll" in keys and "pitch" in keys:
        return {"kind": "euler", "rpy": (keys["roll"], keys["pitch"], keys.get("yaw", 0.0))}
    if all(k in keys for k in ("ax", "ay", "az")):
        g = tuple(keys[k] for k in ("gx", "gy", "gz")) if all(k in keys for k in ("gx", "gy", "gz")) else None
        return {"kind": "raw", "a": (keys["ax"], keys["ay"], keys["az"]), "g": g}
    return None


# --- quaternion helpers: (w, x, y, z); the "earth" frame is x forward, y left, z up (what the chip sees when flat) ---
def _q_mul(a, b):
    aw, ax, ay, az = a
    bw, bx, by, bz = b
    return (aw * bw - ax * bx - ay * by - az * bz,
            aw * bx + ax * bw + ay * bz - az * by,
            aw * by - ax * bz + ay * bw + az * bx,
            aw * bz + ax * by - ay * bx + az * bw)


def _q_conj(q):
    return (q[0], -q[1], -q[2], -q[3])


def _q_norm(q):
    n = math.sqrt(q[0] * q[0] + q[1] * q[1] + q[2] * q[2] + q[3] * q[3])
    return (1.0, 0.0, 0.0, 0.0) if n < 1e-12 else (q[0] / n, q[1] / n, q[2] / n, q[3] / n)


def _euler_to_q(r, p, y):
    """roll (x), pitch (y), yaw (z) in radians, applied as q = Rz(yaw) * Ry(pitch) * Rx(roll)."""
    cr, sr = math.cos(r / 2), math.sin(r / 2)
    cp, sp = math.cos(p / 2), math.sin(p / 2)
    cy, sy = math.cos(y / 2), math.sin(y / 2)
    return (cr * cp * cy + sr * sp * sy,
            sr * cp * cy - cr * sp * sy,
            cr * sp * cy + sr * cp * sy,
            cr * cp * sy - sr * sp * cy)


def _q_to_euler(q):
    w, x, y, z = q
    roll = math.atan2(2 * (w * x + y * z), 1 - 2 * (x * x + y * y))
    pitch = math.asin(max(-1.0, min(1.0, 2 * (w * y - z * x))))
    yaw = math.atan2(2 * (w * z + x * y), 1 - 2 * (y * y + z * z))
    return roll, pitch, yaw


def _madgwick(q, gyro, acc, beta, dt):
    """One Madgwick IMU (gyro + accelerometer) step. q = sensor->earth, gyro in rad/s, acc any unit.
    The gyro moves q first, then the accelerometer correction is applied at the new pose."""
    q0, q1, q2, q3 = q
    gx, gy, gz = gyro
    q0, q1, q2, q3 = _q_norm((q0 + 0.5 * (-q1 * gx - q2 * gy - q3 * gz) * dt,
                              q1 + 0.5 * (q0 * gx + q2 * gz - q3 * gy) * dt,
                              q2 + 0.5 * (q0 * gy - q1 * gz + q3 * gx) * dt,
                              q3 + 0.5 * (q0 * gz + q1 * gy - q2 * gx) * dt))
    ax, ay, az = acc
    n = math.sqrt(ax * ax + ay * ay + az * az)
    if n < 1e-9 or beta <= 0:
        return (q0, q1, q2, q3)
    ax, ay, az = ax / n, ay / n, az / n
    f1 = 2 * (q1 * q3 - q0 * q2) - ax
    f2 = 2 * (q0 * q1 + q2 * q3) - ay
    f3 = 2 * (0.5 - q1 * q1 - q2 * q2) - az
    s0 = -2 * q2 * f1 + 2 * q1 * f2
    s1 = 2 * q3 * f1 + 2 * q0 * f2 - 4 * q1 * f3
    s2 = -2 * q0 * f1 + 2 * q3 * f2 - 4 * q2 * f3
    s3 = 2 * q1 * f1 + 2 * q2 * f2
    sn = math.sqrt(s0 * s0 + s1 * s1 + s2 * s2 + s3 * s3)
    if sn < 1e-12:
        return (q0, q1, q2, q3)
    k = beta * dt / sn
    return _q_norm((q0 - k * s0, q1 - k * s1, q2 - k * s2, q3 - k * s3))


class ImuProcessor:
    """Turns MPU-6050 samples (raw accel+gyro, roll/pitch/yaw, or a quaternion) into the orientation shown in the
    3D tab. Thread safe: serial reader, UDP listener and the Tk thread may all feed it."""

    BETA = 0.08                      # Madgwick gain: higher = trusts the accelerometer more
    PUBLISH_DT = 1 / 60.0            # at most ~60 updates per second go to the viewer

    def __init__(self, publish=None):
        self.publish = publish       # callable(dict), thread safe
        self.lock = threading.Lock()
        self.gyro_unit = "deg/s"
        self.use_yaw = True
        self.invert = [False, False, False]      # roll, pitch, yaw
        self.q = (1.0, 0.0, 0.0, 0.0)            # sensor -> earth
        self.ref_inv = (1.0, 0.0, 0.0, 0.0)      # zero / tare reference
        self.has_data = False
        self.mode = ""
        self.last_t = 0.0
        self.count = 0
        self.times = collections.deque(maxlen=512)
        self.rpy = (0.0, 0.0, 0.0)
        self._fq = None              # filter state for raw mode
        self._last_raw_t = None
        self._last_pub = 0.0
        self._bias = (0.0, 0.0, 0.0)  # gyro bias, rad/s
        self._calib = None

    # ---- options ----
    def set_options(self, gyro_unit=None, use_yaw=None, invert=None):
        with self.lock:
            if gyro_unit is not None and gyro_unit in GYRO_UNITS and gyro_unit != self.gyro_unit:
                self.gyro_unit = gyro_unit
                self._bias = (0.0, 0.0, 0.0)     # a bias measured in other units is meaningless
            if use_yaw is not None:
                self.use_yaw = bool(use_yaw)
            if invert is not None:
                self.invert = [bool(v) for v in invert]
        self._publish_now()

    # ---- input ----
    def feed_line(self, line, t=None):
        """True if the line was MPU data (and has been consumed)."""
        s = parse_imu_line(line)
        if s is None:
            return False
        self.feed_sample(s, t)
        return True

    def feed_sample(self, s, t=None, source=None):
        t = time.perf_counter() if t is None else t
        out = None
        with self.lock:
            kind = s["kind"]
            if kind == "raw":
                self.q = self._fuse(s, t)
            else:
                self._fq = None
                self._last_raw_t = None
                if kind == "quat":
                    self.q = _q_norm(s["q"])
                else:
                    r, p, y = s["rpy"]
                    self.q = _euler_to_q(math.radians(r), math.radians(p), math.radians(y))
            self.has_data = True
            self.mode = source or kind
            self.last_t = t
            self.times.append(t)
            self.count += 1
            if t - self._last_pub >= self.PUBLISH_DT:
                self._last_pub = t
                out = self._output_locked()
        if out is not None and self.publish:
            self.publish(out)

    def _fuse(self, s, t):
        ax, ay, az = s["a"]
        if self._fq is None:                                     # start from the gravity direction, no slow converge
            roll = math.atan2(ay, az)
            pitch = math.atan2(-ax, math.hypot(ay, az))
            self._fq = _euler_to_q(roll, pitch, 0.0)
            self._last_raw_t = t
            return self._fq
        kind, scale = ("deg", 1.0) if s.get("g_deg") else GYRO_UNITS[self.gyro_unit]
        g = s.get("g") or (0.0, 0.0, 0.0)
        g = [v / scale for v in g]
        if kind == "deg":
            g = [math.radians(v) for v in g]
        if self._calib is not None:                              # collecting the gyro offset: device must be still
            c = self._calib
            for i in range(3):
                c["sum"][i] += g[i]
            c["n"] += 1
            if t >= c["end"]:
                if c["n"]:
                    self._bias = tuple(v / c["n"] for v in c["sum"])
                self._calib = None
            g = [0.0, 0.0, 0.0]
        else:
            g = [g[i] - self._bias[i] for i in range(3)]
        dt = t - self._last_raw_t
        self._last_raw_t = t
        if dt <= 0 or dt > 0.5:
            dt = 0.0
        self._fq = _madgwick(self._fq, g, (ax, ay, az), self.BETA, dt)
        return self._fq

    # ---- output ----
    def _output_locked(self):
        qo = _q_mul(self.ref_inv, self.q)
        r, p, y = _q_to_euler(qo)
        if (not self.use_yaw) or any(self.invert):
            if not self.use_yaw:
                y = 0.0
            if self.invert[0]:
                r = -r
            if self.invert[1]:
                p = -p
            if self.invert[2]:
                y = -y
            qo = _euler_to_q(r, p, y)
        self.rpy = (math.degrees(r), math.degrees(p), math.degrees(y))
        w, x, yy, z = qo
        # earth (x fwd, y left, z up) -> three.js (x right, y up, z towards the viewer):  (x, y, z) -> (x, z, -y)
        # so the chip's X axis is the model's X, the chip's Z (up) is the model's Y (up), the chip's Y is the model's -Z
        return {"q": [round(x, 5), round(z, 5), round(-yy, 5), round(w, 5)],
                "rpy": [round(v, 1) for v in self.rpy], "hz": self._hz_locked(time.perf_counter())}

    def _hz_locked(self, now):
        return sum(1 for x in self.times if now - x <= 1.0)

    def _publish_now(self):
        if self.has_data and self.publish:
            with self.lock:
                out = self._output_locked()
            self.publish(out)

    # ---- user actions ----
    def zero_yaw(self):
        """Make the current heading the new 'forward' (pitch and roll stay as they are)."""
        with self.lock:
            if not self.has_data:
                return False
            _, _, yaw = _q_to_euler(self.q)
            self.ref_inv = _euler_to_q(0.0, 0.0, -yaw)
        self._publish_now()
        return True

    def tare(self):
        """Make the current pose the model's rest pose."""
        with self.lock:
            if not self.has_data:
                return False
            self.ref_inv = _q_conj(self.q)
        self._publish_now()
        return True

    def calibrate_gyro(self, seconds=2.0):
        with self.lock:
            self._calib = {"end": time.perf_counter() + seconds, "sum": [0.0, 0.0, 0.0], "n": 0}

    def snapshot(self):
        now = time.perf_counter()
        with self.lock:
            return {"active": self.has_data and now - self.last_t < 1.5, "hz": self._hz_locked(now),
                    "mode": self.mode, "rpy": self.rpy, "calibrating": self._calib is not None}


class ViewerServer:
    """Serves the three.js page, caches three.js locally, serves the chosen 3D model and streams the orientation
    to the page (Server-Sent Events). Listens on 127.0.0.1 only."""

    def __init__(self, on_request):
        self.on_request = on_request              # callable(str): "pick" / "zero_yaw" / "tare" / "calibrate" (thread safe)
        self.httpd = None
        self.port = 0
        self.clients = []
        self.clients_lock = threading.Lock()
        self.lib_lock = threading.Lock()
        self.model = None
        self.model_dir = None
        self._ver = 0
        self.last_imu = None

    def start(self):
        if self.httpd is not None:
            return True
        handler = self._make_handler()
        for port in (VIEWER_PORT, 0):
            try:
                self.httpd = ThreadingHTTPServer(("127.0.0.1", port), handler)
                break
            except OSError:
                continue
        if self.httpd is None:
            return False
        self.port = self.httpd.server_address[1]
        threading.Thread(target=self.httpd.serve_forever, daemon=True, name="viewer-http").start()
        return True

    def stop(self):
        httpd, self.httpd = self.httpd, None
        if httpd is not None:
            threading.Thread(target=httpd.shutdown, daemon=True).start()
            try:
                httpd.server_close()
            except OSError:
                pass

    @property
    def url(self):
        return "http://127.0.0.1:%d/" % self.port

    # ---- events to the page ----
    @staticmethod
    def _frame(event, data):
        return ("event: %s\ndata: %s\n\n" % (event, json.dumps(data, separators=(",", ":")))).encode("utf-8")

    def broadcast(self, event, data):
        item = self._frame(event, data)
        with self.clients_lock:
            clients = list(self.clients)
        for q in clients:
            try:
                q.put_nowait(item)
            except queue.Full:
                try:
                    q.get_nowait()
                    q.put_nowait(item)
                except (queue.Empty, queue.Full):
                    pass

    def publish_imu(self, data):
        self.last_imu = data
        if self.clients:
            self.broadcast("imu", data)

    def set_model(self, path):
        self._ver += 1
        self.model_dir = os.path.dirname(os.path.abspath(path))
        name = os.path.basename(path)
        self.model = {"name": name, "ext": os.path.splitext(name)[1].lower().lstrip("."),
                      "url": "/model/%s?v=%d" % (quote(name), self._ver), "v": self._ver}
        self.broadcast("model", self.model)

    def _add_client(self, q):
        with self.clients_lock:
            self.clients.append(q)
        if self.model:
            q.put_nowait(self._frame("model", self.model))
        if self.last_imu:
            q.put_nowait(self._frame("imu", self.last_imu))

    def _remove_client(self, q):
        with self.clients_lock:
            if q in self.clients:
                self.clients.remove(q)

    # ---- three.js cache ----
    def fetch_lib(self, rel):
        """Local path of a three.js file; downloaded from the CDN the first time and cached in web_cache/."""
        parts = [p for p in rel.split("/") if p]
        if not parts or any(p in (".", "..") or "\\" in p or ":" in p for p in parts):
            raise FileNotFoundError(rel)
        local = os.path.join(WEB_CACHE, "three-" + THREE_VERSION, *parts)
        if os.path.isfile(local):
            return local
        with self.lib_lock:
            if os.path.isfile(local):
                return local
            req = urllib.request.Request(THREE_CDN + "/".join(parts), headers={"User-Agent": "pi_control3D"})
            with urllib.request.urlopen(req, timeout=30) as resp:
                data = resp.read()
            os.makedirs(os.path.dirname(local), exist_ok=True)
            tmp = local + ".part"
            with open(tmp, "wb") as f:
                f.write(data)
            os.replace(tmp, local)
        return local

    def _make_handler(self):
        srv = self

        class Handler(BaseHTTPRequestHandler):
            server_version = "PiViewer/1.0"

            def log_message(self, *args):
                pass

            def _host_ok(self):
                host = (self.headers.get("Host") or "").lower()
                return host in ("127.0.0.1:%d" % srv.port, "localhost:%d" % srv.port)

            def _send(self, code, body=b"", ctype="text/plain; charset=utf-8", extra=None):
                self.send_response(code)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(body)))
                for k, v in (extra or {}).items():
                    self.send_header(k, v)
                self.end_headers()
                if self.command != "HEAD":
                    self.wfile.write(body)

            def _send_file(self, path, cache=None):
                ctype = mimetypes.guess_type(path)[0] or "application/octet-stream"
                if path.lower().endswith((".js", ".mjs")):
                    ctype = "text/javascript; charset=utf-8"
                with open(path, "rb") as f:
                    body = f.read()
                self._send(200, body, ctype, {"Cache-Control": cache or "no-cache"})

            def do_GET(self):
                try:
                    if not self._host_ok():
                        return self._send(403, b"forbidden")
                    path = unquote(urlsplit(self.path).path)
                    if path in ("/", "/index.html"):
                        return self._send(200, VIEWER_HTML.encode("utf-8"), "text/html; charset=utf-8",
                                          {"Cache-Control": "no-cache"})
                    if path == "/events":
                        return self._events()
                    if path.startswith("/lib/"):
                        try:
                            local = srv.fetch_lib(path[5:])
                        except FileNotFoundError:
                            return self._send(404, b"not found")
                        except Exception as e:
                            return self._send(502, ("Could not download %s: %s" % (path[5:], e)).encode("utf-8"))
                        return self._send_file(local, "public, max-age=86400")
                    if path.startswith("/model/") and srv.model_dir:
                        base = os.path.realpath(srv.model_dir)
                        local = os.path.realpath(os.path.join(base, *path[7:].split("/")))
                        if os.path.commonpath([base, local]) == base and os.path.isfile(local):
                            return self._send_file(local)
                    return self._send(404, b"not found")
                except (OSError, ValueError):
                    pass                                # browser went away mid-response

            do_HEAD = do_GET

            def do_POST(self):
                try:
                    if not self._host_ok() or self.headers.get("X-Requested-With") != "pi3d":
                        return self._send(403, b"forbidden")
                    action = unquote(urlsplit(self.path).path)
                    if action in ("/api/pick", "/api/zero_yaw", "/api/tare", "/api/calibrate"):
                        srv.on_request(action[5:])
                        return self._send(200, b'{"ok":true}', "application/json")
                    return self._send(404, b"not found")
                except (OSError, ValueError):
                    pass

            def _events(self):
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Cache-Control", "no-cache")
                self.end_headers()
                q = queue.Queue(maxsize=64)
                srv._add_client(q)
                try:
                    while srv.httpd is not None:
                        try:
                            item = q.get(timeout=10)
                        except queue.Empty:
                            item = b": ping\n\n"
                        self.wfile.write(item)
                        self.wfile.flush()
                except (OSError, ValueError):
                    pass
                finally:
                    srv._remove_client(q)

        return Handler


class WebPane:
    """The web page inside a Tk frame. Uses Microsoft Edge WebView2 (pip install tkwebview2, Windows) and falls back
    to a button that opens the page in the normal browser."""

    def __init__(self, parent, open_external):
        self.holder = tk.Frame(parent, bg="#14181c", highlightthickness=0, width=320, height=240)
        self.holder.pack_propagate(False)          # the page takes the space the layout gives it, never forces it
        self.view = None
        self.box = tk.Frame(self.holder, bg="#14181c")
        self.note = tk.Label(self.box, bg="#14181c", fg="#c9d1d9", font=("Segoe UI", 11), justify="center",
                             wraplength=520)
        self.btn = tk.Button(self.box, text="Open the 3D view in my browser", command=open_external,
                             relief="flat", bg="#d4e82b", fg="#14181c", activebackground="#e4f64a",
                             font=("Segoe UI", 11, "bold"), padx=16, pady=8, cursor="hand2")
        self.error = None

    def _fallback(self, why):
        self.error = why
        if self.view is not None:
            try:
                self.view.destroy()
            except Exception:
                pass
            self.view = None
        self.note.configure(text=why + "\n\nThe page also works in any normal browser:")
        self.note.pack(side="top", pady=(0, 12))
        self.btn.pack(side="top")
        self.box.place(relx=0.5, rely=0.5, anchor="center")

    def load(self, url):
        if self.view is not None:
            return
        if sys.platform != "win32":
            return self._fallback("The embedded viewer needs Windows (Edge WebView2).")
        try:
            import ctypes
            ctypes.windll.ole32.OleInitialize(None)   # WebView2 needs this thread in STA mode; .NET would pick MTA
            from tkwebview2.tkwebview2 import WebView2, have_runtime
        except Exception as e:
            return self._fallback("Embedding needs the 'tkwebview2' package  (pip install tkwebview2).\n(%s)" % e)
        try:
            if not have_runtime():
                return self._fallback("The Microsoft Edge WebView2 runtime is not installed "
                                      "(download 'Evergreen Bootstrapper' from microsoft.com/edge/webview2).")
            self.box.place_forget()
            # pywebview 6 renamed EdgeChrome.web_view to .webview, which tkwebview2 still expects
            from webview.platforms.edgechromium import EdgeChrome
            if not hasattr(EdgeChrome, "web_view"):
                EdgeChrome.web_view = property(lambda s: s.webview)
            self.view = WebView2(self.holder, 320, 240)
            self.view.pack(fill="both", expand=True)
            self.view.load_url(url)
        except Exception as e:
            self._fallback("Could not start the embedded WebView2 (%s)." % e)

    def reload(self, url):
        if self.view is not None:
            try:
                self.view.load_url(url)
            except Exception:
                pass


VIEWER_HTML = r"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Mr. Pi - 3D orientation</title>
<script type="importmap">
{ "imports": { "three": "/lib/build/three.module.js", "three/addons/": "/lib/examples/jsm/" } }
</script>
<style>
  :root { --bg:#14181c; --panel:rgba(24,29,34,.78); --line:rgba(255,255,255,.10); --fg:#e9ede6; --dim:#8f9a93;
          --accent:#d4e82b; --ok:#6be37f; --warn:#ffb14a; --bad:#ff7b6e; }
  * { box-sizing:border-box; }
  html, body { margin:0; height:100%; overflow:hidden; background:var(--bg); color:var(--fg);
               font:13px/1.35 "Segoe UI", system-ui, -apple-system, "Helvetica Neue", Arial, sans-serif; }
  canvas { position:fixed; inset:0; width:100%; height:100%; display:block; outline:none; }
  .panel { position:fixed; background:var(--panel); border:1px solid var(--line); border-radius:14px;
           backdrop-filter:blur(8px); -webkit-backdrop-filter:blur(8px); }
  #hud { left:12px; top:12px; padding:10px 14px 12px; min-width:178px; }
  #state { color:var(--dim); margin-bottom:6px; }
  #state.live { color:var(--ok); } #state.live::before { content:"\25CF  "; }
  .row { display:flex; justify-content:space-between; gap:18px; font-variant-numeric:tabular-nums; }
  .row span { color:var(--dim); } .row b { font-weight:600; min-width:64px; text-align:right; }
  #tools { right:12px; top:12px; padding:6px; display:flex; flex-wrap:wrap; gap:5px; max-width:330px; justify-content:flex-end; }
  button { font:inherit; color:var(--fg); background:rgba(255,255,255,.08); border:1px solid var(--line);
           border-radius:9px; padding:6px 10px; cursor:pointer; }
  button:hover { background:rgba(255,255,255,.16); }
  button:focus-visible { outline:2px solid var(--accent); outline-offset:1px; }
  button.main { background:var(--accent); color:#14181c; border-color:transparent; font-weight:600; }
  button.main:hover { background:#e4f64a; }
  #msg { left:12px; bottom:12px; padding:8px 12px; max-width:min(560px, calc(100% - 24px)); display:none; }
  #msg.show { display:block; } #msg.err { border-color:var(--bad); color:#ffd4cf; }
  #hint { right:12px; bottom:12px; padding:6px 10px; color:var(--dim); font-size:12px; }
</style>
</head>
<body>
<canvas id="c"></canvas>

<div id="hud" class="panel">
  <div id="state">Waiting for MPU data</div>
  <div class="row"><span>Roll</span><b id="vr">0.0&deg;</b></div>
  <div class="row"><span>Pitch</span><b id="vp">0.0&deg;</b></div>
  <div class="row"><span>Yaw</span><b id="vy">0.0&deg;</b></div>
</div>

<div id="tools" class="panel">
  <button id="bLoad" class="main">Load 3D model</button>
  <button id="bYaw" title="Use the current heading as forward">Zero yaw</button>
  <button id="bTare" title="Use the current pose as the rest pose">Tare</button>
  <button id="bFx" title="Turn the model 90&deg; around its X axis (fixes a model whose 'up' is not Y)">Fix X</button>
  <button id="bFy" title="Turn the model 90&deg; around its Y axis">Fix Y</button>
  <button id="bFz" title="Turn the model 90&deg; around its Z axis">Fix Z</button>
  <button id="bFr" title="Undo the Fix X/Y/Z turns">Reset fix</button>
  <button id="bAx">Axes</button>
  <button id="bView">Reset view</button>
</div>

<div id="msg" class="panel"></div>
<div id="hint" class="panel">drag: orbit &nbsp; wheel: zoom &nbsp; right-drag: pan</div>

<script>
  // classic script: tells the user if three.js could not be fetched (first start needs internet; later it is cached)
  setTimeout(function () {
    if (!window.__ready) {
      var m = document.getElementById('msg');
      m.textContent = 'Could not load three.js. The first start needs an internet connection - the files are then ' +
                      'cached in the web_cache folder next to pi_control3D.py.';
      m.className = 'panel err show';
    }
  }, 15000);
</script>

<script type="module">
import * as THREE from 'three';
import { OrbitControls } from 'three/addons/controls/OrbitControls.js';
window.__ready = true;

const $ = (id) => document.getElementById(id);
const post = (name) => fetch('/api/' + name, { method: 'POST', headers: { 'X-Requested-With': 'pi3d' } }).catch(() => {});

// ---------- message line ----------
let msgTimer = 0;
function say(text, isErr, ms) {
  const m = $('msg');
  clearTimeout(msgTimer);
  if (!text) { m.className = 'panel'; return; }
  m.textContent = text;
  m.className = 'panel show' + (isErr ? ' err' : '');
  if (ms) msgTimer = setTimeout(() => say(''), ms);
}

// ---------- scene ----------
const canvas = $('c');
const renderer = new THREE.WebGLRenderer({ canvas, antialias: true });
renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 2));
renderer.outputColorSpace = THREE.SRGBColorSpace;

const scene = new THREE.Scene();
scene.background = new THREE.Color(0x14181c);

const camera = new THREE.PerspectiveCamera(45, 1, 0.05, 200);
const HOME = new THREE.Vector3(3.4, 2.4, 4.4);
camera.position.copy(HOME);

const controls = new OrbitControls(camera, canvas);
controls.enableDamping = true;
controls.dampingFactor = 0.08;

scene.add(new THREE.HemisphereLight(0xffffff, 0x2a3138, 1.4));
const sun = new THREE.DirectionalLight(0xffffff, 2.2);
sun.position.set(4, 7, 5);
scene.add(sun);
const rim = new THREE.DirectionalLight(0x9fb8ff, 0.8);
rim.position.set(-5, 2, -4);
scene.add(rim);

const grid = new THREE.GridHelper(12, 24, 0x4a545c, 0x2a3238);
grid.position.y = -1.6;
scene.add(grid);

// pivot  = rotated by the MPU
//  fixG  = the user's "Fix X/Y/Z" turns for models whose axes differ
//  holder= the centred, scaled model
const pivot = new THREE.Group();
const fixG = new THREE.Group();
const holder = new THREE.Group();
scene.add(pivot);
pivot.add(fixG);
fixG.add(holder);
const axes = new THREE.AxesHelper(2.1);
pivot.add(axes);

function makePlaceholder() {
  const g = new THREE.Group();
  const pcb = new THREE.Mesh(new THREE.BoxGeometry(2.0, 0.12, 1.3),
                             new THREE.MeshStandardMaterial({ color: 0x1f6f4a, roughness: 0.55, metalness: 0.1 }));
  const chip = new THREE.Mesh(new THREE.BoxGeometry(0.55, 0.1, 0.55),
                              new THREE.MeshStandardMaterial({ color: 0x15181b, roughness: 0.4 }));
  chip.position.set(0.2, 0.11, 0);
  const arrow = new THREE.Mesh(new THREE.ConeGeometry(0.17, 0.42, 20),
                               new THREE.MeshStandardMaterial({ color: 0xd4e82b, roughness: 0.4 }));
  arrow.rotation.x = -Math.PI / 2;           // tip points to -Z = the chip's +Y ("forward")
  arrow.position.set(0, 0.06, -0.86);
  g.add(pcb, chip, arrow);
  return g;
}
let placeholder = makePlaceholder();
holder.add(placeholder);

// ---------- loading a model ----------
let loadedVer = -1;
let modelName = '';
const dirOf = (u) => u.slice(0, u.lastIndexOf('/') + 1);

function disposeTree(o) {
  o.traverse((n) => {
    if (n.geometry) n.geometry.dispose();
    const mats = n.material ? (Array.isArray(n.material) ? n.material : [n.material]) : [];
    mats.forEach((m) => { for (const k in m) { if (m[k] && m[k].isTexture) m[k].dispose(); } m.dispose(); });
  });
}

function adopt(obj) {
  while (holder.children.length) { const c = holder.children[0]; holder.remove(c); disposeTree(c); }
  placeholder = null;
  obj.updateMatrixWorld(true);
  const box = new THREE.Box3().setFromObject(obj);
  if (box.isEmpty()) throw new Error('the model has no visible geometry');
  const size = box.getSize(new THREE.Vector3());
  const centre = box.getCenter(new THREE.Vector3());
  obj.position.sub(centre);
  const inner = new THREE.Group();
  inner.add(obj);
  inner.scale.setScalar(2.4 / (Math.max(size.x, size.y, size.z) || 1));
  holder.add(inner);
}

async function loadModel(info) {
  if (info.v === loadedVer) return;
  loadedVer = info.v;
  say('Loading ' + info.name + ' ...');
  try {
    let obj;
    if (info.ext === 'obj') {
      const { OBJLoader } = await import('three/addons/loaders/OBJLoader.js');
      const res = await fetch(info.url);
      if (!res.ok) throw new Error('file not found (HTTP ' + res.status + ')');
      const text = await res.text();
      const loader = new OBJLoader();
      const m = text.match(/^\s*mtllib\s+(.+?)\s*$/m);
      if (m) {
        try {
          const { MTLLoader } = await import('three/addons/loaders/MTLLoader.js');
          const ml = new MTLLoader();
          ml.setPath(dirOf(info.url));
          const mats = await ml.loadAsync(m[1].replace(/\\/g, '/'));
          mats.preload();
          loader.setMaterials(mats);
        } catch (e) { /* no usable .mtl: plain grey material */ }
      }
      obj = loader.parse(text);
      obj.traverse((n) => {
        if (n.isMesh && (!n.material || n.material.type === 'MeshPhongMaterial' && !n.material.map && n.material.color.getHex() === 0xffffff)) {
          n.material = new THREE.MeshStandardMaterial({ color: 0xb9c2cc, roughness: 0.6, metalness: 0.1 });
        }
      });
    } else if (info.ext === 'fbx') {
      const { FBXLoader } = await import('three/addons/loaders/FBXLoader.js');
      obj = await new FBXLoader().loadAsync(info.url);
    } else if (info.ext === 'dae') {
      const { ColladaLoader } = await import('three/addons/loaders/ColladaLoader.js');
      obj = (await new ColladaLoader().loadAsync(info.url)).scene;
    } else {
      throw new Error('unsupported format .' + info.ext + ' (use .fbx, .dae or .obj)');
    }
    adopt(obj);
    modelName = info.name;
    restoreFix();
    say('Loaded ' + info.name, false, 3500);
  } catch (e) {
    loadedVer = -1;
    say('Could not load ' + info.name + ': ' + (e && e.message ? e.message : e), true);
  }
}

// ---------- "Fix" turns (remembered per model name) ----------
const fixKey = () => 'pi3d.fix.' + modelName;
function saveFix() {
  try { localStorage.setItem(fixKey(), JSON.stringify(fixG.quaternion.toArray())); } catch (e) {}
}
function restoreFix() {
  fixG.quaternion.identity();
  try {
    const s = localStorage.getItem(fixKey());
    if (s) fixG.quaternion.fromArray(JSON.parse(s));
  } catch (e) {}
}
function turn(axis) { fixG['rotate' + axis](Math.PI / 2); saveFix(); }

// ---------- live data ----------
const target = new THREE.Quaternion();
let lastImu = 0, hz = 0, rpy = [0, 0, 0];

const es = new EventSource('/events');
es.addEventListener('imu', (e) => {
  const d = JSON.parse(e.data);
  target.set(d.q[0], d.q[1], d.q[2], d.q[3]);
  rpy = d.rpy; hz = d.hz; lastImu = performance.now();
});
es.addEventListener('model', (e) => loadModel(JSON.parse(e.data)));

if (!new URLSearchParams(location.search).has('quiet')) {
  setTimeout(() => { if (placeholder) say('Showing the demo board. Press "Load 3D model" to use your own .fbx, .dae or .obj.', false, 9000); }, 1200);
}

// ---------- buttons ----------
$('bLoad').onclick = () => post('pick');
$('bYaw').onclick = () => post('zero_yaw');
$('bTare').onclick = () => post('tare');
$('bFx').onclick = () => turn('X');
$('bFy').onclick = () => turn('Y');
$('bFz').onclick = () => turn('Z');
$('bFr').onclick = () => { fixG.quaternion.identity(); saveFix(); };
$('bAx').onclick = () => { axes.visible = !axes.visible; };
$('bView').onclick = () => { camera.position.copy(HOME); controls.target.set(0, 0, 0); controls.update(); };

// ---------- render loop ----------
function resize() {
  const w = window.innerWidth, h = window.innerHeight;
  renderer.setSize(w, h, false);
  camera.aspect = w / Math.max(1, h);
  camera.updateProjectionMatrix();
}
window.addEventListener('resize', resize);
resize();

let prev = performance.now(), hudAt = 0;
function frame(now) {
  const dt = Math.min(0.1, (now - prev) / 1000);
  prev = now;
  pivot.quaternion.slerp(target, 1 - Math.exp(-dt * 30));
  controls.update();
  renderer.render(scene, camera);
  if (now - hudAt > 100) {
    hudAt = now;
    const live = lastImu > 0 && now - lastImu < 1500;
    const st = $('state');
    st.className = live ? 'live' : '';
    st.textContent = live ? hz + ' Hz' : (lastImu ? 'MPU data stopped' : 'Waiting for MPU data');
    $('vr').textContent = rpy[0].toFixed(1) + '\u00b0';
    $('vp').textContent = rpy[1].toFixed(1) + '\u00b0';
    $('vy').textContent = rpy[2].toFixed(1) + '\u00b0';
  }
  requestAnimationFrame(frame);
}
requestAnimationFrame(frame);
</script>
</body>
</html>
"""


class NetList:
    """A scrollable list of WiFi networks (one row per network). Wraps a CTkScrollableFrame."""

    def __init__(self, parent, on_select, height=90):
        self.on_select = on_select
        self.frame = ctk.CTkScrollableFrame(parent, height=height, fg_color=WHITE, corner_radius=16,
                                            scrollbar_button_color=GHOST, scrollbar_button_hover_color=MUTED)
        self.rows = []
        self.selected = None
        self.hint = ctk.CTkLabel(self.frame, text="No networks yet.\nConnect to the board, then press Scan.",
                                 text_color=MUTED, font=font(12), justify="center")
        self.hint.pack(pady=16)

    def clear(self):
        for r in self.rows:
            r.destroy()
        self.rows, self.selected = [], None
        self.hint.pack(pady=16)

    def add(self, text):
        self.hint.pack_forget()
        i = len(self.rows)
        b = ctk.CTkButton(self.frame, text=text, anchor="w", height=28, corner_radius=10, fg_color="transparent",
                          hover_color="#efeee8", text_color=TEXT, font=font(13),
                          command=lambda i=i: self._click(i))
        b.pack(fill="x", pady=1)
        self.rows.append(b)

    def _click(self, i):
        if self.selected is not None and self.selected < len(self.rows):
            self.rows[self.selected].configure(fg_color="transparent", hover_color="#efeee8", text_color=TEXT)
        self.selected = i
        self.rows[i].configure(fg_color=DARK, hover_color=DARK, text_color=WHITE)
        self.on_select(i)


class ControlCenter:
    def __init__(self):
        ctk.set_appearance_mode("light")
        self.root = ctk.CTk(fg_color=BEZEL)
        self.root.title("Mr. Pi Control Center")
        self.root.geometry("1120x700")
        self.root.minsize(960, 600)
        self.settings = self._load_settings()

        # serial
        self._ser = None
        self._ser_q = queue.Queue()
        self._lines_seen = 0
        self._auto_paused = False            # True after the user pressed Disconnect: stop auto-connecting
        self._auto_failed = {}               # port -> time of last failed auto attempt
        self.state = "disconnected"          # disconnected / waiting / connecting / setup / ask_ssid / ask_pass / connected / error
        self.nets = []                       # [(index, ssid, rssi, security)]
        self.pending_ssid = None             # what to type when the board asks for the SSID
        self.pending_pass = None             # ... and for the password
        self.board_ip = self.settings.get("board_ip", "")
        self.cur_ssid = ""

        # server
        self._proc = None
        self._srv_q = queue.Queue()
        self.srv_phase = "off"               # off / starting / loading / ready

        # chat
        self._chat_q = queue.Queue()
        self._chat_busy = False
        self._chat_label = None              # label of the bubble that is being filled
        self._chat_tag = None
        self._chat_text = ""
        self._bubble_labels = []
        self._wrap = 520

        # 3D viewer / MPU-6050
        self._ui_q = queue.Queue()                       # requests coming from the web page (pick model, zero ...)
        self.viewer = ViewerServer(self._ui_q.put)
        self.imu = ImuProcessor(self.viewer.publish_imu)
        self._viewer_started = False
        self._imu_seen = False
        self._demo_on = False
        self._demo_t0 = 0.0

        self.page = None
        self._robo = {}
        self._build_ui()
        self.refresh_ports()
        self.root.protocol("WM_DELETE_WINDOW", self.quit)
        self.root.after(50, self._poll)
        self.root.after(600, self._auto_tick)
        self.root.after(250, self._imu_tick)
        self._start_imu_udp()

    # ------------------------------------------------------------------
    # settings
    # ------------------------------------------------------------------
    def _load_settings(self):
        try:
            with open(SETTINGS_FILE, encoding="utf-8") as f:
                return json.load(f)
        except (OSError, ValueError):
            return {}

    def _save_settings(self):
        data = dict(self.settings)
        data.update(self.eyes_panel.get_settings() if hasattr(self, "eyes_panel") else {})
        data["port"] = self._port_name()
        data["reset_on_connect"] = bool(self.reset_var.get())
        data["auto_connect"] = bool(self.auto_var.get())
        data["board_ip"] = self.board_ip
        if hasattr(self, "gyro_var"):
            data["gyro_unit"] = self.gyro_var.get()
            data["use_yaw"] = bool(self.yaw_var.get())
            data["invert"] = [bool(v.get()) for v in self.inv_vars]
        try:
            with open(SETTINGS_FILE, "w", encoding="utf-8") as f:
                json.dump(data, f, indent=2)
        except OSError:
            pass

    # ------------------------------------------------------------------
    # layout:  header (title + tabs)  /  stats strip  /  page  /  status dock
    # ------------------------------------------------------------------
    def _build_ui(self):
        self.root.grid_rowconfigure(0, weight=1)
        self.root.grid_columnconfigure(0, weight=1)
        screen = ctk.CTkFrame(self.root, fg_color=SCREEN, corner_radius=26)
        screen.grid(row=0, column=0, sticky="nsew", padx=6, pady=6)
        screen.grid_columnconfigure(0, weight=1)
        screen.grid_rowconfigure(2, weight=1)

        self._build_header(screen)
        self._build_stats(screen)

        pages = ctk.CTkFrame(screen, fg_color="transparent")
        pages.grid(row=2, column=0, sticky="nsew", padx=16, pady=(5, 5))
        pages.grid_columnconfigure(0, weight=1)
        pages.grid_rowconfigure(0, weight=1)
        self.pages = {
            "setup": self._build_setup_page(pages),
            "chat": self._build_chat_page(pages),
            "imu": self._build_3d_page(pages),
            "console": self._build_console_page(pages),
        }
        # Test Eyes page (lives in eyes_panel_ctk.py)
        self.eyes_panel = EyesPanel(pages, on_return=lambda: self.goto("setup"), settings=self.settings)
        self.pages["eyes"] = self.eyes_panel

        self._build_dock(screen)

        self.set_state("disconnected")
        self._refresh_server_ui()
        self.log("Welcome! Choose the COM port of your ESP32 and press Connect.", "sys")
        self.goto("setup")

        # Auto-detect: if we have a saved board IP, probe it over WiFi
        if self.board_ip:
            self.root.after(300, self._probe_board)

    def _robo_image(self, size):
        """The Mr. Pi logo (robo.png) as a CTkImage, or None if the file / Pillow is missing."""
        if Image is None or not os.path.isfile(ROBO_IMAGE):
            return None
        if size not in self._robo:
            try:
                img = Image.open(ROBO_IMAGE).convert("RGBA")
                w, h = img.size                      # keep the logo's aspect ratio; `size` is its height
                self._robo[size] = ctk.CTkImage(light_image=img, dark_image=img,
                                                size=(max(1, round(size * w / h)), size))
            except Exception:
                return None
        return self._robo[size]

    def _robo_image_dp(self, size):
        """The Mr. Pi display image as a CTkImage, or None if the file / Pillow is missing."""
        if Image is None or not os.path.isfile(ROBO_DP):
            return None
        if size not in self._robo:
            try:
                img = Image.open(ROBO_DP).convert("RGBA")
                w, h = img.size                      # keep the logo's aspect ratio; `size` is its height
                self._robo[size] = ctk.CTkImage(light_image=img, dark_image=img,
                                                size=(max(1, round(size * w / h)), size))
            except Exception:
                return None
        return self._robo[size]

    # ---------------- header ----------------
    def _build_header(self, screen):
        head = ctk.CTkFrame(screen, fg_color="transparent")
        head.grid(row=0, column=0, sticky="ew", padx=16, pady=(13, 4))
        head.grid_columnconfigure(1, weight=1)

        left = ctk.CTkFrame(head, fg_color="transparent")
        left.grid(row=0, column=0, sticky="w")
        pill(left, "✕", self.quit, kind="light", width=34, height=34, corner_radius=17,
             font=font(14)).pack(side="left", padx=(0, 11))
        ctk.CTkLabel(left, text="Mr. Pi", font=font(28), text_color=TEXT).pack(side="left")
        ctk.CTkLabel(left, text="Control Center", font=font(13), text_color=MUTED).pack(
            side="left", padx=(8, 0), pady=(10, 0))

        nav = ctk.CTkFrame(head, fg_color="transparent")
        nav.grid(row=0, column=2, sticky="e")
        self.nav_btns = {}
        for key, label in NAV:
            b = pill(nav, label, lambda k=key: self.goto(k), kind="ghost", width=112, height=34, corner_radius=17,
                     font=font(13))
            b.pack(side="left", padx=2)
            self.nav_btns[key] = b

    def _style_nav(self):
        for key, b in self.nav_btns.items():
            if key == self.page:
                b.configure(fg_color=WHITE, hover_color=WHITE, text_color=TEXT)
            else:
                b.configure(fg_color=GHOST, hover_color="#c3c2b9", text_color="#4a4d4a")

    # ---------------- stats strip (like the vitals row in the reference) ----------------
    def _build_stats(self, screen):
        strip = ctk.CTkFrame(screen, fg_color="transparent")
        strip.grid(row=1, column=0, sticky="ew", padx=16, pady=(5, 2))
        self.stats_strip = strip
        strip.grid_columnconfigure((1, 2, 3, 4), weight=1, uniform="stat")

        who = make_card(strip, corner_radius=22, height=66)
        who.grid(row=0, column=0, sticky="w", padx=(0, 17))
        who.grid_propagate(False)
        who.configure(width=250)
        logo = self._robo_image(50)
        if logo is not None:
            ctk.CTkLabel(who, text="", image=logo, fg_color="transparent").pack(side="left", padx=(8, 6), pady=8)
        else:
            face = ctk.CTkFrame(who, fg_color="black", corner_radius=16, width=56, height=44)
            face.pack(side="left", padx=(8, 6), pady=8)
            face.pack_propagate(False)
            ctk.CTkLabel(face, text="◕ ◕", font=font(16, True), text_color="#35e0ff").pack(expand=True)
        info = ctk.CTkFrame(who, fg_color="transparent")
        info.pack(side="left", pady=8)
        ctk.CTkLabel(info, text="", font=font(15, True), text_color=TEXT, anchor="w").pack(anchor="w")
        ctk.CTkLabel(info, text="", font=font(11), text_color=MUTED, anchor="w").pack(anchor="w")

        self.stat_vars = {}
        self.stat_labels = {}
        for i, (key, title) in enumerate([("board", "BOARD"), ("wifi", "WIFI"), ("ip", "ROBOT IP"),
                                          ("server", "SERVER")]):
            box = ctk.CTkFrame(strip, fg_color="transparent")
            box.grid(row=0, column=i + 1, sticky="w", padx=5)
            ctk.CTkLabel(box, text=title, font=font(10), text_color=MUTED, anchor="w").pack(anchor="w")
            var = tk.StringVar(value="—")
            lab = ctk.CTkLabel(box, textvariable=var, font=font(19), text_color=TEXT, anchor="w", width=150)
            lab.pack(anchor="w")
            self.stat_vars[key], self.stat_labels[key] = var, lab

    def _refresh_stats(self):
        port = self._port_name()
        wifi_only = getattr(self, "_wifi_only", False)
        if self.state == "connected" and wifi_only and not self._ser:
            board = "WiFi only"
        else:
            board = {"disconnected": "Not connected", "waiting": "Waiting…"}.get(self.state, port or "Connected")
        self.stat_vars["board"].set(short(board))
        self.stat_vars["wifi"].set(short(self.cur_ssid if self.state in ("connected", "connecting") else ""))
        self.stat_vars["ip"].set(short(self.board_ip))
        server = {"off": "Stopped", "starting": "Starting…", "loading": "Loading…", "ready": "Running"}[self.srv_phase]
        self.stat_vars["server"].set(server)
        self.stat_labels["server"].configure(text_color={"off": TEXT, "ready": GREEN}.get(self.srv_phase, ORANGE))

    # ---------------- Setup page: three step cards ----------------
    def _build_setup_page(self, parent):
        page = ctk.CTkFrame(parent, fg_color="transparent")
        page.grid_columnconfigure((0, 1, 2), weight=1, uniform="cards")
        page.grid_rowconfigure(0, weight=1)

        # ---- 1. board ----
        c1 = make_card(page)
        c1.grid(row=0, column=0, sticky="nsew", padx=(0, 5))
        card_title(c1, "ESP32 board", badge=1, sub="USB cable").pack(anchor="w", padx=12, pady=(11, 6))
        ctk.CTkLabel(c1, text="COM port", font=font(12), text_color=MUTED).pack(anchor="w", padx=13)
        row = ctk.CTkFrame(c1, fg_color="transparent")
        row.pack(fill="x", padx=11, pady=(1, 6))
        self.port_var = tk.StringVar(value=self.settings.get("port", ""))
        self.reset_var = tk.BooleanVar(value=bool(self.settings.get("reset_on_connect", True)))
        self.auto_var = tk.BooleanVar(value=bool(self.settings.get("auto_connect", True)))
        self.port_combo = ctk.CTkComboBox(row, variable=self.port_var, values=[""], height=32, corner_radius=12,
                                          fg_color=WHITE, border_color=LINE, border_width=1, button_color=DARK,
                                          button_hover_color=DARK_HOVER, text_color=TEXT, font=font(13),
                                          dropdown_fg_color=WHITE, dropdown_text_color=TEXT,
                                          dropdown_hover_color="#efeee8", dropdown_font=font(12))
        self.port_combo.pack(side="left", fill="x", expand=True)
        pill(row, "⟳", self.refresh_ports, kind="light", width=32, height=32, corner_radius=16,
             font=font(14)).pack(side="left", padx=(5, 0))
        row = ctk.CTkFrame(c1, fg_color="transparent")
        row.pack(fill="x", padx=11, pady=(0, 6))
        self.connect_btn = pill(row, "Connect", self.toggle_serial, kind="dark", height=34, corner_radius=17)
        self.connect_btn.pack(side="left", fill="x", expand=True, padx=(0, 2))
        pill(row, "Reset board", self.reset_board, kind="light", height=34, corner_radius=17).pack(
            side="left", fill="x", expand=True, padx=(2, 0))
        switch(c1, "Auto-detect and connect the ESP32", variable=self.auto_var).pack(anchor="w", padx=13, pady=(2, 2))
        self.auto_var.trace_add("write", lambda *_: self._auto_toggled())
        switch(c1, "Reset the board when connecting", variable=self.reset_var).pack(anchor="w", padx=13, pady=(2, 2))
        ctk.CTkLabel(c1, text="Recommended: it makes the board print its WiFi menu again.",
                     font=font(12), text_color=MUTED, wraplength=300, justify="left").pack(anchor="w", padx=13)
        ctk.CTkLabel(c1, text="Tip: if no messages appear, press the EN / RESET button on the ESP32 "
                              "or check that the pi_eyes_stream sketch is uploaded.",
                     font=font(12), text_color=MUTED, wraplength=300, justify="left").pack(anchor="w", padx=13,
                                                                                            pady=(10, 0))

        # ---- 2. WiFi ----
        c2 = make_card(page)
        c2.grid(row=0, column=1, sticky="nsew", padx=2)
        card_title(c2, "WiFi for the robot", badge=2).pack(anchor="w", padx=12, pady=(11, 4))
        self.wifi_lbl = ctk.CTkLabel(c2, text="", anchor="w", justify="left", wraplength=300, text_color=GREY,
                                     font=font(12), height=34)
        self.wifi_lbl.pack(fill="x", padx=13)
        self.net_list = NetList(c2, self._on_net_select, height=50)
        self.ssid_var = tk.StringVar()
        self.pass_var = tk.StringVar()
        self.show_pw = tk.BooleanVar(value=False)
        # the form is packed from the BOTTOM up, so its buttons are always visible and the list above shrinks to fit
        row = ctk.CTkFrame(c2, fg_color="transparent")
        row.pack(side="bottom", fill="x", padx=11, pady=(0, 11))
        pill(row, "Scan / change", self.scan_wifi, kind="light", height=34, corner_radius=17).pack(
            side="left", fill="x", expand=True, padx=(0, 2))
        pill(row, "Connect WiFi", self.connect_wifi, kind="accent", height=34, corner_radius=17).pack(
            side="left", fill="x", expand=True, padx=(2, 2))
        pill(row, "📡 AP Mode", self.start_ap_mode, kind="ghost", height=34, corner_radius=17).pack(
            side="left", fill="x", expand=True, padx=(2, 0))
        switch(c2, "Show password", variable=self.show_pw, command=self._toggle_pw).pack(
            side="bottom", anchor="w", padx=13, pady=(1, 5))
        self.pass_entry = entry(c2, textvariable=self.pass_var, show="•")
        self.pass_entry.pack(side="bottom", fill="x", padx=11, pady=(0, 4))
        self.pass_entry.bind("<Return>", lambda e: self.connect_wifi())
        ctk.CTkLabel(c2, text="Password", font=font(12), text_color=MUTED).pack(side="bottom", anchor="w", padx=13)
        entry(c2, textvariable=self.ssid_var).pack(side="bottom", fill="x", padx=11, pady=(0, 4))
        ctk.CTkLabel(c2, text="Network name (SSID)", font=font(12), text_color=MUTED).pack(
            side="bottom", anchor="w", padx=13)
        self.net_list.frame.pack(fill="both", expand=True, padx=11, pady=(2, 5))

        # ---- 3. run ----
        c3 = make_card(page)
        c3.grid(row=0, column=2, sticky="nsew", padx=(5, 0))
        card_title(c3, "Run", badge=3).pack(anchor="w", padx=12, pady=(11, 6))
        self.server_btn = pill(c3, "▶  START SERVER", self.toggle_server, kind="dark", height=46, corner_radius=23,
                               font=font(15, True))
        self.server_btn.pack(fill="x", padx=11, pady=(2, 5))
        self.server_lbl = ctk.CTkLabel(c3, text="Server is not running", anchor="w", text_color=GREY,
                                       font=font(13), wraplength=300, justify="left")
        self.server_lbl.pack(fill="x", padx=13, pady=(0, 7))
        row = ctk.CTkFrame(c3, fg_color="transparent")
        row.pack(fill="x", padx=11)
        pill(row, "💬  Open chat", lambda: self.goto("chat"), kind="light", height=34, corner_radius=17).pack(
            side="left", fill="x", expand=True, padx=(0, 2))
        pill(row, "👁  Test Eyes", lambda: self.goto("eyes"), kind="light", height=34, corner_radius=17).pack(
            side="left", fill="x", expand=True, padx=(2, 0))
        ctk.CTkLabel(c3, text="The chat opens inside this window - no browser needed.\n\n"
                              "Test Eyes and the server both control the OLED, so the server is stopped "
                              "when you open Test Eyes.", font=font(12), text_color=MUTED, wraplength=300,
                     justify="left", anchor="w").pack(fill="x", padx=13, pady=(11, 0))
        return page

    def _toggle_pw(self):
        self.pass_entry.configure(show="" if self.show_pw.get() else "•")

    # ---------------- Chat page ----------------
    def _build_chat_page(self, parent):
        page = ctk.CTkFrame(parent, fg_color="transparent")
        page.grid_columnconfigure(0, weight=1)
        page.grid_rowconfigure(0, weight=1)
        card = make_card(page)
        card.grid(row=0, column=0, sticky="nsew")
        card.grid_columnconfigure(0, weight=1)
        card.grid_rowconfigure(1, weight=1)
        card.bind("<Configure>", self._on_chat_resize, add="+")

        head = ctk.CTkFrame(card, fg_color="transparent")
        head.grid(row=0, column=0, sticky="ew", padx=13, pady=(10, 2))
        ava_img = self._robo_image_dp(38)
        if ava_img is not None:
            ctk.CTkLabel(head, text="", image=ava_img, fg_color="transparent").pack(side="left")
        else:
            ava = ctk.CTkFrame(head, fg_color=ACCENT, corner_radius=12, width=38, height=38)
            ava.pack(side="left")
            ava.pack_propagate(False)
            ctk.CTkLabel(ava, text="◕ ◕", font=font(12, True), text_color=DARK).pack(expand=True)
        who = ctk.CTkFrame(head, fg_color="transparent")
        who.pack(side="left", padx=7)
        ctk.CTkLabel(who, text="Chat with Pi", font=font(16), text_color=TEXT, anchor="w").pack(anchor="w")
        self.chat_chip = ctk.CTkLabel(who, text="● Server offline", font=font(12), text_color=RED, anchor="w")
        self.chat_chip.pack(anchor="w")
        pill(head, "↻", self.chat_reset, kind="light", width=34, height=34, corner_radius=17,
             font=font(15)).pack(side="right")
        self.chat_start_btn = pill(head, "▶  Start server", self.start_server, kind="accent", width=130, height=34,
                                   corner_radius=17)
        self.chat_start_btn.pack(side="right", padx=(0, 5))

        self.chat_scroll = ctk.CTkScrollableFrame(card, fg_color=SCREEN, corner_radius=16,
                                                  scrollbar_button_color=GHOST, scrollbar_button_hover_color=MUTED)
        self.chat_scroll.grid(row=1, column=0, sticky="nsew", padx=10, pady=(4, 5))

        comp = ctk.CTkFrame(card, fg_color=WHITE, corner_radius=24)
        comp.grid(row=2, column=0, sticky="ew", padx=10, pady=(0, 10))
        comp.grid_columnconfigure(0, weight=1)
        self.chat_entry = ctk.CTkEntry(comp, placeholder_text="Type a message to Pi…", height=38, border_width=0,
                                       fg_color=WHITE, text_color=TEXT, font=font(14), corner_radius=19,
                                       placeholder_text_color=MUTED)
        self.chat_entry.grid(row=0, column=0, sticky="ew", padx=(10, 4), pady=4)
        self.chat_entry.bind("<Return>", lambda e: self.chat_send())
        self.chat_send_btn = pill(comp, "➤", self.chat_send, kind="dark", width=38, height=38, corner_radius=19,
                                  font=font(16))
        self.chat_send_btn.grid(row=0, column=1, padx=(0, 4), pady=4)

        self._add_bubble("sys", "Hi, I'm Mr. Pi 👋  Press START SERVER (Setup tab or the button above), "
                                "then say hello!")
        return page

    def _on_chat_resize(self, ev):
        w = max(280, int(ev.width * 0.6))
        if abs(w - self._wrap) > 24:
            self._wrap = w
            for lab in self._bubble_labels:
                try:
                    lab.configure(wraplength=w)
                except tk.TclError:
                    pass

    def _add_bubble(self, who, text):
        """who = 'me' | 'bot' | 'sys'. Returns (text label, mood label or None)."""
        row = ctk.CTkFrame(self.chat_scroll, fg_color="transparent")
        row.pack(fill="x", pady=3, padx=2)
        mine = who == "me"
        fill = ACCENT if mine else (WHITE if who == "bot" else "#e6e4dc")
        box = ctk.CTkFrame(row, fg_color=fill, corner_radius=16)
        box.pack(side="right" if mine else "left")
        lab = ctk.CTkLabel(box, text=text, wraplength=self._wrap, justify="left", anchor="w", text_color=TEXT,
                           font=font(14))
        lab.pack(padx=11, pady=(12, 2 if who == "bot" else 12), anchor="w")
        tag = None
        if who == "bot":
            tag = ctk.CTkLabel(box, text="", text_color=MUTED, font=font(12), anchor="w")
            tag.pack(padx=11, pady=(0, 6), anchor="w")
        self._bubble_labels.append(lab)
        self._scroll_chat()
        return lab, tag

    def _scroll_chat(self):
        def go():
            try:
                self.chat_scroll._parent_canvas.yview_moveto(1.0)
            except Exception:
                pass
        self.root.after(60, go)

    def chat_send(self):
        text = self.chat_entry.get().strip()
        if not text or self._chat_busy:
            return
        if not self.server_running():
            self._add_bubble("sys", "The server isn't running yet - press START SERVER first.")
            return
        self.chat_entry.delete(0, "end")
        self._add_bubble("me", text)
        self._chat_label, self._chat_tag = self._add_bubble("bot", "…")
        self._chat_text = ""
        self._chat_busy = True
        self.chat_send_btn.configure(state="disabled")
        threading.Thread(target=self._chat_worker, args=(text,), daemon=True).start()

    def _chat_worker(self, text):
        """Runs in a thread: POST /chat and stream the answer back through _chat_q."""
        q = self._chat_q
        try:
            req = urllib.request.Request(SERVER_URL + "/chat", data=json.dumps({"text": text}).encode("utf-8"),
                                         headers={"Content-Type": "application/json"}, method="POST")
            with urllib.request.urlopen(req, timeout=300) as resp:
                for raw in resp:
                    line = raw.decode("utf-8", "replace").strip()
                    if not line:
                        continue
                    try:
                        j = json.loads(line)
                    except ValueError:
                        continue
                    if "mood" in j:
                        q.put(("mood", j["mood"]))
                    if "t" in j:
                        q.put(("t", j["t"]))
        except Exception as e:
            q.put(("err", str(e)))
        q.put(("end", None))

    def _handle_chat_event(self, kind, val):
        if kind == "mood" and self._chat_tag is not None:
            self._chat_tag.configure(text="● " + val)
        elif kind == "t" and self._chat_label is not None:
            self._chat_text += val
            self._chat_label.configure(text=self._chat_text.lstrip() or "…")
            self._scroll_chat()
        elif kind == "err" and self._chat_label is not None:
            self._chat_label.configure(text="I couldn't reach the server (%s).\nIs it running? "
                                            "It can take a few seconds after starting." % val)
        elif kind == "end":
            if self._chat_label is not None and self._chat_label.cget("text") == "…":
                self._chat_label.configure(text="(no answer)")
            self._chat_busy = False
            self._chat_label = self._chat_tag = None
            self.chat_send_btn.configure(state="normal")
            self._scroll_chat()

    def chat_reset(self):
        """New chat: clear the bubbles and Pi's memory (POST /reset)."""
        for child in self.chat_scroll.winfo_children():
            child.destroy()
        self._bubble_labels.clear()
        self._add_bubble("sys", "New chat started. Say hi to Pi!")
        if self.server_running():
            def work():
                try:
                    urllib.request.urlopen(urllib.request.Request(SERVER_URL + "/reset", data=b"", method="POST"),
                                           timeout=10).close()
                except Exception:
                    pass
            threading.Thread(target=work, daemon=True).start()

    # ---------------- 3D Model page: viewer on the left, controls on the right ----------------
    def _build_3d_page(self, parent):
        page = ctk.CTkFrame(parent, fg_color="transparent")
        page.grid_columnconfigure(0, weight=1)
        page.grid_rowconfigure(0, weight=1)

        view = make_card(page)
        view.grid(row=0, column=0, sticky="nsew", padx=(0, 5))
        view.grid_columnconfigure(0, weight=1)
        view.grid_rowconfigure(1, weight=1)
        card_title(view, "3D orientation", sub="MPU 6050 drives the model").grid(
            row=0, column=0, sticky="w", padx=12, pady=(10, 5))
        self.web = WebPane(view, self.open_viewer_in_browser)
        self.web.holder.grid(row=1, column=0, sticky="nsew", padx=10, pady=(0, 10))

        side = ctk.CTkScrollableFrame(page, width=262, fg_color="transparent", corner_radius=0,
                                      scrollbar_button_color=GHOST, scrollbar_button_hover_color=MUTED)
        side.grid(row=0, column=1, sticky="ns", padx=(5, 0))

        # ---- model ----
        c1 = make_card(side)
        c1.pack(fill="x", pady=(0, 8))
        card_title(c1, "3D model", sub="fbx / dae / obj").pack(anchor="w", padx=12, pady=(11, 6))
        pill(c1, "📂  Load 3D model…", self.pick_model, kind="accent", height=36, corner_radius=18).pack(
            fill="x", padx=11, pady=(0, 5))
        saved = self.settings.get("model_path", "")
        self.model_lbl = ctk.CTkLabel(c1, text=os.path.basename(saved) if saved else "No model loaded - showing a demo board",
                                      font=font(12), text_color=MUTED, wraplength=230, justify="left", anchor="w")
        self.model_lbl.pack(fill="x", padx=13)
        pill(c1, "Open in my browser", self.open_viewer_in_browser, kind="light", height=30, corner_radius=15,
             font=font(12)).pack(fill="x", padx=11, pady=(7, 5))
        ctk.CTkLabel(c1, text="Textures and .mtl files next to the model are picked up automatically. "
                              "If the model lies on its side, use Fix X / Y / Z in the viewer.",
                     font=font(11), text_color=MUTED, wraplength=230, justify="left", anchor="w").pack(
            fill="x", padx=13, pady=(0, 11))

        # ---- MPU ----
        c2 = make_card(side)
        c2.pack(fill="x")
        card_title(c2, "MPU 6050", sub="sensor").pack(anchor="w", padx=12, pady=(11, 4))
        self.imu_lbl = ctk.CTkLabel(c2, text="● No MPU data yet", font=font(13), text_color=GREY, anchor="w")
        self.imu_lbl.pack(fill="x", padx=13)
        self.imu_rpy = ctk.CTkLabel(c2, text="Roll    0.0°   Pitch    0.0°   Yaw    0.0°", font=font(11),
                                    text_color=TEXT, anchor="w")
        self.imu_rpy.pack(fill="x", padx=13, pady=(0, 6))
        row = ctk.CTkFrame(c2, fg_color="transparent")
        row.pack(fill="x", padx=11)
        pill(row, "Zero yaw", self.imu_zero_yaw, kind="light", height=32, corner_radius=16, font=font(12)).pack(
            side="left", fill="x", expand=True, padx=(0, 2))
        pill(row, "Tare", self.imu_tare, kind="light", height=32, corner_radius=16, font=font(12)).pack(
            side="left", fill="x", expand=True, padx=(2, 0))
        pill(c2, "Calibrate gyro (keep still)", self.imu_calibrate, kind="light", height=32, corner_radius=16,
             font=font(12)).pack(fill="x", padx=11, pady=(5, 6))

        ctk.CTkLabel(c2, text="Gyro units (raw / accel + gyro data)", font=font(11), text_color=MUTED,
                     anchor="w").pack(fill="x", padx=13)
        self.gyro_var = tk.StringVar(value=self.settings.get("gyro_unit", "deg/s"))
        if self.gyro_var.get() not in GYRO_UNITS:
            self.gyro_var.set("deg/s")
        ctk.CTkComboBox(c2, variable=self.gyro_var, values=list(GYRO_UNITS), height=30, corner_radius=12,
                        fg_color=WHITE, border_color=LINE, border_width=1, button_color=DARK,
                        button_hover_color=DARK_HOVER, text_color=TEXT, font=font(12), state="readonly",
                        dropdown_fg_color=WHITE, dropdown_text_color=TEXT, dropdown_hover_color="#efeee8",
                        dropdown_font=font(12)).pack(fill="x", padx=11, pady=(1, 6))
        inv = self.settings.get("invert", [False, False, False])
        inv = (list(inv) + [False] * 3)[:3] if isinstance(inv, (list, tuple)) else [False] * 3
        self.yaw_var = tk.BooleanVar(value=bool(self.settings.get("use_yaw", True)))
        self.inv_vars = [tk.BooleanVar(value=bool(v)) for v in inv]
        self.demo_var = tk.BooleanVar(value=False)
        switch(c2, "Use yaw (drifts: no compass)", variable=self.yaw_var).pack(anchor="w", padx=13, pady=2)
        for var, label in zip(self.inv_vars, ("Invert roll", "Invert pitch", "Invert yaw")):
            switch(c2, label, variable=var).pack(anchor="w", padx=13, pady=2)
        switch(c2, "Demo motion (no hardware)", variable=self.demo_var).pack(anchor="w", padx=13, pady=(2, 4))
        ctk.CTkLabel(c2, text="Reads the board's WiFi sensor packets (UDP port %d, shared with the Test Eyes tab) "
                              "or MPU text lines from the USB connection (Setup tab), e.g.  "
                              "ax:0.1 ay:0 az:9.8 gx:0 gy:0 gz:0  or  roll:10 pitch:5 yaw:90." % IMU_UDP_PORT,
                     font=font(11), text_color=MUTED, wraplength=230, justify="left", anchor="w").pack(
            fill="x", padx=13, pady=(2, 11))

        self._apply_imu_opts()
        for var in (self.gyro_var, self.yaw_var, *self.inv_vars):
            var.trace_add("write", lambda *_: self._imu_opts_changed())
        self.demo_var.trace_add("write", lambda *_: self._demo_toggled())
        return page

    # ---------------- 3D tab logic ----------------
    def _apply_imu_opts(self):
        self.imu.set_options(gyro_unit=self.gyro_var.get(), use_yaw=self.yaw_var.get(),
                             invert=[v.get() for v in self.inv_vars])

    def _imu_opts_changed(self):
        self._apply_imu_opts()
        self._save_settings()

    def _ensure_server(self):
        """Start the local page server (once) and hand it the model chosen last time."""
        if self._viewer_started:
            return True
        if not self.viewer.start():
            messagebox.showerror("3D view", "Could not start the local page server (is port %d blocked?)." % VIEWER_PORT)
            return False
        self._viewer_started = True
        path = self.settings.get("model_path", "")
        if path and os.path.isfile(path):
            self.viewer.set_model(path)
        elif path:
            self.model_lbl.configure(text="%s (file not found)" % os.path.basename(path))
        return True

    def _ensure_viewer(self):
        if self._ensure_server():
            self.web.load(self.viewer.url)

    def open_viewer_in_browser(self):
        if self._ensure_server():
            webbrowser.open(self.viewer.url)

    def pick_model(self):
        start = os.path.dirname(self.settings.get("model_path", "")) or HERE
        path = filedialog.askopenfilename(
            parent=self.root, title="Choose a 3D model", initialdir=start,
            filetypes=[("3D models", "*.fbx *.dae *.obj"), ("FBX", "*.fbx"), ("Collada", "*.dae"),
                       ("Wavefront OBJ", "*.obj"), ("All files", "*.*")])
        if not path:
            return
        if os.path.splitext(path)[1].lower() not in MODEL_EXTS:
            messagebox.showerror("3D model", "Please choose an .fbx, .dae or .obj file.")
            return
        if not self._ensure_server():
            return
        self.settings["model_path"] = path
        self.viewer.set_model(path)
        self.model_lbl.configure(text=os.path.basename(path))
        self._save_settings()
        self.log("--- 3D model: %s ---" % path, "sys")

    def imu_zero_yaw(self):
        self.imu.zero_yaw()

    def imu_tare(self):
        self.imu.tare()

    def imu_calibrate(self):
        self.imu.calibrate_gyro()

    def _handle_ui_action(self, name):
        if name == "pick":
            self.pick_model()
        elif name == "zero_yaw":
            self.imu_zero_yaw()
        elif name == "tare":
            self.imu_tare()
        elif name == "calibrate":
            self.imu_calibrate()

    def _imu_tick(self):
        """4x a second: refresh the MPU readout and announce the first MPU data in the console."""
        try:
            snap = self.imu.snapshot()
            if snap["active"] and not self._imu_seen:
                self._imu_seen = True
                self.log("--- MPU 6050 data detected (%s) - it is shown in the 3D Model tab, not here ---"
                         % IMU_MODE_NAMES.get(snap["mode"], snap["mode"]), "sys")
            elif not snap["active"]:
                self._imu_seen = False
            if self.page == "imu":
                if snap["calibrating"]:
                    text, color = "● Calibrating the gyro - keep the sensor still ...", ORANGE
                elif snap["active"]:
                    text, color = "● Live  %d Hz  (%s)" % (snap["hz"], IMU_MODE_NAMES.get(snap["mode"], snap["mode"])), GREEN
                else:
                    text, color = ("● MPU data stopped" if self.imu.has_data else "● No MPU data yet"), GREY
                self.imu_lbl.configure(text=text, text_color=color)
                r, p, y = snap["rpy"]
                self.imu_rpy.configure(text="Roll %6.1f°   Pitch %6.1f°   Yaw %6.1f°" % (r, p, y))
        finally:
            self.root.after(250, self._imu_tick)

    def _demo_toggled(self):
        if self.demo_var.get() and not self._demo_on:
            self._demo_on = True
            self._demo_t0 = time.perf_counter()
            self._demo_tick()

    def _demo_tick(self):
        if not self.demo_var.get():
            self._demo_on = False
            return
        t = time.perf_counter() - self._demo_t0
        self.imu.feed_sample({"kind": "euler", "rpy": (35 * math.sin(0.9 * t), 25 * math.sin(0.6 * t + 1),
                                                      70 * math.sin(0.35 * t))}, source="demo")
        self.root.after(20, self._demo_tick)

    def _start_imu_udp(self):
        """The board sends binary 'MP' packets to UDP 4211. The Test Eyes tab's MPUReceiver already owns that port
        (a second socket would steal packets from its sensor graph), so the 3D tab just reads its history."""
        mpu = getattr(self.eyes_panel, "mpu", None)
        if mpu is None:
            self.log("MPU over WiFi is not available (mpu_receiver.py missing). MPU data over USB still works.", "sys")
            return
        self._mpu_last_t = 0.0
        mpu.start()                                         # no-op if the Test Eyes tab already started it
        self._mpu_poll()

    def _mpu_poll(self):
        mpu = self.eyes_panel.mpu
        try:
            if mpu._running:
                new = [h for h in list(mpu.history) if h[0] > self._mpu_last_t]
                if new:
                    self._mpu_last_t = new[-1][0]
                    now_wall, now_perf = time.time(), time.perf_counter()
                    for t, ax, ay, az, gx, gy, gz in new:
                        # the firmware leaves the MPU-6050 at its default ranges: +-2 g and +-250 deg/s
                        self.imu.feed_sample({"kind": "raw", "a": (ax, ay, az),
                                              "g": (gx / 131.0, gy / 131.0, gz / 131.0), "g_deg": True},
                                             t=now_perf - (now_wall - t), source="raw")
        finally:
            self.root.after(20, self._mpu_poll)

    # ---------------- Console page ----------------
    def _build_console_page(self, parent):
        page = ctk.CTkFrame(parent, fg_color="transparent")
        page.grid_columnconfigure((0, 1), weight=1, uniform="con")
        page.grid_rowconfigure(0, weight=1)

        def textbox(card):
            tb = ctk.CTkTextbox(card, fg_color="#14181c", text_color="#d6dde5", corner_radius=18,
                                font=("Courier New", 12), wrap="word", state="disabled",
                                scrollbar_button_color="#3a4148")
            tb.tag_config("tx", foreground="#7fd1ff")
            tb.tag_config("sys", foreground="#ffcf6b")
            tb.tag_config("hello", foreground="#9be37a")
            return tb

        left = make_card(page)
        left.grid(row=0, column=0, sticky="nsew", padx=(0, 5))
        left.grid_columnconfigure(0, weight=1)
        left.grid_rowconfigure(1, weight=1)
        card_title(left, "ESP32 console", sub="messages from the board").grid(row=0, column=0, sticky="w",
                                                                              padx=12, pady=(10, 5))
        self.console = textbox(left)
        self.console.grid(row=1, column=0, sticky="nsew", padx=8)
        send = ctk.CTkFrame(left, fg_color="transparent")
        send.grid(row=2, column=0, sticky="ew", padx=8, pady=7)
        send.grid_columnconfigure(0, weight=1)
        self.send_entry = entry(send, placeholder_text="Type a line to send to the board…")
        self.send_entry.grid(row=0, column=0, sticky="ew")
        self.send_entry.bind("<Return>", lambda ev: self.send_manual())
        pill(send, "Send", self.send_manual, kind="dark", width=80).grid(row=0, column=1, padx=(5, 0))

        right = make_card(page)
        right.grid(row=0, column=1, sticky="nsew", padx=(5, 0))
        right.grid_columnconfigure(0, weight=1)
        right.grid_rowconfigure(1, weight=1)
        card_title(right, "Server log", sub=SERVER_SCRIPT).grid(row=0, column=0, sticky="w", padx=12, pady=(10, 5))
        self.server_log = textbox(right)
        self.server_log.grid(row=1, column=0, sticky="nsew", padx=8, pady=(0, 8))
        return page

    # ---------------- dark status dock (like the timeline bar in the reference) ----------------
    def _build_dock(self, screen):
        dock = ctk.CTkFrame(screen, fg_color=DARK, corner_radius=22, height=46)
        dock.grid(row=3, column=0, sticky="ew", padx=13, pady=(2, 12))
        dock.grid_columnconfigure(1, weight=1)
        dock.grid_propagate(False)
        self.dock_dot = ctk.CTkLabel(dock, text="●", font=font(18), text_color="#9a9d97", width=30)
        self.dock_dot.grid(row=0, column=0, padx=(8, 0), pady=8)
        self.dock_text = ctk.CTkLabel(dock, text="", font=font(13), text_color="#f2f2ee", anchor="w")
        self.dock_text.grid(row=0, column=1, sticky="ew", padx=5)
        self.dock_server_btn = pill(dock, "▶  Start server", self.toggle_server, kind="accent", width=140, height=32,
                                    corner_radius=16)
        self.dock_server_btn.grid(row=0, column=2, padx=(5, 7), pady=7)
        pill(dock, "ⓘ  Creator", self.show_creator, kind="light", width=100, height=32,
             corner_radius=16).grid(row=0, column=1, sticky="e", padx=(5, 5), pady=7)

    def show_creator(self):
        win = ctk.CTkToplevel(self.root)
        win.title("Creator details")
        win.geometry("380x300")
        win.resizable(False, False)
        win.configure(fg_color=SCREEN)
        win.transient(self.root)
        win.after(100, win.focus_force)
        logo = self._robo_image(90)
        if logo is not None:
            ctk.CTkLabel(win, text="", image=logo).pack(pady=(16, 6))
        ctk.CTkLabel(win, text="Creator", font=font(11), text_color=MUTED).pack()
        ctk.CTkLabel(win, text=CREATOR["name"], font=font(20, True), text_color=TEXT).pack(pady=(0, 10))
        rows = ctk.CTkFrame(win, fg_color="transparent")
        rows.pack()
        ctk.CTkLabel(rows, text="GitHub", font=font(12), text_color=MUTED, anchor="w", width=60).grid(
            row=0, column=0, pady=3)
        g = ctk.CTkLabel(rows, text=CREATOR["github"], font=font(12), text_color="#2a6fdb", cursor="hand2")
        g.grid(row=0, column=1, sticky="w", pady=3)
        g.bind("<Button-1>", lambda e: webbrowser.open(CREATOR["github"]))
        ctk.CTkLabel(rows, text="Email", font=font(12), text_color=MUTED, anchor="w", width=60).grid(
            row=1, column=0, pady=3)
        m = ctk.CTkLabel(rows, text=CREATOR["email"], font=font(12), text_color="#2a6fdb", cursor="hand2")
        m.grid(row=1, column=1, sticky="w", pady=3)
        m.bind("<Button-1>", lambda e: webbrowser.open("mailto:" + CREATOR["email"]))
        pill(win, "Close", win.destroy, kind="dark", width=100, height=34, corner_radius=17,
             font=font(13)).pack(pady=16)

    # ------------------------------------------------------------------
    # page switching
    # ------------------------------------------------------------------
    def goto(self, name):
        if name == self.page:
            return
        if name == "eyes" and not self._enter_eyes():
            return
        if self.page == "eyes":
            self.eyes_panel.on_hide()
            self._save_settings()
        for f in self.pages.values():
            f.grid_remove()
        self.pages[name].grid(row=0, column=0, sticky="nsew")
        self.page = name
        if name in ("eyes", "imu"):                          # these pages are tall: give them the room
            self.stats_strip.grid_remove()
        else:
            self.stats_strip.grid()
        self._style_nav()
        if name == "eyes":
            self.eyes_panel.on_show()
        elif name == "chat":
            self.chat_entry.focus_set()
        elif name == "imu":
            self.root.after(60, self._ensure_viewer)          # after the page is on screen, so the web view can size itself

    def _enter_eyes(self):
        if self.server_running():
            if not messagebox.askyesno("Test Eyes",
                                       "The server and Test Eyes both control the OLED, so the server "
                                       "will be stopped first.\n\nContinue?"):
                return False
            self.stop_server()
        if self.board_ip:
            self.eyes_panel.set_host(self.board_ip)
        return True

    # ------------------------------------------------------------------
    # console helpers
    # ------------------------------------------------------------------
    def _append(self, widget, text, tag=None):
        widget.configure(state="normal")
        widget.insert("end", text + "\n", tag)
        if int(widget.index("end-1c").split(".")[0]) > 3000:          # keep the log small
            widget.delete("1.0", "500.0")
        widget.see("end")
        widget.configure(state="disabled")

    def log(self, text, tag=None):
        self._append(self.console, text, tag)

    def set_status(self, text, color):
        self.wifi_lbl.configure(text=text, text_color=color)
        self.dock_text.configure(text=text)
        self.dock_dot.configure(text_color=DOCK_COLORS.get(color, color))

    def set_state(self, state):
        self.state = state
        port = self._port_name()
        texts = {
            "disconnected": ("Not connected to the board. Looking for the ESP32 ... (or pick the COM port and press Connect).", GREY),
            "waiting": ("Connected to %s. Waiting for the board ... (try 'Reset board')" % port, ORANGE),
            "connecting": ("The board is connecting to WiFi %s ..." % (self.cur_ssid or ""), ORANGE),
            "setup": ("The board needs a WiFi network - scanning ...", ORANGE),
            "ask_ssid": ("Select your WiFi network, type the password and press 'Connect WiFi'.", BLUE),
            "ask_pass": ("Sending the password ...", ORANGE),
            "connected": ("WiFi connected: %s   -   robot IP %s" % (self.cur_ssid or "?", self.board_ip or "?"), GREEN),
            "error": ("Could not connect - check the password and try again.", RED),
        }
        text, color = texts.get(state, (state, GREY))
        self.set_status(text, color)
        self._refresh_stats()

    # ------------------------------------------------------------------
    # COM port
    # ------------------------------------------------------------------
    def _port_name(self):
        return self.port_var.get().split(" - ")[0].strip()

    def refresh_ports(self):
        if list_ports is None:
            return
        entries = ["%s - %s" % (p.device, p.description) for p in sorted(list_ports.comports(), key=lambda p: p.device)]
        self.port_combo.configure(values=entries or [""])
        cur = self._port_name()
        match = [e for e in entries if e.split(" - ")[0] == cur]
        if match:
            self.port_var.set(match[0])
        elif not cur and entries:
            self.port_var.set(entries[0])

    @staticmethod
    def _esp_score(p):
        """How likely is this serial port an ESP32 board? 0 = not at all."""
        text = ("%s %s %s" % (p.description or "", p.manufacturer or "", p.product or "")).lower()
        if "bluetooth" in text or "bth" in (p.hwid or "").lower():
            return 0
        score = 0
        if p.vid in ESP_VIDS:
            score += 10
        if any(w in text for w in ESP_WORDS):
            score += 5
        return score

    def find_esp32_port(self):
        """Return the device name of the most likely ESP32 port, or None."""
        if list_ports is None:
            return None
        ports = list(list_ports.comports())
        scored = sorted(((self._esp_score(p), p.device) for p in ports), reverse=True)
        if scored and scored[0][0] > 0:
            return scored[0][1]
        # unknown adapter: if there is exactly one non-Bluetooth port, it is probably the board
        others = [p.device for p in ports if "bluetooth" not in (p.description or "").lower()]
        return others[0] if len(others) == 1 else None

    def _auto_toggled(self):
        self._auto_paused = False
        self._auto_failed.clear()
        self._save_settings()

    def _auto_tick(self):
        try:
            if (self.auto_var.get() and not self._auto_paused and self._ser is None and list_ports is not None):
                self.refresh_ports()
                port = self.find_esp32_port()
                last = self._auto_failed.get(port)
                if port and (last is None or time.time() - last > AUTO_RETRY_S):
                    for e in self.port_combo.cget("values"):
                        if e.split(" - ")[0] == port:
                            self.port_var.set(e)
                            break
                    else:
                        self.port_var.set(port)
                    self.log("--- ESP32 detected on %s - connecting automatically ---" % port, "sys")
                    if not self.connect_serial(auto=True):
                        self._auto_failed[port] = time.time()
        finally:
            self.root.after(AUTO_SCAN_MS, self._auto_tick)

    def toggle_serial(self):
        if self._ser is not None:
            self._auto_paused = True          # user disconnected on purpose: don't reconnect by itself
            self.disconnect_serial()
        else:
            self._auto_paused = False
            self._auto_failed.clear()
            self.connect_serial()

    def connect_serial(self, auto=False):
        """Open the selected port. Returns True on success."""
        if serial is None:
            messagebox.showerror("pyserial missing", "Install it first:\n\n    pip install pyserial")
            return False
        port = self._port_name()
        if not port:
            if not auto:
                messagebox.showinfo("COM port", "Choose or type the COM port of the ESP32 (for example COM3).")
            return False
        try:
            ser = serial.Serial()
            ser.port, ser.baudrate, ser.timeout = port, BAUD, 0.1
            for line in ("dtr", "rts"):                       # keep the reset lines quiet while opening
                try:
                    setattr(ser, line, False)
                except (OSError, ValueError, serial.SerialException):
                    pass
            ser.open()
        except (OSError, serial.SerialException) as e:
            if auto:
                self.log("Could not open %s (%s). Is the Arduino Serial Monitor using it? Retrying in %d s."
                         % (port, e, AUTO_RETRY_S), "sys")
            else:
                messagebox.showerror("Cannot open %s" % port,
                                     "%s\n\nIs another program (Arduino Serial Monitor?) using this port?" % e)
            return False
        self._ser = ser
        self._lines_seen = 0
        self.nets.clear()
        self.net_list.clear()
        self.pending_ssid = self.pending_pass = None
        self.connect_btn.configure(text="Disconnect")
        self.log("--- opened %s at %d baud ---" % (port, BAUD), "sys")
        self.set_state("waiting")
        threading.Thread(target=self._reader, args=(ser,), daemon=True).start()
        if self.reset_var.get():
            self.root.after(150, self.reset_board)
        self.root.after(5000, self._no_output_hint)
        self._save_settings()
        return True

    def _no_output_hint(self):
        if self._ser is not None and self._lines_seen == 0:
            self.log("No messages yet. Press the EN / RESET button on the ESP32, or check that the "
                     "pi_eyes_stream sketch is uploaded.", "sys")

    def disconnect_serial(self):
        ser, self._ser = self._ser, None
        if ser is not None:
            try:
                ser.close()
            except (OSError, serial.SerialException):
                pass
        self.pending_ssid = self.pending_pass = None
        self.connect_btn.configure(text="Connect")
        self.log("--- port closed ---", "sys")
        self.set_state("disconnected")

    def reset_board(self):
        ser = self._ser
        if ser is None:
            self.log("Connect to the COM port first.", "sys")
            return
        self.nets.clear()
        self.net_list.clear()
        self.pending_ssid = self.pending_pass = None
        self.log("--- resetting the board ---", "sys")
        try:
            ser.dtr = False
            ser.rts = True
            time.sleep(0.1)
            ser.rts = False
        except (OSError, ValueError, serial.SerialException):
            self.log("This USB adapter can't reset the board - press the EN / RESET button instead.", "sys")
        self.set_state("waiting")

    def _reader(self, ser):
        buf = b""
        while self._ser is ser:
            try:
                data = ser.read(ser.in_waiting or 1)
            except Exception as e:                              # cable pulled, port closed ...
                if self._ser is ser:
                    self._ser_q.put(("lost", str(e)))
                return
            if not data:
                continue
            buf += data
            while b"\n" in buf:
                line, buf = buf.split(b"\n", 1)
                text = line.decode("utf-8", "replace").rstrip("\r")
                if self.imu.feed_line(text):                    # an MPU-6050 sample: it goes to the 3D tab, not the console
                    self._lines_seen += 1
                else:
                    self._ser_q.put(("line", text))

    def send_line(self, text, mask=False):
        ser = self._ser
        if ser is None:
            self.log("Not connected to the board.", "sys")
            return False
        try:
            ser.write((text + "\n").encode("utf-8"))
        except (OSError, serial.SerialException) as e:
            self.log("Send failed: %s" % e, "sys")
            return False
        self.log("» " + ("*" * len(text) if mask else text), "tx")
        return True

    def send_manual(self):
        text = self.send_entry.get()
        if text != "" and self.send_line(text):
            self.send_entry.delete(0, "end")

    # ------------------------------------------------------------------
    # what the board says
    # ------------------------------------------------------------------
    def handle_line(self, line):
        self._lines_seen += 1
        tag = "hello" if line.startswith("Hello, I am Mr. Pi") else None
        self.log(line, tag)

        m = NET_RE.match(line)
        if m:
            idx, ssid, rssi, sec = int(m.group(1)), m.group(2), int(m.group(3)), m.group(4)
            self.nets.append((idx, ssid, rssi, sec))
            self.net_list.add("%s    (%d dBm%s)" % (ssid, rssi, ", open" if sec == "open" else ""))
            return

        ip = IP_RE.search(line)
        if ip:
            self.board_ip = ip.group(1)
            if self.state in ("connecting", "setup", "ask_ssid", "ask_pass", "waiting", "connected"):
                self.set_state("connected")
            self._refresh_stats()
            self._save_settings()

        if line.startswith("Hello, I am Mr. Pi"):
            self.set_state("setup")
        elif line.startswith("Scanning for WiFi networks") or line.startswith("Available WiFi networks"):
            self.nets.clear()
            self.net_list.clear()
            if self.state != "ask_pass":
                self.set_state("setup")
        elif line.startswith("Step 1/2"):
            self.set_state("ask_ssid")
            self._advance()
        elif line.startswith("Step 2/2"):
            self.set_state("ask_pass")
            self._advance()
        elif line.startswith("Connecting to saved network:"):
            self.cur_ssid = line.split(":", 1)[1].strip()
            self.set_state("connecting")
        elif line.startswith("Connecting to ") and line.endswith("..."):
            self.cur_ssid = line[len("Connecting to "):-4].strip()
            self.set_state("connecting")
        elif line.startswith("Connected to ") and line.endswith("!"):
            self.cur_ssid = line[len("Connected to "):-1].strip()
            self.set_state("connected")
        elif line.startswith("Could not connect. Please check"):
            self.pending_ssid = self.pending_pass = None
            self.set_state("error")
        elif line.startswith("Could not reach "):
            self.set_status("Saved network not reachable - choose another with 'Scan / change'.", RED)
            self.state = "error"
        elif line.startswith("OLED not found"):
            self.set_status("The OLED was not found - check the wiring (SDA=21, SCL=22).", RED)
        elif line.startswith("=== AP MODE ==="):
            self.state = "connected"
            self.board_ip = "192.168.4.1"
            self.set_status("AP Mode active — connect your PC to the Mr. Pi WiFi network, then Start Server.", GREEN)
            self._refresh_stats()
            self._save_settings()

    def _advance(self):
        """Type the SSID / password the user chose as soon as the board asks for it."""
        if self.state == "ask_ssid" and self.pending_ssid is not None:
            text, self.pending_ssid = self.pending_ssid, None
            self.send_line(text)
        elif self.state == "ask_pass" and self.pending_pass is not None:
            text, self.pending_pass = self.pending_pass, None
            self.send_line(text, mask=True)

    # ------------------------------------------------------------------
    # WiFi buttons
    # ------------------------------------------------------------------
    def _on_net_select(self, index):
        if index < len(self.nets):
            self.ssid_var.set(self.nets[index][1])
            self.pass_entry.focus_set()

    def scan_wifi(self):
        if self._ser is None:
            messagebox.showinfo("WiFi", "Connect to the board's COM port first.")
            return
        if self.state == "ask_ssid":
            self.send_line("r")                              # board scans again
        elif self.state == "ask_pass":
            self.log("The board is waiting for the password - type it first, or press 'Reset board'.", "sys")
        elif self.state in ("setup",):
            pass                                             # already scanning
        else:
            self.send_line("wifi")                           # start WiFi setup on a running board

    def connect_wifi(self):
        if self._ser is None:
            messagebox.showinfo("WiFi", "Connect to the board's COM port first.")
            return
        ssid = self.ssid_var.get().strip()
        if not ssid:
            messagebox.showinfo("WiFi", "Select a network from the list (or type its name) first.")
            return
        in_list = any(n[1] == ssid for n in self.nets)
        # a purely numeric SSID would be read as a list number by the board, so send its list number instead
        ssid_input = str(next(n[0] for n in self.nets if n[1] == ssid)) \
            if (ssid.isdigit() and in_list and self.state == "ask_ssid") else ssid
        self.pending_ssid = ssid_input
        self.pending_pass = self.pass_var.get()
        if self.state in ("ask_ssid", "ask_pass"):
            self._advance()
        elif self.state != "setup":
            self.send_line("wifi")                           # open the setup first; the answers follow automatically
        self.set_status("Connecting to %s ..." % ssid, ORANGE)

    def start_ap_mode(self):
        """Tell the ESP32 to start its own WiFi network (Access Point mode)."""
        if self._ser is None:
            messagebox.showinfo("AP Mode", "Connect to the board's COM port first.")
            return
        self.send_line("ap")
        self.set_status("Starting AP mode — Mr. Pi will create its own WiFi network…", ORANGE)

    # ------------------------------------------------------------------
    # auto-detect board over WiFi (no USB needed)
    # ------------------------------------------------------------------
    def _probe_board(self):
        """Try to reach the ESP32 at the saved IP without USB serial."""
        ip = self.board_ip
        if not ip:
            return
        self.log("Probing %s over WiFi…" % ip, "sys")

        def work():
            try:
                ds = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
                ds.settimeout(2.0)
                ds.sendto(b"DISC", (ip, 4210))
                data, addr = ds.recvfrom(256)
                ds.close()
                text = data.decode("utf-8", "replace").strip()
                if text.startswith("PIEYES"):
                    lines = text.split("\n")
                    info = lines[3] if len(lines) > 3 else ""
                    self._ser_q.put(("probe_ok", info))
                else:
                    self._ser_q.put(("probe_fail", ip))
            except (OSError, socket.timeout):
                self._ser_q.put(("probe_fail", ip))

        threading.Thread(target=work, daemon=True).start()

    # ------------------------------------------------------------------
    # server
    # ------------------------------------------------------------------
    def server_running(self):
        return self._proc is not None and self._proc.poll() is None

    def toggle_server(self):
        if self.server_running():
            self.stop_server()
        else:
            self.start_server()

    def start_server(self):
        if self.server_running():
            return
        script = os.path.join(HERE, SERVER_SCRIPT)
        if not os.path.isfile(script):
            messagebox.showerror("Server", "%s was not found in\n%s" % (SERVER_SCRIPT, HERE))
            return
        env = dict(os.environ)
        env["PYTHONUNBUFFERED"] = "1"
        env["PYTHONIOENCODING"] = "utf-8"
        host = self.board_ip or self.eyes_panel.get_settings().get("host") or "pi-eyes.local"
        env["PI_EYES_HOST"] = host                           # chat_eyes_stream.py reads this (optional)
        flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
        try:
            self._proc = subprocess.Popen([sys.executable, "-u", SERVER_SCRIPT], cwd=HERE, env=env,
                                          stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                          text=True, encoding="utf-8", errors="replace",
                                          creationflags=flags)
        except OSError as e:
            messagebox.showerror("Server", "Could not start the server:\n%s" % e)
            return
        proc = self._proc
        threading.Thread(target=self._server_reader, args=(proc,), daemon=True).start()
        self._append(self.server_log, "--- python %s (robot at %s) ---" % (SERVER_SCRIPT, host), "sys")
        self.srv_phase = "starting"
        self._refresh_server_ui()

    def _server_reader(self, proc):
        try:
            for line in proc.stdout:
                self._srv_q.put(("line", proc, line.rstrip("\r\n")))
        except (OSError, ValueError):
            pass
        self._srv_q.put(("end", proc, "Server stopped (exit code %s)" % proc.wait()))

    def stop_server(self):
        proc = self._proc
        if proc is None or proc.poll() is not None:
            return
        proc.terminate()
        self.root.after(2000, lambda: proc.kill() if proc.poll() is None else None)

    def _server_ended(self):
        self.srv_phase = "off"
        self._refresh_server_ui()

    def _refresh_server_ui(self):
        """Update every widget that shows the server state (button, labels, chat chip, dock)."""
        phase = self.srv_phase
        running = phase != "off"
        self.server_btn.configure(text="■  STOP SERVER" if running else "▶  START SERVER",
                                  fg_color="#d9483b" if running else DARK,
                                  hover_color="#c13a2e" if running else DARK_HOVER)
        self.dock_server_btn.configure(text="■  Stop server" if running else "▶  Start server",
                                       fg_color="#d9483b" if running else ACCENT,
                                       hover_color="#c13a2e" if running else "#dfee2e",
                                       text_color=WHITE if running else DARK)
        label, color = {
            "off": ("Server is not running", GREY),
            "starting": ("Starting the server ...", ORANGE),
            "loading": ("Server running - loading the language model ...", ORANGE),
            "ready": ("Server running - chat is ready", GREEN),
        }[phase]
        self.server_lbl.configure(text=label, text_color=color)
        chip, chip_color = {
            "off": ("● Server offline", RED),
            "starting": ("● Starting ...", ORANGE),
            "loading": ("● Loading the model ...", ORANGE),
            "ready": ("● Pi is ready", GREEN),
        }[phase]
        self.chat_chip.configure(text=chip, text_color=chip_color)
        if running:
            self.chat_start_btn.pack_forget()
        else:
            self.chat_start_btn.pack(side="right", padx=(0, 5))
        self._refresh_stats()

    # ------------------------------------------------------------------
    # main loop
    # ------------------------------------------------------------------
    def _poll(self):
        try:
            while True:
                kind, payload = self._ser_q.get_nowait()
                if kind == "line":
                    self.handle_line(payload)
                elif kind == "lost":
                    self.log("--- connection to the board lost: %s ---" % payload, "sys")
                    self.disconnect_serial()
                elif kind == "probe_ok":
                    info = payload  # e.g. "STA:AWM" or "AP:MrPi-XXXX"
                    if info.startswith("STA:"):
                        self.cur_ssid = info[4:]
                    elif info.startswith("AP:"):
                        self.cur_ssid = info[3:]
                    self.state = "connected"
                    self._wifi_only = True
                    self.set_status("WiFi connected: %s   -   robot IP %s" % (self.cur_ssid or "?", self.board_ip or "?"), GREEN)
                    self.log("Board found at %s over WiFi (no USB needed)." % self.board_ip, "sys")
                    self._refresh_stats()
                elif kind == "probe_fail":
                    self.log("Board not reachable at %s — connect via USB or check the network." % payload, "sys")
        except queue.Empty:
            pass
        try:
            while True:
                kind, proc, text = self._srv_q.get_nowait()
                self._append(self.server_log, text, "sys" if kind == "end" else None)
                if proc is self._proc:
                    if kind == "end":
                        self._server_ended()
                    elif "Chat open at" in text and self.srv_phase == "starting":
                        self.srv_phase = "loading"
                        self._refresh_server_ui()
                    elif ("Model loaded" in text or "Warm-up failed" in text) and self.srv_phase != "off":
                        self.srv_phase = "ready"
                        self._refresh_server_ui()
        except queue.Empty:
            pass
        try:
            while True:
                kind, val = self._chat_q.get_nowait()
                self._handle_chat_event(kind, val)
        except queue.Empty:
            pass
        try:
            while True:
                self._handle_ui_action(self._ui_q.get_nowait())     # buttons pressed inside the 3D page
        except queue.Empty:
            pass
        self.root.after(50, self._poll)

    def quit(self):
        self._save_settings()
        self.stop_server()
        self.disconnect_serial()
        self.demo_var.set(False)
        self.viewer.stop()
        try:
            self.eyes_panel.shutdown()
        finally:
            self.root.destroy()

    def run(self):
        self.root.mainloop()


def main():
    missing = []
    if UI_IMPORT_ERROR is not None:
        name = getattr(UI_IMPORT_ERROR, "name", "") or ""
        if name == "roboeyes_emotions":
            missing.append("roboeyes_emotions.py (it must be in the same folder as this file)")
        elif name == "customtkinter":
            missing.append("customtkinter")
        elif name == "pygame":
            missing.append("pygame")
        else:
            missing.append(str(UI_IMPORT_ERROR))
    if serial is None:
        missing.append("pyserial")
    if missing:
        root = tk.Tk()
        root.withdraw()
        messagebox.showerror("Missing libraries",
                             "Please install / add:\n\n    " + "\n    ".join(missing) +
                             "\n\n(pip install customtkinter pyserial pygame)")
        return
    ControlCenter().run()


if __name__ == "__main__":
    main()