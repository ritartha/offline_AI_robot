# -*- coding: utf-8 -*-
"""
pi_control.py - Mr. Pi control centre

  1. Pick the ESP32's COM port and connect (this replaces the Arduino Serial Monitor).
  2. The board's messages show up in the console; choose your WiFi network from the
     list, type the password and press "Connect WiFi".
  3. Press START SERVER to run chat_eyes_stream.py, or "Test Eyes" to try the emotions
     on the OLED (page with a RETURN button).

Put this file in the SAME folder as   eyes_panel.py, roboeyes_emotions.py
and chat_eyes_stream.py, then run:

    pip install pyserial pygame        (numpy is optional, makes the eyes smoother)
    python pi_control.py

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
import webbrowser
from tkinter import messagebox, scrolledtext, ttk

try:
    import serial
    from serial.tools import list_ports
except ImportError:
    serial = None
    list_ports = None

HERE = os.path.dirname(os.path.abspath(__file__))
SETTINGS_FILE = os.path.join(HERE, "pi_control_settings.json")
SERVER_SCRIPT = "chat_eyes_stream.py"
SERVER_URL = "http://localhost:8000"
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

GREY, ORANGE, GREEN, RED, BLUE = "#777777", "#c77700", "#1a8a2e", "#c62828", "#1565c0"


class ControlCenter:
    def __init__(self):
        self.root = tk.Tk()
        self.root.title("Mr. Pi Control Center")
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
    # layout
    # ------------------------------------------------------------------
    def _build_ui(self):
        from eyes_panel import EyesPanel            # imported here so a missing library shows a clear message

        container = ttk.Frame(self.root)
        container.pack(fill="both", expand=True)
        container.rowconfigure(0, weight=1)
        container.columnconfigure(0, weight=1)

        # ---------------- page 1: setup + server ----------------
        page = ttk.Frame(container)
        page.grid(row=0, column=0, sticky="nsew")
        page.columnconfigure(1, weight=1)
        page.rowconfigure(0, weight=1)
        self.server_page = page

        left = ttk.Frame(page)
        left.grid(row=0, column=0, sticky="ns", padx=8, pady=8)
        right = ttk.Frame(page)
        right.grid(row=0, column=1, sticky="nsew", padx=(0, 8), pady=8)
        right.rowconfigure(0, weight=1)
        right.columnconfigure(0, weight=1)

        # --- 1. board ---
        box = ttk.LabelFrame(left, text="1. ESP32 board (USB cable)")
        box.pack(fill="x")
        self.port_var = tk.StringVar(value=self.settings.get("port", ""))
        self.reset_var = tk.BooleanVar(value=bool(self.settings.get("reset_on_connect", True)))
        self.auto_var = tk.BooleanVar(value=bool(self.settings.get("auto_connect", True)))
        self.auto_var.trace_add("write", lambda *_: self._auto_toggled())
        ttk.Label(box, text="COM port:").grid(row=0, column=0, sticky="w", padx=6, pady=(6, 2))
        self.port_combo = ttk.Combobox(box, textvariable=self.port_var, width=34)
        self.port_combo.grid(row=0, column=1, padx=2, pady=(6, 2))
        ttk.Button(box, text="⟳", width=3, command=self.refresh_ports).grid(row=0, column=2, padx=(2, 6), pady=(6, 2))
        row = ttk.Frame(box)
        row.grid(row=1, column=0, columnspan=3, sticky="ew", padx=6, pady=2)
        self.connect_btn = ttk.Button(row, text="Connect", width=12, command=self.toggle_serial)
        self.connect_btn.pack(side="left")
        ttk.Button(row, text="Reset board", width=12, command=self.reset_board).pack(side="left", padx=4)
        ttk.Checkbutton(box, text="Auto-detect and connect the ESP32", variable=self.auto_var).grid(
            row=2, column=0, columnspan=3, sticky="w", padx=6, pady=(0, 0))
        ttk.Checkbutton(box, text="Reset the board when connecting (recommended)", variable=self.reset_var).grid(
            row=3, column=0, columnspan=3, sticky="w", padx=6, pady=(0, 6))

        # --- 2. WiFi ---
        wf = ttk.LabelFrame(left, text="2. WiFi for the robot")
        wf.pack(fill="x", pady=(8, 0))
        self.wifi_lbl = tk.Label(wf, text="", anchor="w", justify="left", wraplength=360, fg=GREY)
        self.wifi_lbl.pack(fill="x", padx=6, pady=(6, 2))
        lb_row = ttk.Frame(wf)
        lb_row.pack(fill="x", padx=6)
        self.net_list = tk.Listbox(lb_row, height=8, width=44, exportselection=False)
        sb = ttk.Scrollbar(lb_row, orient="vertical", command=self.net_list.yview)
        self.net_list.configure(yscrollcommand=sb.set)
        self.net_list.pack(side="left", fill="both", expand=True)
        sb.pack(side="left", fill="y")
        self.net_list.bind("<<ListboxSelect>>", self._on_net_select)
        ttk.Button(wf, text="Scan / change WiFi", command=self.scan_wifi).pack(anchor="w", padx=6, pady=(4, 2))
        row_ap = ttk.Frame(wf)
        row_ap.pack(fill="x", padx=6, pady=(0, 2))
        ttk.Button(row_ap, text="Connect WiFi", command=self.connect_wifi).pack(side="left")
        ttk.Button(row_ap, text="📡 AP Mode", command=self.start_ap_mode).pack(side="left", padx=(4, 0))

        form = ttk.Frame(wf)
        form.pack(fill="x", padx=6, pady=(2, 2))
        self.ssid_var = tk.StringVar()
        self.pass_var = tk.StringVar()
        self.show_pw = tk.BooleanVar(value=False)
        ttk.Label(form, text="SSID:").grid(row=0, column=0, sticky="e", pady=2)
        ttk.Entry(form, textvariable=self.ssid_var, width=34).grid(row=0, column=1, padx=4, pady=2, sticky="w")
        ttk.Label(form, text="Password:").grid(row=1, column=0, sticky="e", pady=2)
        self.pass_entry = ttk.Entry(form, textvariable=self.pass_var, width=34, show="•")
        self.pass_entry.grid(row=1, column=1, padx=4, pady=2, sticky="w")
        self.pass_entry.bind("<Return>", lambda e: self.connect_wifi())
        ttk.Checkbutton(form, text="Show password", variable=self.show_pw, command=self._toggle_pw).grid(
            row=2, column=1, sticky="w", padx=4)

        # --- 3. server ---
        sv = ttk.LabelFrame(left, text="3. Run")
        sv.pack(fill="x", pady=(8, 0))
        self.server_btn = ttk.Button(sv, text="▶  START SERVER", command=self.toggle_server)
        self.server_btn.pack(fill="x", padx=6, pady=(8, 3), ipady=6)
        row2 = ttk.Frame(sv)
        row2.pack(fill="x", padx=6, pady=(0, 3))
        self.chat_btn = ttk.Button(row2, text="Open chat page", command=lambda: webbrowser.open(SERVER_URL),
                                   state="disabled")
        self.chat_btn.pack(side="left", fill="x", expand=True)
        ttk.Button(row2, text="Test Eyes  →", command=self.open_test_eyes).pack(side="left", fill="x",
                                                                                expand=True, padx=(4, 0))
        self.server_lbl = tk.Label(sv, text="Server is not running", anchor="w", fg=GREY)
        self.server_lbl.pack(fill="x", padx=6, pady=(0, 6))

        # --- right: consoles ---
        nb = ttk.Notebook(right)
        nb.grid(row=0, column=0, sticky="nsew")
        con = ttk.Frame(nb)
        nb.add(con, text="ESP32 console")
        con.rowconfigure(0, weight=1)
        con.columnconfigure(0, weight=1)
        self.console = scrolledtext.ScrolledText(con, width=70, height=26, state="disabled", wrap="word",
                                                 font=("Courier New", 10), bg="#101418", fg="#d6dde5")
        self.console.grid(row=0, column=0, columnspan=3, sticky="nsew")
        self.console.tag_configure("tx", foreground="#7fd1ff")
        self.console.tag_configure("sys", foreground="#ffcf6b")
        self.console.tag_configure("hello", foreground="#9be37a")
        self.send_var = tk.StringVar()
        ttk.Label(con, text="Send:").grid(row=1, column=0, padx=(6, 2), pady=4)
        send_entry = ttk.Entry(con, textvariable=self.send_var)
        send_entry.grid(row=1, column=1, sticky="ew", pady=4)
        send_entry.bind("<Return>", lambda e: self.send_manual())
        ttk.Button(con, text="Send", width=8, command=self.send_manual).grid(row=1, column=2, padx=6)
        con.columnconfigure(1, weight=1)

        slog = ttk.Frame(nb)
        nb.add(slog, text="Server log")
        slog.rowconfigure(0, weight=1)
        slog.columnconfigure(0, weight=1)
        self.server_log = scrolledtext.ScrolledText(slog, width=70, height=26, state="disabled", wrap="word",
                                                    font=("Courier New", 10), bg="#101418", fg="#d6dde5")
        self.server_log.grid(row=0, column=0, sticky="nsew")
        self.notebook = nb

        # ---------------- page 2: Test Eyes ----------------
        self.eyes_panel = EyesPanel(container, on_return=self.show_server_page, settings=self.settings)
        self.eyes_panel.grid(row=0, column=0, sticky="nsew")

        self.set_state("disconnected")
        self.server_page.tkraise()
        self.log("Welcome! Choose the COM port of your ESP32 and press Connect.", "sys")

        # Auto-detect: if we have a saved board IP, probe it over WiFi
        if self.board_ip:
            self.root.after(300, self._probe_board)

    def _toggle_pw(self):
        self.pass_entry.configure(show="" if self.show_pw.get() else "•")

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
        self.wifi_lbl.configure(text=text, fg=color)

    def set_state(self, state):
        self.state = state
        port = self._port_name()
        texts = {
            "disconnected": ("Not connected to the board. Looking for the ESP32 ... (or pick the COM port above).", GREY),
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

    # ------------------------------------------------------------------
    # COM port
    # ------------------------------------------------------------------
    def _port_name(self):
        return self.port_var.get().split(" - ")[0].strip()

    def refresh_ports(self):
        if list_ports is None:
            return
        entries = ["%s - %s" % (p.device, p.description) for p in sorted(list_ports.comports(), key=lambda p: p.device)]
        self.port_combo["values"] = entries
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
                    for e in self.port_combo["values"]:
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
        self.net_list.delete(0, "end")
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
        self.net_list.delete(0, "end")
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
        text = self.send_var.get()
        if text != "" and self.send_line(text):
            self.send_var.set("")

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
            self.net_list.insert("end", "%s    (%d dBm%s)" % (ssid, rssi, ", open" if sec == "open" else ""))
            return

        ip = IP_RE.search(line)
        if ip:
            self.board_ip = ip.group(1)
            if self.state in ("connecting", "setup", "ask_ssid", "ask_pass", "waiting", "connected"):
                self.set_state("connected")
            self._save_settings()

        if line.startswith("Hello, I am Mr. Pi"):
            self.set_state("setup")
        elif line.startswith("Scanning for WiFi networks") or line.startswith("Available WiFi networks"):
            self.nets.clear()
            self.net_list.delete(0, "end")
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
            self.set_status("Saved network not reachable - choose another with 'Scan / change WiFi'.", RED)
            self.state = "error"
        elif line.startswith("OLED not found"):
            self.set_status("The OLED was not found - check the wiring (SDA=21, SCL=22).", RED)
        elif line.startswith("=== AP MODE ==="):
            self.state = "connected"
            self.board_ip = "192.168.4.1"
            self.set_status("AP Mode active — connect your PC to the Mr. Pi WiFi network, then Start Server.", GREEN)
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
    def _on_net_select(self, _ev=None):
        sel = self.net_list.curselection()
        if sel and sel[0] < len(self.nets):
            self.ssid_var.set(self.nets[sel[0]][1])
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
        self.notebook.select(1)
        self.server_btn.configure(text="■  STOP SERVER")
        self.chat_btn.configure(state="normal")
        self.server_lbl.configure(text="Server running  -  chat page: %s" % SERVER_URL, fg=GREEN)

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
        self.server_btn.configure(text="▶  START SERVER")
        self.chat_btn.configure(state="disabled")
        self.server_lbl.configure(text="Server is not running", fg=GREY)

    # ------------------------------------------------------------------
    # pages
    # ------------------------------------------------------------------
    def open_test_eyes(self):
        if self.server_running():
            if not messagebox.askyesno("Test Eyes",
                                       "The server and Test Eyes both control the OLED, so the server "
                                       "will be stopped first.\n\nContinue?"):
                return
            self.stop_server()
        if self.board_ip:
            self.eyes_panel.set_host(self.board_ip)
        self.eyes_panel.tkraise()
        self.eyes_panel.on_show()

    def show_server_page(self):
        self.eyes_panel.on_hide()
        self._save_settings()
        self.server_page.tkraise()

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
                    self.set_status("WiFi connected: %s   -   robot IP %s" % (self.cur_ssid or "?", self.board_ip or "?"), GREEN)
                    self.log("Board found at %s over WiFi (no USB needed)." % self.board_ip, "sys")
                elif kind == "probe_fail":
                    self.log("Board not reachable at %s — connect via USB or check the network." % payload, "sys")
        except queue.Empty:
            pass
        try:
            while True:
                kind, proc, text = self._srv_q.get_nowait()
                self._append(self.server_log, text, "sys" if kind == "end" else None)
                if kind == "end" and proc is self._proc:
                    self._server_ended()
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
    try:
        import pygame  # noqa: F401
    except ImportError:
        missing.append("pygame")
    if serial is None:
        missing.append("pyserial")
    if missing:
        root = tk.Tk()
        root.withdraw()
        messagebox.showerror("Missing libraries", "Please install:\n\n    pip install %s" % " ".join(missing))
        return
    ControlCenter().run()


if __name__ == "__main__":
    main()