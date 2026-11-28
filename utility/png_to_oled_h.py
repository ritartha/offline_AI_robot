"""
PNG -> 128x64 monochrome C header (.h) converter for SSD1306 / SH1106 OLEDs (ESP32, Arduino).

Requires:  pip install pillow
Run:       python png_to_oled_h.py
"""
import os
import re
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

from PIL import Image, ImageOps, ImageTk

W, H = 128, 64
SCALE = 4  # preview zoom


class App(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title("PNG to OLED .h (128x64)")
        self.resizable(False, False)
        self.src = None        # original PIL image
        self.mono = None       # processed 128x64 mode "1" image
        self.path = ""

        # ---- variables
        self.fit_mode = tk.StringVar(value="Fit (keep ratio)")
        self.threshold = tk.IntVar(value=128)
        self.invert = tk.BooleanVar(value=False)
        self.dither = tk.BooleanVar(value=False)
        self.bit_order = tk.StringVar(value="Adafruit GFX (MSB first)")
        self.var_name = tk.StringVar(value="myBitmap")

        # ---- layout
        top = ttk.Frame(self, padding=8)
        top.pack(fill="x")
        ttk.Button(top, text="Open PNG...", command=self.open_image).pack(side="left")
        self.lbl_file = ttk.Label(top, text="No file selected")
        self.lbl_file.pack(side="left", padx=8)

        opts = ttk.LabelFrame(self, text="Options", padding=8)
        opts.pack(fill="x", padx=8)

        ttk.Label(opts, text="Resize:").grid(row=0, column=0, sticky="w")
        cb = ttk.Combobox(opts, textvariable=self.fit_mode, state="readonly", width=18,
                          values=["Fit (keep ratio)", "Fill (crop)", "Stretch"])
        cb.grid(row=0, column=1, sticky="w", padx=4)
        cb.bind("<<ComboboxSelected>>", lambda e: self.update_preview())

        ttk.Label(opts, text="Threshold:").grid(row=1, column=0, sticky="w")
        sc = ttk.Scale(opts, from_=0, to=255, variable=self.threshold, orient="horizontal",
                       length=200, command=lambda v: self.update_preview())
        sc.grid(row=1, column=1, sticky="w", padx=4)

        ttk.Checkbutton(opts, text="Invert", variable=self.invert,
                        command=self.update_preview).grid(row=0, column=2, padx=10)
        ttk.Checkbutton(opts, text="Dither", variable=self.dither,
                        command=self.update_preview).grid(row=1, column=2, padx=10)

        ttk.Label(opts, text="Bit order:").grid(row=2, column=0, sticky="w")
        ttk.Combobox(opts, textvariable=self.bit_order, state="readonly", width=24,
                     values=["Adafruit GFX (MSB first)", "U8g2 XBM (LSB first)"]
                     ).grid(row=2, column=1, columnspan=2, sticky="w", padx=4)

        ttk.Label(opts, text="Array name:").grid(row=3, column=0, sticky="w")
        ttk.Entry(opts, textvariable=self.var_name, width=26).grid(
            row=3, column=1, columnspan=2, sticky="w", padx=4)

        self.canvas = tk.Canvas(self, width=W * SCALE, height=H * SCALE,
                                bg="#202020", highlightthickness=1)
        self.canvas.pack(padx=8, pady=8)

        bottom = ttk.Frame(self, padding=(8, 0, 8, 8))
        bottom.pack(fill="x")
        ttk.Button(bottom, text="Save .h file", command=self.save_header).pack(side="left")
        ttk.Button(bottom, text="Save preview PNG", command=self.save_png).pack(side="left", padx=6)
        ttk.Label(bottom, text="White = pixel ON").pack(side="right")

    # ------------------------------------------------------------ image handling
    def open_image(self):
        path = filedialog.askopenfilename(
            title="Select image",
            filetypes=[("Images", "*.png *.jpg *.jpeg *.bmp *.gif"), ("All files", "*.*")])
        if not path:
            return
        try:
            img = Image.open(path)
            img.load()
        except Exception as e:
            messagebox.showerror("Error", f"Cannot open image:\n{e}")
            return
        self.src = img
        self.path = path
        self.lbl_file.config(text=os.path.basename(path))
        name = re.sub(r"\W", "_", os.path.splitext(os.path.basename(path))[0])
        if name and name[0].isdigit():
            name = "_" + name
        self.var_name.set(name or "myBitmap")
        self.update_preview()

    def process(self):
        img = self.src.convert("RGBA")
        # transparent areas -> white background (so they count as "off" after normal threshold
        # for dark-on-light images; use Invert for light-on-dark logos)
        bg = Image.new("RGBA", img.size, (255, 255, 255, 255))
        img = Image.alpha_composite(bg, img).convert("L")

        mode = self.fit_mode.get()
        if mode.startswith("Fit"):
            img = ImageOps.contain(img, (W, H), Image.LANCZOS)
            canvas = Image.new("L", (W, H), 255)
            canvas.paste(img, ((W - img.width) // 2, (H - img.height) // 2))
            img = canvas
        elif mode.startswith("Fill"):
            img = ImageOps.fit(img, (W, H), Image.LANCZOS)
        else:
            img = img.resize((W, H), Image.LANCZOS)

        if self.invert.get():
            img = ImageOps.invert(img)

        if self.dither.get():
            return img.convert("1")  # Floyd-Steinberg
        t = int(self.threshold.get())
        return img.point(lambda p: 255 if p >= t else 0).convert("1")

    def update_preview(self):
        if self.src is None:
            return
        self.mono = self.process()
        big = self.mono.convert("L").resize((W * SCALE, H * SCALE), Image.NEAREST)
        self.tk_img = ImageTk.PhotoImage(big)
        self.canvas.delete("all")
        self.canvas.create_image(0, 0, anchor="nw", image=self.tk_img)

    # ------------------------------------------------------------ export
    def to_bytes(self):
        px = self.mono.load()
        msb = self.bit_order.get().startswith("Adafruit")
        data = []
        for y in range(H):
            for xb in range(W // 8):
                b = 0
                for bit in range(8):
                    if px[xb * 8 + bit, y]:  # white = ON
                        b |= (0x80 >> bit) if msb else (1 << bit)
                data.append(b)
        return data

    def save_header(self):
        if self.mono is None:
            messagebox.showinfo("No image", "Open an image first.")
            return
        name = re.sub(r"\W", "_", self.var_name.get().strip()) or "myBitmap"
        path = filedialog.asksaveasfilename(
            defaultextension=".h", initialfile=name + ".h",
            filetypes=[("C header", "*.h")])
        if not path:
            return
        data = self.to_bytes()
        msb = self.bit_order.get().startswith("Adafruit")

        lines = []
        for i in range(0, len(data), 16):  # 16 bytes = one image row
            lines.append("  " + ", ".join(f"0x{b:02X}" for b in data[i:i + 16]))
        body = ",\n".join(lines) + ","  # trailing comma, same as boot_logo.h

        if msb:
            usage = (f"// Usage (Adafruit_SSD1306):\n"
                     f"//   display.clearDisplay();\n"
                     f"//   display.drawBitmap(0, 0, {name}, {W}, {H}, WHITE);\n"
                     f"//   display.display();\n")
            decl = f"const unsigned char {name}[] PROGMEM = {{\n{body}\n}};\n"
        else:
            usage = (f"// Usage (U8g2):\n"
                     f"//   u8g2.clearBuffer();\n"
                     f"//   u8g2.drawXBM(0, 0, {name.upper()}_WIDTH, {name.upper()}_HEIGHT, {name});\n"
                     f"//   u8g2.sendBuffer();\n")
            decl = (f"#define {name.upper()}_WIDTH {W}\n"
                    f"#define {name.upper()}_HEIGHT {H}\n"
                    f"static const unsigned char {name}[] U8X8_PROGMEM = {{\n{body}\n}};\n")

        fname = os.path.basename(path)
        text = (f"// {fname} - {W}x{H} bitmap ({len(data)} bytes).\n"
                f"//\n{usage}"
                f"#pragma once\n"
                f"#include <Arduino.h>\n\n"
                f"// {name} ({W}x{H})\n"
                f"{decl}")
        try:
            with open(path, "w") as f:
                f.write(text)
        except Exception as e:
            messagebox.showerror("Error", str(e))
            return
        messagebox.showinfo("Saved", f"Saved {len(data)} bytes to:\n{path}")

    def save_png(self):
        if self.mono is None:
            return
        path = filedialog.asksaveasfilename(defaultextension=".png",
                                            filetypes=[("PNG", "*.png")])
        if path:
            self.mono.convert("L").save(path)


if __name__ == "__main__":
    App().mainloop()
