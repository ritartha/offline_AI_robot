# -*- coding: utf-8 -*-
"""
mpu_live_viewer.py - live viewer for the MPU-6050 data saved in mpu_latest.json

Reads the file every 100 ms and shows the values + two scrolling graphs, so you can compare
them with what Pi says in the chat.  No extra packages needed (only Python's built-in tkinter).

    python mpu_live_viewer.py                      # uses Data/mpu_latest.json next to this script
    python mpu_live_viewer.py --file C:\\path\\Data\\mpu_latest.json

Keys:   SPACE = capture a snapshot (timestamped line you can compare with Pi's answer)
        P     = pause / resume the display

The file is written by MPUReceiver (mpu_receiver.py) whenever the robot's packets arrive, so
start the Control Center / chat server first.
"""
import argparse
import collections
import csv
import json
import math
import os
import time
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

HERE = os.path.dirname(os.path.abspath(__file__))
DEFAULT_FILE = os.path.join(HERE, "Data", "mpu_latest.json")
POLL_MS = 100              # how often the file is read
STALE_AFTER = 2.0          # seconds without a new packet -> shown as "NO DATA"
PLOT_SECONDS = 30          # width of the graphs in seconds

BG, CARD, TEXT, MUTED = "#f2f1ec", "#ffffff", "#1d3b36", "#8a8f89"
GREEN, ORANGE, RED = "#2ea44f", "#e8912d", "#d64545"
C_X, C_Y, C_Z, C_T = "#e4572e", "#2e9e5b", "#2f6fdb", "#444444"


def read_snapshot(path):
    """-> (view dict, None) or (None, error text). 'age' and 'live' are recomputed for right now."""
    try:
        with open(path, "r", encoding="utf-8") as f:
            d = json.load(f)
    except FileNotFoundError:
        return None, "file not found"
    except (OSError, ValueError):
        return None, "could not read (file busy or half-written)"
    try:
        packet_time = d["time"] - (d.get("age_s") or 0.0)        # when the last packet really arrived
        age = time.time() - packet_time
        live = bool(d.get("live")) and age < STALE_AFTER
        a, g, t = d["accel_g"], d["gyro_dps"], d["tilt_deg"]
        return {
            "file_time": d["time"], "packet_time": packet_time, "age": age, "live": live,
            "status": d.get("status", "?") if live else "no data",
            "ax": a["x"], "ay": a["y"], "az": a["z"], "at": a["total"],
            "gx": g["x"], "gy": g["y"], "gz": g["z"],
            "roll": t["roll"], "pitch": t["pitch"],
            "shakes": d.get("shakes_detected", 0), "raw": d.get("raw", []),
        }, None
    except (KeyError, TypeError):
        return None, "unexpected file format"


class App:
    def __init__(self, root, path):
        self.root, self.path = root, path
        self.paused = False
        self.cur = None                                    # what is on screen right now
        self.last_file_time = None
        self.updates = collections.deque(maxlen=100)       # wall-clock times of new file versions
        self.hist = collections.deque()                    # (t, ax, ay, az, gx, gy, gz)
        self.captures = []                                 # list of dicts
        self.read_errors = 0

        root.title("MPU-6050 live viewer")
        root.geometry("1100x700")
        root.minsize(900, 600)
        root.configure(bg=BG)
        self._build()
        root.bind("<space>", lambda e: self.capture())
        root.bind("<Key-p>", lambda e: self.toggle_pause())
        self.poll()

    # ------------------------------------------------------------------ UI
    def _build(self):
        r = self.root
        r.columnconfigure(1, weight=1)
        r.rowconfigure(1, weight=1)

        # --- top bar ---
        top = tk.Frame(r, bg=BG)
        top.grid(row=0, column=0, columnspan=2, sticky="ew", padx=14, pady=(12, 6))
        self.dot = tk.Canvas(top, width=18, height=18, bg=BG, highlightthickness=0)
        self.dot.pack(side="left")
        self.dot_id = self.dot.create_oval(2, 2, 16, 16, fill=RED, outline="")
        self.lbl_state = tk.Label(top, text="starting...", bg=BG, fg=TEXT, font=("Segoe UI", 13, "bold"))
        self.lbl_state.pack(side="left", padx=8)
        self.lbl_info = tk.Label(top, text="", bg=BG, fg=MUTED, font=("Segoe UI", 10))
        self.lbl_info.pack(side="left", padx=8)
        self.btn_pause = ttk.Button(top, text="Pause (P)", command=self.toggle_pause)
        self.btn_pause.pack(side="right")
        ttk.Button(top, text="Capture (Space)", command=self.capture).pack(side="right", padx=8)

        # --- left: numbers ---
        left = tk.Frame(r, bg=BG)
        left.grid(row=1, column=0, sticky="ns", padx=(14, 7), pady=4)
        self.vars = {}
        self._card(left, "Acceleration (g)", [("x", "ax"), ("y", "ay"), ("z", "az"), ("total", "at")], 0)
        self._card(left, "Rotation speed (°/s)", [("x", "gx"), ("y", "gy"), ("z", "gz")], 1)
        self._card(left, "Tilt (°) - from gravity", [("roll", "roll"), ("pitch", "pitch")], 2)
        self._card(left, "State", [("status", "status"), ("shakes", "shakes"), ("raw", "raw")], 3)

        # --- right: graphs ---
        right = tk.Frame(r, bg=BG)
        right.grid(row=1, column=1, sticky="nsew", padx=(7, 14), pady=4)
        right.columnconfigure(0, weight=1)
        right.rowconfigure(0, weight=1)
        right.rowconfigure(1, weight=1)
        self.cv_acc = tk.Canvas(right, bg=CARD, highlightthickness=0)
        self.cv_acc.grid(row=0, column=0, sticky="nsew", pady=(0, 7))
        self.cv_gyr = tk.Canvas(right, bg=CARD, highlightthickness=0)
        self.cv_gyr.grid(row=1, column=0, sticky="nsew")

        # --- bottom: captured snapshots ---
        bot = tk.Frame(r, bg=BG)
        bot.grid(row=2, column=0, columnspan=2, sticky="ew", padx=14, pady=(6, 12))
        bot.columnconfigure(0, weight=1)
        head = tk.Frame(bot, bg=BG)
        head.grid(row=0, column=0, sticky="ew")
        tk.Label(head, text="Captured snapshots (compare these with Pi's answer)", bg=BG, fg=TEXT,
                 font=("Segoe UI", 10, "bold")).pack(side="left")
        ttk.Button(head, text="Clear", command=self.clear_captures).pack(side="right")
        ttk.Button(head, text="Save CSV…", command=self.save_csv).pack(side="right", padx=6)
        ttk.Button(head, text="Copy last", command=self.copy_last).pack(side="right")
        self.log = tk.Text(bot, height=6, bg=CARD, fg=TEXT, relief="flat", font=("Consolas", 10), wrap="none")
        self.log.grid(row=1, column=0, sticky="ew", pady=(4, 0))
        self.log.configure(state="disabled")

    def _card(self, parent, title, rows, r):
        f = tk.Frame(parent, bg=CARD, padx=14, pady=10)
        f.grid(row=r, column=0, sticky="ew", pady=(0, 8))
        tk.Label(f, text=title, bg=CARD, fg=MUTED, font=("Segoe UI", 9, "bold")).grid(row=0, column=0, columnspan=2, sticky="w")
        for i, (label, key) in enumerate(rows, start=1):
            tk.Label(f, text=label, bg=CARD, fg=TEXT, font=("Segoe UI", 11), width=7, anchor="w").grid(row=i, column=0, sticky="w")
            v = tk.StringVar(value="—")
            self.vars[key] = v
            small = key == "raw"                                  # the six raw numbers need a smaller font
            tk.Label(f, textvariable=v, bg=CARD, fg=TEXT, font=("Consolas", 10 if small else 15, "bold"),
                     anchor="e", width=28 if small else 16).grid(row=i, column=1, sticky="e")

    # ------------------------------------------------------------------ polling
    def poll(self):
        now = time.time()
        d, err = read_snapshot(self.path)
        if d is None:
            self.read_errors += 1
            if self.cur is None or err == "file not found":
                self._set_state(RED, "WAITING FOR FILE", "%s: %s" % (err, self.path))
            # on a transient read error keep showing the last values
        else:
            if d["file_time"] != self.last_file_time:                   # a new version of the file
                self.last_file_time = d["file_time"]
                self.updates.append(now)
                if d["live"]:
                    self.hist.append((now, d["ax"], d["ay"], d["az"], d["gx"], d["gy"], d["gz"]))
            while self.hist and now - self.hist[0][0] > PLOT_SECONDS:
                self.hist.popleft()
            if not self.paused:
                self.cur = d
                self._show(d, now)
        if not self.paused:
            self._draw(now)
        self.root.after(POLL_MS, self.poll)

    def _show(self, d, now):
        fmt = {"ax": "%+.3f", "ay": "%+.3f", "az": "%+.3f", "at": "%.3f", "gx": "%+.1f", "gy": "%+.1f",
               "gz": "%+.1f", "roll": "%+.1f", "pitch": "%+.1f"}
        for k, f in fmt.items():
            self.vars[k].set(f % d[k])
        self.vars["status"].set(d["status"])
        self.vars["shakes"].set(str(d["shakes"]))
        self.vars["raw"].set(" ".join(str(v) for v in d["raw"]) if d["raw"] else "—")
        rate = sum(1 for t in self.updates if now - t <= 1.0)
        if d["live"]:
            color = GREEN if d["age"] < 0.5 else ORANGE
            self._set_state(color, "LIVE", "packet age %.2f s   |   file updates %d/s   |   %s" % (d["age"], rate, self.path))
        else:
            self._set_state(RED, "NO DATA", "last packet %.1f s ago   |   %s" % (d["age"], self.path))

    def _set_state(self, color, text, info):
        self.dot.itemconfig(self.dot_id, fill=color)
        self.lbl_state.config(text=text)
        self.lbl_info.config(text=info)

    # ------------------------------------------------------------------ graphs
    def _draw(self, now):
        self._plot(self.cv_acc, "Acceleration (g)", (1, 2, 3), (C_X, C_Y, C_Z), ("x", "y", "z"), 2.0, now)
        self._plot(self.cv_gyr, "Rotation speed (°/s)", (4, 5, 6), (C_X, C_Y, C_Z), ("x", "y", "z"), 250.0, now)

    def _plot(self, cv, title, cols, colors, names, min_range, now):
        cv.delete("all")
        w, h = cv.winfo_width(), cv.winfo_height()
        if w < 60 or h < 60:
            return
        left, right, top, bottom = 52, 12, 26, 22
        pw, ph = w - left - right, h - top - bottom
        peak = max([abs(s[c]) for s in self.hist for c in cols] + [min_range])
        rng = math.ceil(peak / (min_range / 2.0)) * (min_range / 2.0)          # round up to a tidy scale
        cv.create_text(left, 12, text=title, anchor="w", fill=TEXT, font=("Segoe UI", 10, "bold"))
        for i, (n, c) in enumerate(zip(names, colors)):                         # legend
            cv.create_text(w - 12 - (len(names) - i) * 34, 12, text="— " + n, anchor="w", fill=c, font=("Segoe UI", 10, "bold"))
        for frac in (-1, -0.5, 0, 0.5, 1):                                      # grid
            y = top + ph * (0.5 - frac / 2.0)
            cv.create_line(left, y, left + pw, y, fill="#cfcfc8" if frac == 0 else "#ececE6")
            cv.create_text(left - 6, y, text=("%g" % (frac * rng)), anchor="e", fill=MUTED, font=("Consolas", 9))
        for sec in range(0, PLOT_SECONDS + 1, 5):                               # time marks
            x = left + pw - sec / PLOT_SECONDS * pw
            cv.create_line(x, top, x, top + ph, fill="#f3f3ee")
            if 0 < sec < PLOT_SECONDS:
                cv.create_text(x, top + ph + 3, text="-%ds" % sec, anchor="n", fill=MUTED, font=("Consolas", 8))
        for col, color in zip(cols, colors):
            pts = []
            for s in self.hist:
                pts.append(left + pw - (now - s[0]) / PLOT_SECONDS * pw)
                pts.append(top + ph * (0.5 - s[col] / rng / 2.0))
            if len(pts) >= 4:
                cv.create_line(*pts, fill=color, width=2)

    # ------------------------------------------------------------------ buttons
    def toggle_pause(self):
        self.paused = not self.paused
        self.btn_pause.config(text="Resume (P)" if self.paused else "Pause (P)")
        if self.paused:
            self._set_state(ORANGE, "PAUSED", "display frozen - press P to resume")

    def capture(self):
        d = self.cur
        if d is None:
            return
        stamp = time.strftime("%H:%M:%S") + (".%03d" % (int(time.time() * 1000) % 1000))
        rec = {"time": stamp, "live": d["live"], "status": d["status"], "ax": d["ax"], "ay": d["ay"], "az": d["az"],
               "total_g": d["at"], "gx": d["gx"], "gy": d["gy"], "gz": d["gz"], "roll": d["roll"],
               "pitch": d["pitch"], "shakes": d["shakes"], "age_s": round(d["age"], 2)}
        self.captures.append(rec)
        line = ("[%s] %-12s acc x=%+.2f y=%+.2f z=%+.2f |g|=%.2f  gyro x=%+.0f y=%+.0f z=%+.0f  "
                "roll=%+.0f pitch=%+.0f  shakes=%d\n" % (stamp, d["status"], d["ax"], d["ay"], d["az"], d["at"],
                                                         d["gx"], d["gy"], d["gz"], d["roll"], d["pitch"], d["shakes"]))
        self.log.configure(state="normal")
        self.log.insert("end", line)
        self.log.see("end")
        self.log.configure(state="disabled")

    def copy_last(self):
        text = self.log.get("end-2l", "end-1l").strip()
        if text:
            self.root.clipboard_clear()
            self.root.clipboard_append(text)

    def clear_captures(self):
        self.captures.clear()
        self.log.configure(state="normal")
        self.log.delete("1.0", "end")
        self.log.configure(state="disabled")

    def save_csv(self):
        if not self.captures:
            messagebox.showinfo("Save CSV", "Nothing captured yet - press Space first.")
            return
        path = filedialog.asksaveasfilename(defaultextension=".csv", filetypes=[("CSV", "*.csv")],
                                            initialfile="mpu_captures.csv")
        if path:
            with open(path, "w", newline="", encoding="utf-8") as f:
                w = csv.DictWriter(f, fieldnames=list(self.captures[0].keys()))
                w.writeheader()
                w.writerows(self.captures)


def main():
    ap = argparse.ArgumentParser(description="Live viewer for mpu_latest.json")
    ap.add_argument("--file", default=DEFAULT_FILE, help="path of mpu_latest.json (default: Data/ next to this script)")
    args = ap.parse_args()
    root = tk.Tk()
    App(root, os.path.abspath(args.file))
    root.mainloop()


if __name__ == "__main__":
    main()
