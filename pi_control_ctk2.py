# -*- coding: utf-8 -*-
"""
pi_control_ctk.py - Mr. Pi control centre (CustomTkinter edition)

  Setup    1. The ESP32 is auto-detected and connected (or pick the COM port by hand; replaces the Arduino Serial Monitor).
           2. Choose your WiFi network from the list, type the password, "Connect WiFi".
           3. Press START SERVER to run chat_eyes_stream.py.
  Chat     Talk to Pi right here - no browser needed (needs the server running).
  Test Eyes  Try every emotion on the OLED.
  Console  The ESP32's messages and the server log.

Put this file in the SAME folder as   eyes_panel_ctk.py, roboeyes_emotions.py
and chat_eyes_stream.py, then run:

    pip install customtkinter pyserial pygame        (numpy is optional, makes the eyes smoother)
    python pi_control_ctk.py

The ESP32 must run pi_eyes_stream.ino (115200 baud).
"""
import json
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
from tkinter import messagebox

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

ROBO_IMAGE = os.path.join(HERE, "BitsAndVoltsLogo.png")        # the Bits & Volts logo

CREATOR = {"name": "Ritartha Chaki",
           "github": "https://github.com/ritartha",
           "email": "ritartha@gmail.com"}

NAV = [("setup", "⚙  Setup"), ("chat", "💬  Chat"), ("eyes", "👁  Test Eyes"), ("console", "▤  Console")]


def short(text, n=20):
    text = text or "—"
    return text if len(text) <= n else text[:n - 1] + "…"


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

        self.page = None
        self._robo = {}
        self._build_ui()
        self.refresh_ports()
        self.root.protocol("WM_DELETE_WINDOW", self.quit)
        self.root.after(50, self._poll)
        self.root.after(600, self._auto_tick)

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
        ava_img = self._robo_image(38)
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
        if name == "eyes":                                   # the eyes page is tall: give it the room
            self.stats_strip.grid_remove()
        else:
            self.stats_strip.grid()
        self._style_nav()
        if name == "eyes":
            self.eyes_panel.on_show()
        elif name == "chat":
            self.chat_entry.focus_set()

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
                self._ser_q.put(("line", line.decode("utf-8", "replace").rstrip("\r")))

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
        self.root.after(50, self._poll)

    def quit(self):
        self._save_settings()
        self.stop_server()
        self.disconnect_serial()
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