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
import math
import socket
import struct
import threading
import time

MPU_PORT = 4211                   # the ESP32 sends sensor packets here
HEADER = b"MP"
PACKET_SIZE = 14                  # 2 header + 6 × int16
HISTORY_SIZE = 200                # samples kept for plotting (~4 s at 50 Hz)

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

    def __init__(self, port=MPU_PORT, on_shake=None):
        self.port = port
        self.on_shake = on_shake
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
            self.history.append((now, ax, ay, az, gx, gy, gz))

            # ---- shake detection ----
            mag = math.sqrt(ax * ax + ay * ay + az * az) / ACCEL_SCALE
            if mag > SHAKE_THRESHOLD and now - self._last_shake > SHAKE_COOLDOWN:
                self._last_shake = now
                if self.on_shake:
                    try:
                        self.on_shake()
                    except Exception:
                        pass
