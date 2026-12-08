# -*- coding: utf-8 -*-
"""
roboeyes_gui.py - button control panel for roboeyes_emotions.py

Put this file in the SAME folder as roboeyes_emotions.py, then run:

    python roboeyes_gui.py

A pygame window shows the eyes; a tkinter window holds a button for every
emotion, plus look-pad, toggles, colours and demo controls.
Needs the latest roboeyes_emotions.py (shine / glow / grid toggles, puppy, sneeze).
Requires:  pip install pygame   (tkinter ships with Python)
"""
import time
import tkinter as tk
from tkinter import colorchooser, ttk

import pygame

import roboeyes_emotions as R

EMOJI = {
    "neutral": "😐", "smile": "😊", "laugh": "😂", "angry": "😠", "tired": "🥱",
    "sad": "😢", "surprised": "😲", "scared": "😨", "confused": "😕", "sleep": "😴",
    "love": "😍", "flirt": "😉", "starstruck": "🤩", "dizzy": "😵‍💫", "dead": "💀",
    "cry": "😭", "nervous": "😅", "suspicious": "🤨", "smug": "😏", "evil": "😈",
    "rage": "🤬", "meh": "😑", "bliss": "☺️", "music": "🎵", "thinking": "🤔",
    "alert": "❗", "shy": "🙈", "glitch": "👾", "boot": "⚡", "eyeroll": "🙄",
    "puppy": "🥺", "sneeze": "🤧",
}
COLS = 5
SCALE = 6


class App:
    def __init__(self):
        # ---- pygame window ----
        pygame.init()
        self.eyes = R.RoboEyes()
        self.screen = pygame.display.set_mode((self.eyes.sw * SCALE, self.eyes.sh * SCALE))
        pygame.display.set_caption("RoboEyes")

        self.state = {"autoblink": True, "idle": False, "curiosity": False, "cyclops": False,
                      "tint": True, "shine": True, "glow": True, "grid": False,
                      "color": R.CYAN, "demo": False, "demo_i": 0, "demo_t": 0.0}
        self.eyes.set_autoblink(True, 3, 2)
        self.grid = R.make_grid(self.screen.get_size(), SCALE)
        R.emo_neutral(self.eyes, self.state)
        self.running = True
        self.last = time.perf_counter()

        # ---- tkinter window ----
        self.root = tk.Tk()
        self.root.title("RoboEyes Controls")
        self.root.protocol("WM_DELETE_WINDOW", self.quit)
        self.status = tk.StringVar(value="Ready - click an emotion")
        self.follow = tk.BooleanVar(value=False)
        self.toggles = {}
        self._build_ui()

        self.root.after(16, self.tick)

    # ------------------------------------------------------------------
    def _build_ui(self):
        root = self.root
        pad = dict(padx=6, pady=4)

        def emotion_buttons(parent, names):
            for i, name in enumerate(names):
                b = ttk.Button(parent, text=f"{EMOJI.get(name, '')} {name.capitalize()}", width=13,
                               command=lambda n=name: self.cmd(n))
                b.grid(row=i // COLS, column=i % COLS, padx=2, pady=2, sticky="ew")

        basic = ttk.LabelFrame(root, text="Basic emotions")
        basic.grid(row=0, column=0, columnspan=2, sticky="ew", **pad)
        emotion_buttons(basic, R.BASIC)

        extra = ttk.LabelFrame(root, text="Creative emotions")
        extra.grid(row=1, column=0, columnspan=2, sticky="ew", **pad)
        emotion_buttons(extra, R.EXTRA)

        # actions
        act = ttk.LabelFrame(root, text="Actions")
        act.grid(row=2, column=0, columnspan=2, sticky="ew", **pad)
        for i, (label, c) in enumerate([("👁 Blink", "blink"), ("😉 Wink", "wink"),
                                        ("🎲 Random", "random"), ("▶ Demo", "demo"),
                                        ("■ Stop", "stop")]):
            ttk.Button(act, text=label, width=13, command=lambda c=c: self.cmd(c)).grid(
                row=0, column=i, padx=2, pady=2, sticky="ew")

        # look pad
        look = ttk.LabelFrame(root, text="Look")
        look.grid(row=3, column=0, sticky="nsew", **pad)
        pad_layout = [("↖", "nw"), ("↑", "n"), ("↗", "ne"),
                      ("←", "w"), ("●", "center"), ("→", "e"),
                      ("↙", "sw"), ("↓", "s"), ("↘", "se")]
        for i, (sym, d) in enumerate(pad_layout):
            ttk.Button(look, text=sym, width=4,
                       command=lambda d=d: self.cmd(f"look {d}")).grid(row=i // 3, column=i % 3, padx=2, pady=2)
        ttk.Checkbutton(look, text="Follow mouse (over eye window)", variable=self.follow).grid(
            row=3, column=0, columnspan=3, pady=(6, 2))

        # toggles + colours
        right = ttk.Frame(root)
        right.grid(row=3, column=1, sticky="nsew", **pad)

        tog = ttk.LabelFrame(right, text="Toggles")
        tog.pack(fill="x")
        for i, key in enumerate(["autoblink", "idle", "curiosity", "cyclops", "tint", "shine", "glow", "grid"]):
            var = tk.BooleanVar(value=self.state[key])
            self.toggles[key] = var
            ttk.Checkbutton(tog, text=key.capitalize(), variable=var,
                            command=lambda k=key, v=var: self.cmd(f"{k} {'on' if v.get() else 'off'}")
                            ).grid(row=i // 3, column=i % 3, sticky="w", padx=6, pady=2)

        col = ttk.LabelFrame(right, text="Eye colour")
        col.pack(fill="x", pady=(6, 0))
        for i, (name, rgb) in enumerate(R.COLORS.items()):
            hexc = "#%02x%02x%02x" % rgb
            fg = "black" if sum(rgb) > 380 else "white"
            tk.Button(col, text=name, bg=hexc, fg=fg, width=7, relief="raised",
                      command=lambda n=name: self.cmd(f"color {n}")).grid(
                row=i // 5, column=i % 5, padx=2, pady=2)
        ttk.Button(col, text="Custom…", command=self.pick_color).grid(row=2, column=0, columnspan=2, pady=2)

        ttk.Label(root, textvariable=self.status, relief="sunken", anchor="w").grid(
            row=4, column=0, columnspan=2, sticky="ew", padx=6, pady=(4, 6))

        for f in (basic, extra, act):
            for c in range(COLS):
                f.columnconfigure(c, weight=1)

    # ------------------------------------------------------------------
    def cmd(self, text):
        reply = R.run_command(self.eyes, text, self.state)
        if reply is None:
            self.quit()
            return
        if reply.strip():
            self.status.set(reply.strip())
        # keep checkboxes in sync (e.g. an emotion may reset autoblink)
        for k, v in self.toggles.items():
            v.set(self.state[k])

    def pick_color(self):
        rgb, hexc = colorchooser.askcolor(title="Pick eye colour")
        if hexc:
            self.cmd(f"color {hexc}")

    def quit(self):
        if not self.running:
            return
        self.running = False
        pygame.quit()
        self.root.destroy()

    # ------------------------------------------------------------------
    def tick(self):
        if not self.running:
            return
        now = time.perf_counter()
        dt = min(now - self.last, 0.05)
        self.last = now

        for ev in pygame.event.get():
            if ev.type == pygame.QUIT or (ev.type == pygame.KEYDOWN and ev.key == pygame.K_ESCAPE):
                self.quit()
                return

        if self.follow.get() and pygame.mouse.get_focused():
            mx, my = pygame.mouse.get_pos()
            w, h = self.screen.get_size()
            self.eyes.set_gaze(mx / w * 2 - 1, my / h * 2 - 1)

        R.tick_demo(self.eyes, self.state, dt)
        self.eyes.update(dt)
        small = self.eyes.render()
        R.present(self.screen, small, self.state, self.grid)      # scaling + glow + optional LED grid
        pygame.display.flip()

        self.root.after(16, self.tick)

    def run(self):
        self.root.mainloop()


if __name__ == "__main__":
    App().run()
