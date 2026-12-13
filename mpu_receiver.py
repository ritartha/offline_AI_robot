# -*- coding: utf-8 -*-
"""
mpu_receiver.py - receives MPU-6050 (GY-521) sensor data from the ESP32 over UDP
and detects shake events.

The ESP32 reads the accelerometer/gyroscope and sends 14-byte packets to the PC
on UDP port 4211:

    bytes 0-1   : b'MP'  (magic header)
    bytes 2-13  : six little-endian int16 values
                  ax, ay, az  (accelerometer, raw ±2 g  → ±16 384 LSB/g)
                  gx, gy, gz  (gyroscope,     raw ±250 °/s → ±131 LSB/(°/s))

Usage:
    from mpu_receiver import MPUReceiver

    mpu = MPUReceiver(on_shake=lambda: print("SHAKE!"))
    mpu.start()

    ax, ay, az, gx, gy, gz = mpu.latest        # raw int16 values
    history = list(mpu.history)                  # [(t, ax, ay, az, gx, gy, gz), ...]
"""
import collections
import json
import math
import os
import socket
import struct
import threading
import time

MPU_PORT = 4211                   # the ESP32 sends sensor packets here
HEADER = b"MP"
PACKET_SIZE = 14                  # 2 header + 6 × int16
HISTORY_SIZE = 200                # samples kept for plotting (~4 s at 50 Hz)

DATA_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "Data", "mpu_latest.json")
FILE_INTERVAL = 0.2               # seconds between writes of DATA_FILE (5 times per second)
GYRO_SCALE = 131.0                # LSB per deg/s at the default ±250 deg/s range
STALE_AFTER = 2.0                 # seconds without a packet before the data counts as "not live"

ACCEL_SCALE = 16384.0             # LSB per g at the default ±2 g range
SHAKE_THRESHOLD = 2.2             # total acceleration (in g) that counts as a shake
SHAKE_COOLDOWN = 0.25             # seconds - minimum gap between consecutive shake events

ANGRY_MIN = 3.5                   # seconds the angry/wobble reaction lasts at least
SHAKE_GAP = 0.8                   # seconds without a jolt before the shake counts as stopped
DIZZY_TIME = 1.5                  # seconds of dizzy eyes after the shake stops


class ShakeReaction:
    """Shake -> angry wobbling eyes (while shaking, min ANGRY_MIN s) -> dizzy (DIZZY_TIME s) -> done.

    Call shake() from the MPU thread on every jolt and update() from the UI loop;
    update() returns "wobble", "dizzy", "end" when the eyes should change, else None.
    """

    def __init__(self):
        self._last = 0.0              # time of the latest jolt
        self._seen = 0.0              # latest jolt already handled
        self._state = "idle"
        self._t = 0.0                 # when the current phase started

    @property
    def active(self):
        return self._state != "idle"

    def shake(self):
        self._last = time.time()

    def update(self, now=None):
        now = time.time() if now is None else now
        fresh = self._last != self._seen
        self._seen = self._last
        if self._state == "idle":
            if fresh:
                self._state, self._t = "angry", now
                return "wobble"
        elif self._state == "angry":
            if now - self._last >= SHAKE_GAP and now - self._t >= ANGRY_MIN:
                self._state, self._t = "dizzy", now
                return "dizzy"
        elif fresh:                                  # shaken again while dizzy
            self._state, self._t = "angry", now
            return "wobble"
        elif now - self._t >= DIZZY_TIME:
            self._state = "idle"
            return "end"
        return None


class MPUReceiver:
    """Listens for MPU-6050 data from the ESP32 and fires *on_shake* on jolts."""

    def __init__(self, port=MPU_PORT, on_shake=None, data_file=DATA_FILE):
        self.port = port
        self.on_shake = on_shake
        self.data_file = data_file             # None = do not write a file
        self.last_time = 0.0                   # wall-clock time of the latest packet
        self.shake_count = 0
        self.last_shake_time = 0.0
        self._last_write = 0.0
        self.latest = (0, 0, 0, 0, 0, 0)       # (ax, ay, az, gx, gy, gz) raw int16
        self.history = collections.deque(maxlen=HISTORY_SIZE)
        self._sock = None
        self._running = False
        self._last_shake = 0.0

    def start(self):
        """Begin listening in a background thread."""
        if self._running:
            return
        self._running = True
        self._sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self._sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            self._sock.bind(("", self.port))
        except OSError as e:
            print("MPU receiver: cannot bind UDP port %d (%s)" % (self.port, e))
            self._running = False
            return
        self._sock.settimeout(1.0)
        threading.Thread(target=self._loop, daemon=True).start()
        print("MPU-6050 receiver listening on UDP port %d" % self.port)

    def stop(self):
        self._running = False
        if self._sock:
            try:
                self._sock.close()
            except OSError:
                pass

    @property
    def active(self):
        """True once at least one reading has arrived."""
        return self._running and len(self.history) > 0

    def _loop(self):
        while self._running:
            try:
                data, _addr = self._sock.recvfrom(64)
            except socket.timeout:
                continue
            except OSError:
                break
            if len(data) != PACKET_SIZE or data[:2] != HEADER:
                continue
            ax, ay, az, gx, gy, gz = struct.unpack("<6h", data[2:])
            self.latest = (ax, ay, az, gx, gy, gz)
            now = time.time()
            self.last_time = now
            self.history.append((now, ax, ay, az, gx, gy, gz))

            # ---- shake detection ----
            mag = math.sqrt(ax * ax + ay * ay + az * az) / ACCEL_SCALE
            if mag > SHAKE_THRESHOLD and now - self._last_shake > SHAKE_COOLDOWN:
                self._last_shake = now
                self.shake_count += 1
                self.last_shake_time = now
                if self.on_shake:
                    try:
                        self.on_shake()
                    except Exception:
                        pass

            if self.data_file and now - self._last_write >= FILE_INTERVAL:
                self._last_write = now
                self.write_file()

    # ---------------- reading the data (variable / file / text for the LLM) ----------------
    def snapshot(self):
        """Latest reading in physical units as a dict (this is also what goes into the JSON file)."""
        ax, ay, az, gx, gy, gz = self.latest
        a = [v / ACCEL_SCALE for v in (ax, ay, az)]
        g = [v / GYRO_SCALE for v in (gx, gy, gz)]
        mag = math.sqrt(sum(v * v for v in a))
        now = time.time()
        age = (now - self.last_time) if self.last_time else None
        live = age is not None and age < STALE_AFTER
        # tilt from gravity - only meaningful while the robot is not accelerating
        roll = math.degrees(math.atan2(a[1], a[2]))
        pitch = math.degrees(math.atan2(-a[0], math.hypot(a[1], a[2])))
        if not live:
            status = "no data"
        elif now - self.last_shake_time < 1.0:
            status = "being shaken"
        elif abs(mag - 1.0) < 0.1 and max(abs(v) for v in g) < 10:
            status = "still"
        else:
            status = "moving"
        return {
            "time": round(now, 3), "live": live, "age_s": None if age is None else round(age, 2),
            "status": status,
            "accel_g": {"x": round(a[0], 3), "y": round(a[1], 3), "z": round(a[2], 3), "total": round(mag, 3)},
            "gyro_dps": {"x": round(g[0], 1), "y": round(g[1], 1), "z": round(g[2], 1)},
            "tilt_deg": {"roll": round(roll, 1), "pitch": round(pitch, 1)},
            "shakes_detected": self.shake_count,
            "raw": list(self.latest),
        }

    def write_file(self):
        """Write snapshot() to data_file. Atomic (temp file + rename) so readers never see half a file."""
        if not self.data_file:
            return
        tmp = self.data_file + ".tmp"
        try:
            os.makedirs(os.path.dirname(self.data_file), exist_ok=True)
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(self.snapshot(), f)
            os.replace(tmp, self.data_file)
        except OSError:
            pass                                # file busy (e.g. being read on Windows) - next write wins

    def describe(self):
        """One short paragraph with the live values, written for the language model to read."""
        return describe_snapshot(self.snapshot())


def describe_snapshot(d):
    """snapshot dict -> one short paragraph for the language model."""
    if not d or not d.get("live"):
        return "The motion sensor (MPU-6050) is not sending data right now, so there are no values."
    a, g, t = d["accel_g"], d["gyro_dps"], d["tilt_deg"]
    return ("Live MPU-6050 motion sensor reading (%.1f s old). Status: %s. "
            "Acceleration: x=%.2f g, y=%.2f g, z=%.2f g (total %.2f g; about 1.00 g means standing still). "
            "Rotation speed: x=%d, y=%d, z=%d degrees/second. "
            "Tilt: roll %d degrees, pitch %d degrees. Shakes detected so far: %d."
            % (d["age_s"], d["status"], a["x"], a["y"], a["z"], a["total"],
               int(round(g["x"])), int(round(g["y"])), int(round(g["z"])),
               int(round(t["roll"])), int(round(t["pitch"])), d["shakes_detected"]))


def read_file(path=DATA_FILE):
    """Read the JSON file written by ANY process running an MPUReceiver (e.g. the Control Center window).
    Returns the snapshot dict with 'age_s' / 'live' recomputed for right now, or None if unreadable."""
    try:
        with open(path, "r", encoding="utf-8") as f:
            d = json.load(f)
        packet_time = d["time"] - (d.get("age_s") or 0.0)      # when the last packet really arrived
        age = time.time() - packet_time
        d["age_s"] = round(age, 2)
        d["live"] = bool(d.get("live")) and age < STALE_AFTER
        if not d["live"]:
            d["status"] = "no data"
        return d
    except (OSError, ValueError, KeyError, TypeError):
        return None
