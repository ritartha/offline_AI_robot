# -*- coding: utf-8 -*-
"""
roboeyes_emotions.py - animated robot eyes (pygame) controlled by typing commands
in the terminal / cmd window you ran the file from.

    python roboeyes_emotions.py

Type an emotion (smile, angry, love, dizzy, evil ...), or:  help | demo | random

On a Raspberry Pi with an ST7920 128x64 LCD (see st7920.py for wiring):
    python roboeyes_emotions.py --lcd st7920 --headless

Requires:  pip install pygame   (+ spidev gpiozero for the LCD)
"""
import argparse
import math
import os
import queue
import random
import threading

import pygame

POSITIONS = {
    "N": (0, -1), "NE": (1, -1), "E": (1, 0), "SE": (1, 1),
    "S": (0, 1), "SW": (-1, 1), "W": (-1, 0), "NW": (-1, -1),
    "DEFAULT": (0, 0),
}


# =====================================================================
#  Small drawing helpers
# =====================================================================
def draw_heart(s, color, cx, cy, w, h):
    pts = []
    for i in range(36):
        t = i / 36 * 2 * math.pi
        hx = 16 * math.sin(t) ** 3
        hy = 13 * math.cos(t) - 5 * math.cos(2 * t) - 2 * math.cos(3 * t) - math.cos(4 * t)
        pts.append((cx + hx / 16 * (w / 2), cy - (hy + 2.5) / 14.5 * (h / 2)))
    pygame.draw.polygon(s, color, pts)


def draw_star(s, color, cx, cy, r, rot=0.0):
    pts = []
    for i in range(10):
        ang = rot - math.pi / 2 + i * math.pi / 5
        rad = r if i % 2 == 0 else r * 0.45
        pts.append((cx + rad * math.cos(ang), cy + rad * math.sin(ang)))
    pygame.draw.polygon(s, color, pts)


def stroke(s, color, pts, width):
    """Thick rounded polyline."""
    width = max(1, int(width))
    for a, b in zip(pts, pts[1:]):
        pygame.draw.line(s, color, a, b, width)
    for p in pts:
        pygame.draw.circle(s, color, (int(p[0]), int(p[1])), max(1, width // 2))


def teardrop(s, color, x, y, r):
    pygame.draw.circle(s, color, (int(x), int(y + r)), max(1, int(r)))
    pygame.draw.polygon(s, color, [(x, y - r * 1.6), (x - r * 0.9, y + r * 0.5), (x + r * 0.9, y + r * 0.5)])


def sparkle(s, color, x, y, r):
    k = 0.3
    pygame.draw.polygon(s, color, [(x, y - r), (x + r * k, y - r * k), (x + r, y), (x + r * k, y + r * k),
                                   (x, y + r), (x - r * k, y + r * k), (x - r, y), (x - r * k, y - r * k)])


# =====================================================================
#  Eye engine
# =====================================================================
class RoboEyes:
    def __init__(self, width=128, height=64, bg=(0, 0, 0), fg=(0, 230, 255)):
        self.sw, self.sh = width, height
        self.bg, self.fg = bg, fg
        self.surface = pygame.Surface((width, height))

        self.w = [36, 36]
        self.h = [36, 36]
        self.r = [8, 8]
        self.space = 10
        self.cyclops = False

        self.cw = [float(v) for v in self.w]
        self.ch = [float(v) for v in self.h]
        self.cspace = float(self.space)
        self.cx = self.cy = 0.0
        self.gaze = (0.0, 0.0)
        self.curiosity = False
        self.closed = [False, False]

        self.mood = "DEFAULT"              # may combine: "ANGRY+HAPPY"
        self.lid = {"TIRED": 0.0, "ANGRY": 0.0, "HAPPY": 0.0}

        self.style = "box"                 # box | heart | star | x | spiral | arc
        self.overlays = []                 # tears, sweat, zzz, hearts, sparkles, ...
        self.glitch = False
        self.script = None                 # optional fn(eyes, dt) for scripted behaviour
        self._rects = []
        self._fonts = {}

        self.hflicker = (False, 2)
        self.vflicker = (False, 2)
        self._oneshot_h_until = 0.0
        self._oneshot_v_until = 0.0

        self.t = 0.0
        self.autoblink = (False, 3.0, 2.0)
        self.idle = (False, 2.0, 2.0)
        self._next_blink = 0.0
        self._next_idle = 0.0
        self._reopen_at = None

        self.speed = 18.0
        self._snap_to_target()

    # ---- API ----
    def set_size(self, width=None, height=None, radius=None, space=None):
        if width is not None:
            self.w = list(width) if isinstance(width, (tuple, list)) else [width, width]
        if height is not None:
            self.h = list(height) if isinstance(height, (tuple, list)) else [height, height]
        if radius is not None:
            self.r = list(radius) if isinstance(radius, (tuple, list)) else [radius, radius]
        if space is not None:
            self.space = space

    def set_cyclops(self, on):      self.cyclops = bool(on)
    def set_curiosity(self, on):    self.curiosity = bool(on)
    def set_mood(self, mood):       self.mood = mood.upper()
    def set_gaze(self, x, y):       self.gaze = (max(-1, min(1, x)), max(-1, min(1, y)))
    def set_position(self, name):   self.set_gaze(*POSITIONS[name.upper()])
    def set_h_flicker(self, on, amplitude=2): self.hflicker = (on, amplitude)
    def set_v_flicker(self, on, amplitude=2): self.vflicker = (on, amplitude)

    def open(self, left=True, right=True):
        self.closed = [self.closed[0] and not left, self.closed[1] and not right]

    def close(self, left=True, right=True):
        self.closed = [self.closed[0] or left, self.closed[1] or right]

    def blink(self, left=True, right=True, duration=0.12):
        self.close(left, right)
        self._reopen_at = (self.t + duration, left, right)

    def laugh(self, duration=0.5):    self._oneshot_v_until = self.t + duration
    def confused(self, duration=0.5): self._oneshot_h_until = self.t + duration

    def set_autoblink(self, on, interval=3.0, variation=2.0):
        self.autoblink = (on, interval, variation)
        self._next_blink = self.t + interval + random.uniform(0, variation)

    def set_idle(self, on, interval=2.0, variation=2.0):
        self.idle = (on, interval, variation)
        self._next_idle = self.t + interval + random.uniform(0, variation)

    # ---- update ----
    def update(self, dt):
        self.t += dt
        if self.script:
            self.script(self, dt)

        on, interval, var = self.autoblink
        if on and self.t >= self._next_blink:
            self.blink()
            self._next_blink = self.t + interval + random.uniform(0, var)

        on, interval, var = self.idle
        if on and self.t >= self._next_idle:
            self.set_position(random.choice(list(POSITIONS)))
            self._next_idle = self.t + interval + random.uniform(0, var)

        if self._reopen_at and self.t >= self._reopen_at[0]:
            _, l, r = self._reopen_at
            self.open(l, r)
            self._reopen_at = None

        k = 1.0 - math.exp(-dt * self.speed)
        tw, th, tx, ty, tspace = self._targets()
        for i in range(2):
            self.cw[i] += (tw[i] - self.cw[i]) * k
            self.ch[i] += (th[i] - self.ch[i]) * k
        self.cspace += (tspace - self.cspace) * k
        self.cx += (tx - self.cx) * k
        self.cy += (ty - self.cy) * k

        active = self.mood.split("+")
        for name in self.lid:
            target = 0.5 if name in active else 0.0
            self.lid[name] += (target - self.lid[name]) * k

    # ---- draw ----
    def render(self):
        s = self.surface
        s.fill(self.bg)

        sign = 1 if int(self.t * 40) % 2 == 0 else -1
        ox = oy = 0
        if self.hflicker[0]:           ox = sign * self.hflicker[1]
        if self.vflicker[0]:           oy = sign * self.vflicker[1]
        if self.t < self._oneshot_h_until: ox = sign * 3
        if self.t < self._oneshot_v_until: oy = sign * 3

        color = self.fg
        if self.glitch and random.random() < 0.15:
            color = random.choice([(255, 0, 90), (0, 255, 130), (255, 255, 255)])

        self._rects = []
        n = 1 if self.cyclops else 2
        for i in range(n):
            w, h = self.cw[i], self.ch[i]
            x = self.cx + (0 if i == 0 else self.cw[0] + self.cspace) + ox
            y = self.cy + (max(self.h) - h) / 2 + oy
            x, y, w, h = int(round(x)), int(round(y)), max(1, int(round(w))), max(1, int(round(h)))
            self._rects.append((x, y, w, h))
            if self.style == "box":
                radius = max(0, min(self.r[i], h // 2, w // 2))
                pygame.draw.rect(s, color, (x, y, w, h), border_radius=radius)
                self._draw_lids(s, i, x, y, w, h, radius)
            else:
                self._draw_style(s, color, x, y, w, h)

        for name in self.overlays:
            getattr(self, "_ov_" + name)(s)

        if self.glitch and random.random() < 0.6:           # horizontal tearing
            for _ in range(random.randint(1, 3)):
                by = random.randint(0, self.sh - 6)
                bh = min(random.randint(2, 8), self.sh - by)
                dx = random.choice([-8, -5, 5, 8])
                band = s.subsurface((0, by, self.sw, bh)).copy()
                s.fill(self.bg, (0, by, self.sw, bh))
                s.blit(band, (dx, by))
        return s

    def _draw_lids(self, s, i, x, y, w, h, radius):
        left = (i == 0)
        top = y - 1
        tired = self.lid["TIRED"] * h
        angry = self.lid["ANGRY"] * h
        happy = self.lid["HAPPY"] * h
        if tired > 0.5:
            d = int(tired)
            pts = [(x, top), (x + w, top), (x, y + d - 1) if left else (x + w, y + d - 1)]
            pygame.draw.polygon(s, self.bg, pts)
        if angry > 0.5:
            d = int(angry)
            pts = [(x, top), (x + w, top), (x + w, y + d - 1) if left else (x, y + d - 1)]
            pygame.draw.polygon(s, self.bg, pts)
        if happy > 0.5:
            d = int(happy)
            pygame.draw.rect(s, self.bg, (x - 1, y + h - d + 1, w + 2, h), border_radius=radius)

    def _draw_style(self, s, c, x, y, w, h):
        cx, cy = x + w / 2, y + h / 2
        pulse = 1 + 0.07 * math.sin(self.t * 9)
        if self.style == "heart":
            draw_heart(s, c, cx, cy, w * pulse, h * pulse)
        elif self.style == "star":
            draw_star(s, c, cx, cy, min(w, h) / 2 * (1 + 0.1 * math.sin(self.t * 7)),
                      0.25 * math.sin(self.t * 3))
        elif self.style == "x":
            m, t = 0.18, max(3, int(w * 0.17))
            stroke(s, c, [(x + w * m, y + h * m), (x + w * (1 - m), y + h * (1 - m))], t)
            stroke(s, c, [(x + w * (1 - m), y + h * m), (x + w * m, y + h * (1 - m))], t)
        elif self.style == "spiral":
            pts, rmax, rot = [], min(w, h) / 2, self.t * 7
            for k in range(46):
                a = k / 45 * 2 * math.pi * 2.3 + rot
                r = rmax * k / 45
                pts.append((cx + r * math.cos(a), cy + r * math.sin(a)))
            stroke(s, c, pts, max(2, int(w * 0.08)))
        elif self.style == "arc":                           # happy closed eyes  ^ ^
            pts = []
            for k in range(25):
                a = math.pi * k / 24
                pts.append((cx + (w / 2) * math.cos(a), y + h * 0.75 - h * 0.5 * math.sin(a)))
            stroke(s, c, pts, max(4, int(w * 0.21)))

    # ---- overlays (extras drawn on top of the eyes) ----
    def _text(self, s, txt, size, color, cx, cy):
        font = self._fonts.get(size) or self._fonts.setdefault(size, pygame.font.Font(None, size))
        surf = font.render(txt, False, color)
        s.blit(surf, surf.get_rect(center=(int(cx), int(cy))))

    def _ov_tears(self, s):
        for idx, (x, y, w, h) in enumerate(self._rects):
            for k in range(2):
                ph = (self.t * 0.8 + k * 0.5 + idx * 0.27) % 1.0
                sy = y + h * 0.8
                ty = sy + ph * (self.sh - sy)
                if ty < self.sh - 3:
                    teardrop(s, (150, 205, 255), x + w * (0.3 + 0.4 * k), ty, 2.5)

    def _ov_sweat(self, s):
        ph = (self.t * 0.7) % 1.0
        teardrop(s, (130, 205, 255), self.sw * 0.82, 4 + ph * 24, 2 + (1 - ph))

    def _ov_zzz(self, s):
        for k in range(3):
            ph = (self.t * 0.5 + k / 3) % 1.0
            self._text(s, "Z", int(12 + 14 * ph), (190, 200, 255),
                       self.sw * 0.70 + ph * self.sw * 0.14, self.sh * 0.50 - ph * self.sh * 0.42)

    def _ov_hearts(self, s):
        for k in range(5):
            ph = (self.t * 0.45 + k * 0.2) % 1.0
            x = (self.sw * 0.11 if k % 2 == 0 else self.sw * 0.89) + math.sin(self.t * 3 + k * 2) * 3
            y = self.sh * (1.05 - ph * 1.1)
            size = 5 + (k % 3) * 2
            draw_heart(s, (255, 90, 150), x, y, size, size)

    def _ov_sparkles(self, s):
        spots = [(.10, .18), (.90, .15), (.08, .80), (.92, .82), (.50, .07)]
        for i, (fx, fy) in enumerate(spots):
            r = 1 + 5 * abs(math.sin(self.t * 4 + i * 1.7))
            sparkle(s, (255, 255, 200), self.sw * fx, self.sh * fy, r)

    def _ov_question(self, s):
        self._text(s, "?", 46, (255, 255, 255), self.sw * 0.87, self.sh * 0.42 + math.sin(self.t * 4) * 3)

    def _ov_exclaim(self, s):
        self._text(s, "!", 54, (255, 80, 60), self.sw * 0.90 + random.choice([-1, 0, 1]), self.sh * 0.5)

    def _ov_vein(self, s):
        cx, cy, size = self.sw * 0.86, self.sh * 0.16, 7 + 1.5 * math.sin(self.t * 12)
        for dx, dy in ((-1, -1), (1, -1), (1, 1), (-1, 1)):
            stroke(s, (255, 60, 60), [(cx + dx * size * 0.35, cy + dy * size),
                                      (cx + dx * size * 0.35, cy + dy * size * 0.35),
                                      (cx + dx * size, cy + dy * size * 0.35)], 2)

    def _ov_blush(self, s):
        for (x, y, w, h) in self._rects:
            by = y + h + 4
            if by < self.sh - 2:
                pygame.draw.ellipse(s, (255, 110, 150), (int(x + w * 0.1), int(by - 3), int(w * 0.8), 6))

    def _ov_notes(self, s):
        for k in range(3):
            ph = (self.t * 0.5 + k / 3) % 1.0
            x = self.sw * (0.10 if k % 2 == 0 else 0.86) + math.sin(self.t * 3 + k) * 2
            y = self.sh * (0.95 - ph * 0.85)
            c = (255, 225, 120)
            pygame.draw.ellipse(s, c, (int(x - 3), int(y - 2), 6, 4))
            pygame.draw.line(s, c, (x + 2, y), (x + 2, y - 9), 1)
            pygame.draw.line(s, c, (x + 2, y - 9), (x + 6, y - 6), 1)

    # ---- internal ----
    def _targets(self):
        n = 1 if self.cyclops else 2
        tw = [float(v) for v in self.w]
        th = [float(max(2, v)) for v in self.h]
        gx, gy = self.gaze

        if self.curiosity:
            if gx < -0.5:  th[0] += 8
            if gx > 0.5:   th[1 if n == 2 else 0] += 8

        for i in range(2):
            if self.closed[i]:
                th[i] = 1.0

        total_w = tw[0] if n == 1 else tw[0] + self.space + tw[1]
        tx = (self.sw - total_w) * (gx + 1) / 2
        ty = (self.sh - max(self.h)) * (gy + 1) / 2
        return tw, th, tx, ty, float(self.space)

    def _snap_to_target(self):
        tw, th, tx, ty, ts = self._targets()
        self.cw, self.ch, self.cx, self.cy, self.cspace = tw[:], th[:], tx, ty, ts


# =====================================================================
#  Emotions
#  Each emotion starts from a clean neutral face, then applies its look.
# =====================================================================
DEFAULT_SHAPE = dict(width=36, height=36, radius=8, space=10)
CYAN = (0, 230, 255)
COLORS = {"cyan": CYAN, "red": (255, 60, 50), "green": (60, 255, 120), "blue": (70, 130, 255),
          "yellow": (255, 220, 60), "orange": (255, 150, 40), "pink": (255, 100, 170),
          "purple": (170, 90, 255), "white": (255, 255, 255)}


def reset_face(e, s):
    """Back to a neutral face: eyes open, centred, normal size/colour, no extras."""
    e.set_size(**DEFAULT_SHAPE)
    e.set_mood("DEFAULT")
    e.set_gaze(0, 0)
    e.set_h_flicker(False)
    e.set_v_flicker(False)
    e.style, e.overlays, e.script, e.glitch = "box", [], None, False
    e.fg = s["color"]
    e.open()
    e.set_autoblink(s["autoblink"], 3, 2)


def tint(e, s, color):
    if s["tint"]:
        e.fg = color


def no_blink(e):
    e.set_autoblink(False)


def timeline(events):
    """events = [(seconds, fn(eyes))] -> a script that fires each step once."""
    st = {"t": 0.0, "i": 0}

    def script(e, dt):
        st["t"] += dt
        while st["i"] < len(events) and st["t"] >= events[st["i"]][0]:
            events[st["i"]][1](e)
            st["i"] += 1
    return script


# ---------- basics ----------
def emo_neutral(e, s):
    reset_face(e, s)


def emo_happy(e, s):
    reset_face(e, s); e.set_mood("HAPPY")


def emo_laugh(e, s):
    reset_face(e, s); e.set_mood("HAPPY"); e.laugh(2.5)


def emo_angry(e, s):
    reset_face(e, s); e.set_mood("ANGRY"); tint(e, s, (255, 90, 60))


def emo_tired(e, s):
    reset_face(e, s); e.set_mood("TIRED")


def emo_sad(e, s):
    reset_face(e, s); e.set_mood("TIRED"); e.set_size(height=30); e.set_gaze(0, 0.8)
    tint(e, s, (120, 160, 255))


def emo_surprised(e, s):
    reset_face(e, s); e.set_size(width=42, height=48, radius=14, space=8)


def emo_scared(e, s):
    reset_face(e, s)
    e.set_size(width=30, height=40, radius=12, space=14)
    e.set_h_flicker(True, 1); e.set_gaze(0, 0.4)
    tint(e, s, (220, 230, 255))


def emo_confused(e, s):
    reset_face(e, s); e.confused(1.5)


def emo_sleep(e, s):
    reset_face(e, s); e.set_mood("TIRED"); no_blink(e); e.close()
    e.overlays = ["zzz"]
    e.script = lambda eye, dt: eye.set_gaze(0, 0.1 + 0.08 * math.sin(eye.t * 1.6))   # breathing
    tint(e, s, (120, 150, 200))


# ---------- creative extras ----------
def emo_love(e, s):                                   # pulsing heart eyes + floating hearts
    reset_face(e, s)
    e.style = "heart"; e.set_size(width=40, height=38, space=8); no_blink(e)
    e.overlays = ["hearts"]; tint(e, s, (255, 70, 130))


def emo_flirt(e, s):                                  # winking smile + hearts
    reset_face(e, s)
    e.set_mood("HAPPY"); no_blink(e); e.close(left=False, right=True)
    e.overlays = ["hearts"]; tint(e, s, (255, 110, 170))


def emo_starstruck(e, s):                             # twinkling star eyes
    reset_face(e, s)
    e.style = "star"; e.set_size(width=42, height=42, space=6); no_blink(e)
    e.overlays = ["sparkles"]; tint(e, s, (255, 215, 60))


def emo_dizzy(e, s):                                  # spinning spirals, wobbling gaze
    reset_face(e, s)
    e.style = "spiral"; e.set_size(width=38, height=38); no_blink(e)
    e.script = lambda eye, dt: eye.set_gaze(0.25 * math.cos(eye.t * 3), 0.2 * math.sin(eye.t * 3))
    tint(e, s, (190, 110, 255))


def emo_wobble(e, s):                                 # angry eyes shaken about (used while the robot is shaken)
    reset_face(e, s)
    e.set_mood("ANGRY"); no_blink(e); e.set_h_flicker(True, 1)
    e.script = lambda eye, dt: eye.set_gaze(0.6 * math.sin(eye.t * 31), 0.2 * math.sin(eye.t * 23))
    tint(e, s, (255, 60, 40))


def emo_dead(e, s):                                   # x_x
    reset_face(e, s)
    e.style = "x"; e.set_size(width=34, height=34); no_blink(e)
    tint(e, s, (170, 170, 170))


def emo_cry(e, s):
    reset_face(e, s)
    e.set_mood("TIRED"); e.set_size(height=30); e.set_gaze(0, 0.3)
    e.overlays = ["tears"]; tint(e, s, (110, 170, 255))


def emo_nervous(e, s):                                # shifty eyes + sweat drop
    reset_face(e, s)
    e.set_size(width=30, height=38, radius=11, space=12)
    e.set_h_flicker(True, 1); e.set_gaze(-0.6, 0.2)
    e.overlays = ["sweat"]; tint(e, s, (230, 235, 255))

    def script(eye, dt):                              # glance left/right
        eye.set_gaze(-0.7 if int(eye.t / 1.2) % 2 == 0 else 0.5, 0.2)
    e.script = script


def emo_suspicious(e, s):                             # narrow eyes, side-eye back and forth
    reset_face(e, s)
    e.set_size(width=40, height=17, radius=6)
    e.script = lambda eye, dt: eye.set_gaze(-1 if int(eye.t / 1.4) % 2 == 0 else 1, 0)


def emo_smug(e, s):
    reset_face(e, s)
    e.set_mood("TIRED+HAPPY"); e.set_gaze(0.5, 0)


def emo_evil(e, s):                                   # grin + periodic evil laugh
    reset_face(e, s)
    e.set_mood("ANGRY+HAPPY"); tint(e, s, (190, 60, 255))
    st = {"next": 1.5}

    def script(eye, dt):
        if eye.t >= st["next"]:
            eye.laugh(0.9); st["next"] = eye.t + 3.0
    e.script = script


def emo_rage(e, s):
    reset_face(e, s)
    e.set_mood("ANGRY"); e.set_h_flicker(True, 1); e.overlays = ["vein"]
    tint(e, s, (255, 40, 30))


def emo_meh(e, s):                                    # flat, unimpressed
    reset_face(e, s)
    e.set_size(width=38, height=7, radius=3); e.set_gaze(0, 0.1)


def emo_bliss(e, s):                                  # ^ ^ content
    reset_face(e, s)
    e.style = "arc"; e.set_size(width=38, height=32); no_blink(e)


def emo_music(e, s):                                  # ^ ^ swaying with floating notes
    reset_face(e, s)
    e.style = "arc"; e.set_size(width=38, height=32); no_blink(e)
    e.overlays = ["notes"]
    e.script = lambda eye, dt: eye.set_gaze(0.3 * math.sin(eye.t * 4), 0.15 * math.sin(eye.t * 8))
    tint(e, s, (255, 225, 120))


def emo_thinking(e, s):
    reset_face(e, s)
    e.set_size(height=[36, 28]); e.set_gaze(-1, -0.6); e.overlays = ["question"]


def emo_alert(e, s):
    reset_face(e, s)
    e.set_size(width=34, height=50, radius=10, space=12)
    e.set_h_flicker(True, 1); e.overlays = ["exclaim"]; tint(e, s, (255, 210, 60))


def emo_shy(e, s):
    reset_face(e, s)
    e.set_mood("HAPPY"); e.set_size(width=30, height=28, radius=9)
    e.set_gaze(-0.6, -0.4); e.overlays = ["blush"]; tint(e, s, (255, 190, 210))


def emo_glitch(e, s):                                 # robot malfunction
    reset_face(e, s)
    e.glitch = True; e.set_h_flicker(True, 3)


def emo_boot(e, s):                                   # startup animation
    reset_face(e, s)
    e.close(); no_blink(e)

    def finish(eye):
        eye.set_mood("DEFAULT"); eye.set_autoblink(s["autoblink"], 3, 2); eye.script = None

    e.script = timeline([
        (0.4, lambda eye: eye.open()),
        (1.1, lambda eye: eye.set_position("W")),
        (1.7, lambda eye: eye.set_position("E")),
        (2.3, lambda eye: eye.set_position("DEFAULT")),
        (2.8, lambda eye: eye.blink()),
        (3.2, lambda eye: eye.set_mood("HAPPY")),
        (4.2, finish),
    ])


def emo_eyeroll(e, s):
    reset_face(e, s)
    e.set_mood("TIRED")
    st = {"t": 0.0}

    def script(eye, dt):
        st["t"] += dt
        if st["t"] < 1.3:
            a = math.pi + st["t"] / 1.3 * 2 * math.pi
            eye.set_gaze(0.9 * math.cos(a), 0.9 * math.sin(a))
        else:
            eye.set_gaze(0, 0); eye.script = None
    e.script = script


# name -> (function, aliases)
EMOTIONS = {
    # basics
    "neutral":    (emo_neutral,    ["normal", "default", "calm", "reset"]),
    "smile":      (emo_happy,      ["happy", "joy", "glad", "grin"]),
    "laugh":      (emo_laugh,      ["lol", "haha", "giggle"]),
    "angry":      (emo_angry,      ["mad", "annoyed"]),
    "tired":      (emo_tired,      ["sleepy"]),
    "sad":        (emo_sad,        ["unhappy", "down"]),
    "surprised":  (emo_surprised,  ["surprise", "shock", "wow"]),
    "scared":     (emo_scared,     ["afraid", "fear"]),
    "confused":   (emo_confused,   ["puzzled", "huh"]),
    "sleep":      (emo_sleep,      ["sleeping", "asleep"]),
    # creative extras
    "love":       (emo_love,       ["heart", "hearts", "inlove", "adore"]),
    "flirt":      (emo_flirt,      ["flirty", "kiss"]),
    "starstruck": (emo_starstruck, ["stars", "excited", "amazed"]),
    "dizzy":      (emo_dizzy,      ["hypnotized", "woozy"]),
    "wobble":     (emo_wobble,     ["shaken", "shake"]),
    "dead":       (emo_dead,       ["ko", "rip", "xx"]),
    "cry":        (emo_cry,        ["crying", "sob", "tears"]),
    "nervous":    (emo_nervous,    ["sweat", "worried", "anxious"]),
    "suspicious": (emo_suspicious, ["sus", "doubt", "skeptical"]),
    "smug":       (emo_smug,       ["proud", "confident", "cool"]),
    "evil":       (emo_evil,       ["mischievous", "devious", "plotting"]),
    "rage":       (emo_rage,       ["furious", "fury", "livid"]),
    "meh":        (emo_meh,        ["unamused", "deadpan", "bored", "blank"]),
    "bliss":      (emo_bliss,      ["content", "peaceful", "kawaii", "cute"]),
    "music":      (emo_music,      ["sing", "dance", "vibing"]),
    "thinking":   (emo_thinking,   ["think", "hmm", "pondering"]),
    "alert":      (emo_alert,      ["alarm", "warning", "notice"]),
    "shy":        (emo_shy,        ["embarrassed", "blush", "bashful"]),
    "glitch":     (emo_glitch,     ["error", "bug", "malfunction"]),
    "boot":       (emo_boot,       ["startup", "wakeup", "powerup"]),
    "eyeroll":    (emo_eyeroll,    ["roll", "whatever", "ugh"]),
}
ALIASES = {}
for _name, (_fn, _al) in EMOTIONS.items():
    ALIASES[_name] = _name
    for _a in _al:
        ALIASES[_a] = _name

BASIC = list(EMOTIONS)[:10]
EXTRA = list(EMOTIONS)[10:]

LOOKS = {"left": "W", "right": "E", "up": "N", "down": "S", "center": "DEFAULT",
         "centre": "DEFAULT", "n": "N", "ne": "NE", "e": "E", "se": "SE",
         "s": "S", "sw": "SW", "w": "W", "nw": "NW"}

HELP = f"""
Basic emotions : {', '.join(BASIC)}
Creative ones  : {', '.join(EXTRA)}
  (synonyms work too: happy, mad, wow, sus, lol, whatever ...)
Actions        : blink, wink, wake, random, demo (cycles through everything), stop
Look           : look left | right | up | down | center   (also ne, nw, se, sw)
Toggles        : autoblink / idle / curiosity / cyclops / tint   on|off
Colour         : color red|green|blue|yellow|orange|pink|purple|white|cyan|#rrggbb
Other          : help, quit
"""

DEMO_INTERVAL = 3.8


def toggle(state, key, arg, apply):
    state[key] = (arg == "on") if arg in ("on", "off") else not state[key]
    apply(state[key])
    return f"{key} {'on' if state[key] else 'off'}"


def parse_color(word):
    if word in COLORS:
        return COLORS[word]
    w = word.lstrip("#")
    if len(w) == 6:
        try:
            return tuple(int(w[i:i + 2], 16) for i in (0, 2, 4))
        except ValueError:
            pass
    return None


def run_command(eyes, line, state):
    """Execute one typed command. Returns a message, or None to quit."""
    words = line.lower().strip().split()
    if not words:
        return ""
    cmd, arg = words[0], (words[1] if len(words) > 1 else "")

    if cmd != "demo":
        state["demo"] = False                       # any other command stops the demo

    if cmd in ("quit", "exit", "q"):
        return None
    if cmd in ("help", "?", "h", "list"):
        return HELP
    if cmd in ALIASES:
        name = ALIASES[cmd]
        EMOTIONS[name][0](eyes, state)
        return f"-> {name}"
    if cmd == "random":
        name = random.choice([n for n in EMOTIONS if n != "neutral"])
        EMOTIONS[name][0](eyes, state)
        return f"-> {name}"
    if cmd == "demo":
        state.update(demo=True, demo_i=0, demo_t=DEMO_INTERVAL)   # first one fires immediately
        return "demo started - every emotion in turn (type 'stop' to end)"
    if cmd == "stop":
        return "stopped"
    if cmd == "blink":
        eyes.blink(); return "-> blink"
    if cmd == "wink":
        eyes.blink(left=True, right=False, duration=0.35); return "-> wink"
    if cmd in ("wake", "awake"):
        emo_neutral(eyes, state); return "-> awake"
    if cmd == "look":
        if arg in LOOKS:
            eyes.set_position(LOOKS[arg]); return f"-> looking {arg}"
        return "look where? try: look left / right / up / down / center"
    if cmd == "autoblink":
        return toggle(state, "autoblink", arg, lambda on: eyes.set_autoblink(on, 3, 2))
    if cmd == "idle":
        return toggle(state, "idle", arg, lambda on: eyes.set_idle(on, 2, 2))
    if cmd == "curiosity":
        return toggle(state, "curiosity", arg, eyes.set_curiosity)
    if cmd == "cyclops":
        return toggle(state, "cyclops", arg, eyes.set_cyclops)
    if cmd == "tint":
        return toggle(state, "tint", arg, lambda on: None) + " (emotion colours)"
    if cmd in ("color", "colour"):
        c = parse_color(arg) if arg else None
        if arg == "default":
            c = CYAN
        if c is None:
            return "colour? try: red, green, blue, yellow, orange, pink, purple, white, cyan or #rrggbb"
        state["color"] = c
        eyes.fg = c
        return f"colour -> {arg}"
    return f"unknown command '{cmd}' - type 'help' to see what I know"


def tick_demo(eyes, state, dt):
    if not state["demo"]:
        return
    state["demo_t"] += dt
    if state["demo_t"] >= DEMO_INTERVAL:
        state["demo_t"] = 0.0
        names = [n for n in EMOTIONS if n != "neutral"]
        name = names[state["demo_i"] % len(names)]
        state["demo_i"] += 1
        EMOTIONS[name][0](eyes, state)
        print(f"[demo] {name}")


# =====================================================================
#  Terminal input thread
# =====================================================================
def terminal_reader(commands, done):
    while True:
        try:
            line = input("emotion> ")
        except (EOFError, KeyboardInterrupt):
            commands.put("quit")
            return
        commands.put(line)
        done.wait()
        done.clear()
        if line.strip().lower() in ("quit", "exit", "q"):
            return


# =====================================================================
#  Main
# =====================================================================
def parse_args():
    p = argparse.ArgumentParser(description="RoboEyes - type emotions in the terminal.")
    p.add_argument("--lcd", choices=["st7920"], help="also show the eyes on a 128x64 ST7920 LCD (Raspberry Pi)")
    p.add_argument("--headless", action="store_true", help="no pygame window (Pi with only the LCD)")
    p.add_argument("--cs", type=int, default=25, help="LCD chip-select GPIO, BCM number (wired to the RS pin)")
    p.add_argument("--rst", type=int, default=None, help="LCD reset GPIO, BCM number (optional)")
    p.add_argument("--spi-bus", type=int, default=0)
    p.add_argument("--spi-dev", type=int, default=0)
    p.add_argument("--spi-speed", type=int, default=300_000, help="try 600000 / 1000000 once it works")
    p.add_argument("--spi-mode", type=int, default=0, choices=[0, 1, 2, 3])
    p.add_argument("--invert", action="store_true", help="swap lit/dark pixels on the LCD")
    p.add_argument("--flip", action="store_true", help="rotate the LCD picture 180 degrees")
    p.add_argument("--threshold", type=int, default=60, help="LCD brightness cut-off (0-255)")
    return p.parse_args()


def main():
    args = parse_args()
    if args.headless:
        os.environ["SDL_VIDEODRIVER"] = "dummy"
        os.environ["SDL_AUDIODRIVER"] = "dummy"
    pygame.init()
    scale = 6
    eyes = RoboEyes()
    screen = pygame.display.set_mode((eyes.sw * scale, eyes.sh * scale))
    pygame.display.set_caption("RoboEyes - type emotions in the terminal (try: love, evil, dizzy, demo, help)")
    clock = pygame.time.Clock()

    lcd = None
    if args.lcd == "st7920":
        from st7920 import ST7920
        lcd = ST7920(device=args.spi_dev, bus=args.spi_bus, cs_gpio=args.cs, rst_gpio=args.rst,
                     speed_hz=args.spi_speed, spi_mode=args.spi_mode, invert=args.invert,
                     threshold=args.threshold, flip=args.flip)
        print("ST7920 LCD initialised.")

    state = {"autoblink": True, "idle": False, "curiosity": False, "cyclops": False,
             "tint": True, "color": CYAN, "demo": False, "demo_i": 0, "demo_t": 0.0}
    eyes.set_autoblink(True, 3, 2)
    mouse_follow = False

    commands = queue.Queue()
    done = threading.Event()
    threading.Thread(target=terminal_reader, args=(commands, done), daemon=True).start()
    print("RoboEyes ready. Type an emotion (smile, angry, love, dizzy, evil ...), 'demo' or 'help'.")

    key_emotions = {pygame.K_1: "neutral", pygame.K_2: "smile", pygame.K_3: "tired", pygame.K_4: "angry"}
    looks = {pygame.K_UP: "N", pygame.K_DOWN: "S", pygame.K_LEFT: "W", pygame.K_RIGHT: "E",
             pygame.K_SPACE: "DEFAULT"}

    running = True
    try:
        while running:
            dt = clock.tick(30 if lcd else 60) / 1000.0

            while True:
                try:
                    line = commands.get_nowait()
                except queue.Empty:
                    break
                reply = run_command(eyes, line, state)
                if reply is None:
                    running = False
                elif reply:
                    print(reply)
                done.set()

            for ev in pygame.event.get():
                if ev.type == pygame.QUIT or (ev.type == pygame.KEYDOWN and ev.key == pygame.K_ESCAPE):
                    running = False
                elif ev.type == pygame.KEYDOWN:
                    if ev.key in key_emotions:
                        run_command(eyes, key_emotions[ev.key], state)
                    elif ev.key in looks:
                        eyes.set_position(looks[ev.key]); mouse_follow = False
                    elif ev.key == pygame.K_b: eyes.blink()
                    elif ev.key == pygame.K_l: run_command(eyes, "laugh", state)
                    elif ev.key == pygame.K_c: run_command(eyes, "confused", state)
                    elif ev.key == pygame.K_m: mouse_follow = not mouse_follow

            if mouse_follow:
                mx, my = pygame.mouse.get_pos()
                w, h = screen.get_size()
                eyes.set_gaze(mx / w * 2 - 1, my / h * 2 - 1)

            tick_demo(eyes, state, dt)
            eyes.update(dt)
            small = eyes.render()
            if lcd:
                lcd.show_surface(small)
            pygame.transform.scale(small, screen.get_size(), screen)
            pygame.display.flip()
    except KeyboardInterrupt:
        pass
    finally:
        if lcd:
            lcd.close()

    pygame.quit()
    os._exit(0)


if __name__ == "__main__":
    main()
