# Mr. Pi - Offline AI Robot
<img src="roboeyes.gif" alt="OLED eyes animation" width="64"><img src="roboeyes.gif" alt="OLED eyes animation" width="64"><img src="roboeyes.gif" alt="OLED eyes animation" width="64">
Mr. Pi is a small desktop robot with an animated face. An **ESP32** drives a **0.96" OLED** (the eyes) and reads an **MPU-6050** motion sensor, while a **local AI model** running on your PC does the thinking. Chat with him, and his eyes react to his mood. Shake him and he gets dizzy.

Everything runs on your own network. After the one-time model download, no internet or cloud service is needed.

## How it works

```
 You  --->  Chat (browser or desktop app)
                |
                v
        chat_eyes_stream.py  (PC)
          - local LLM via Ollama (llama3.2:3b)
          - picks a mood for each reply, e.g. [smile]
          - roboeyes_emotions.py draws the eyes (128x64)
          - optional spoken replies (Piper TTS)
                |
                |  WiFi / UDP, 1024-byte frame, 20 fps (port 4210)
                v
        ESP32 + SSD1306 OLED   <--- "dumb display": it only shows what it receives
                |
        MPU-6050 sensor data --> UDP (port 4211) --> PC  (shake detection)
```
![Circuit](Presentation1.png)


The ESP32 does no drawing logic. The PC renders each frame and sends it over WiFi, so new emotions never require re-flashing the ESP32.

## Hardware

| Part | Notes |
|---|---|
| ESP32 dev board | Any common ESP32 board with a USB cable |
| 0.96" OLED, 128x64, SSD1306, I2C | Address `0x3C` |
| MPU-6050 (GY-521 breakout) | Address `0x68` (`0x69` if AD0 is tied HIGH) |
| Jumper wires | |

### Wiring

The OLED and MPU-6050 share the same I2C bus.

| OLED / MPU-6050 | ESP32 |
|---|---|
| VCC | 3V3 |
| GND | GND |
| SDA | GPIO 21 |
| SCL | GPIO 22 |

## Software requirements

- **PC:** Python 3.10 or newer (developed on 3.13)
- **[Ollama](https://ollama.com)** with the `llama3.2:3b` model
- **Arduino IDE** with ESP32 board support
- PC and ESP32 on the **same WiFi network** (or use AP Mode, see below)

## Project layout

| File | Purpose |
|---|---|
| `pi_eyes_stream/pi_eyes_stream.ino` | ESP32 firmware (display, WiFi setup, MPU-6050 reader) |
| `pi_eyes_stream/boot.h`, `boot_logo.h`, `icons.h` | Boot picture and status icons used by the firmware |
| `chat_eyes_stream.py` | Chat server: Ollama + eyes + voice, streams frames to the ESP32 |
| `roboeyes_emotions.py` | The eye animations (26+ emotions, drawn with pygame) |
| `pi_control_ctk2.py` | **Control Center app** (modern UI): setup, chat, test eyes, console |
| `eyes_panel_ctk.py` | "Test Eyes" page and shared theme for the Control Center |
| `pi_control.py`, `eyes_panel.py` | Older plain-Tkinter version of the Control Center |
| `utility/png_to_oled_h.py` | Converts a PNG into a 128x64 `.h` bitmap (for boot logos) |

## Installation

### 1. Get the code

```bash
git clone https://github.com/ritartha/offline_AI_robot.git
cd offline_AI_robot
```

### 2. Install Python packages

```bash
pip install customtkinter pyserial pygame numpy fastapi uvicorn ollama pydantic pillow
```

For spoken replies (optional):

```bash
pip install sounddevice piper-tts
```

`numpy` is optional but makes the eyes smoother.

### 3. Install the AI model

Install Ollama, then download the model once (this is the only step that needs internet):

```bash
ollama pull llama3.2:3b
```

To use a different model, change `LLM` near the top of `chat_eyes_stream.py`.

### 4. Flash the ESP32

1. Open **Arduino IDE** and install the **ESP32** board package (Boards Manager).
2. Install these libraries (Library Manager):
   - **Adafruit SSD1306**
   - **Adafruit GFX Library**
3. Open `pi_eyes_stream/pi_eyes_stream.ino`. Keep `boot.h`, `boot_logo.h` and `icons.h` in the same folder.
4. Select your ESP32 board and COM port, then **Upload**.

The MPU-6050 is read directly over I2C, so it needs no extra library.

### 5. (Optional) Add a voice for spoken replies

Voices are not included in the repository. Download a [Piper](https://github.com/rhasspy/piper) voice (an `.onnx` file plus its `.onnx.json` file) and put both in a `voices/` folder next to the scripts. The default is:

```
voices/en_US-kusal-medium.onnx
voices/en_US-kusal-medium.onnx.json
```

Change `PIPER_VOICE` in `chat_eyes_stream.py` to use another voice. To turn speech off, set `ENABLE_VOICE = False`.

## Instructions for use

### First start (connect Mr. Pi to WiFi)

The firmware has no WiFi name or password written in it. You enter them once and they are saved in the ESP32's flash.

**Easy way (Control Center app):**

1. Plug the ESP32 into your PC with USB.
2. Run the app:
   ```bash
   python pi_control_ctk2.py
   ```
3. On the **Setup** tab the ESP32 is detected automatically (or pick its COM port by hand).
4. Choose your WiFi network from the list, type the password and press **Connect WiFi**.
5. The OLED shows **Connected!** and an IP address. Mr. Pi will reconnect by himself from now on.

**Manual way (Arduino Serial Monitor):** open it at **115200 baud** with line ending **Newline**, and follow the prompts (pick the SSID, then enter the password).

### Start chatting

1. Make sure **Ollama is running**.
2. In the Control Center press **START SERVER** (or run `python chat_eyes_stream.py` yourself).
3. Chat in one of these ways:
   - The **Chat** tab inside the Control Center
   - A browser at `http://localhost:8000`
   - Another device on the same network at `http://<your-pc-ip>:8000`

Each reply starts with a mood chosen by the AI, and Mr. Pi's eyes change to match. While the model is thinking he shows the "thinking" face. The **reset** button in the chat starts a fresh conversation.

When the server runs on its own, a preview window shows the eyes. Press **ESC** or close it to quit.

### Test the eyes

Open the **Test Eyes** tab to try every emotion on the OLED, move the eyes with the look pad, change colours and run a demo. You can also run it alone:

```bash
python eyes_panel_ctk.py
```

Or type emotions in a terminal (`help`, `demo`, `random` and emotion names such as `smile`, `angry`, `love`, `dizzy`, `evil`):

```bash
python roboeyes_emotions.py
```

### Shake detection

The ESP32 sends MPU-6050 readings to the PC at 50 Hz. When the server detects a shake, Mr. Pi's eyes go **dizzy** for a few seconds. See the note under Known issues about the `mpu_receiver.py` file this needs.

### AP Mode (no router needed)

If you have no WiFi network available, Mr. Pi can create his own:

- Press **AP Mode** in the Control Center, or type `ap` in the Serial Monitor.
- The OLED shows the network name (`MrPi-XXXX`), the password and the IP `192.168.4.1`.
- Connect your PC to that network, then start the server.

The default AP password is `mrpi1234`. Change `AP_PASSWORD` in the `.ino` file if you want something private.

### Serial Monitor commands

| Command | What it does |
|---|---|
| `wifi` (or `setup`) | Scan networks and choose a different WiFi network |
| `ap` | Switch to Access Point mode |
| `r` (at the SSID prompt) | Scan again |

### What the OLED shows

1. Boot logo
2. Connecting to WiFi
3. Connected + IP address
4. Live eyes
5. Waiting for the server
6. Server not reachable
7. WiFi lost, reconnecting

## Configuration

Common settings, at the top of `chat_eyes_stream.py`:

| Setting | Default | Meaning |
|---|---|---|
| `LLM` | `llama3.2:3b` | Ollama model used for chat |
| `PORT` | `8000` | Web chat port |
| `SHOW_WINDOW` | `True` | Show the eye preview window on the PC |
| `FPS` | `20` | Frames per second sent to the OLED |
| `FLIP` | `False` | Rotate the picture 180 degrees |
| `THRESHOLD` | `60` | Brightness cut-off for lit pixels |
| `MAX_TOKENS` | `100` | Maximum reply length (shorter is faster) |
| `ENABLE_VOICE` | `True` | Speak replies aloud |
| `PIPER_VOICE` | `voices/en_US-kusal-medium.onnx` | Voice file |
| `ROBOT_VOICE` | `True` | Apply the robot sound effect to the voice |

Mr. Pi's personality is the `SYSTEM` prompt in the same file. Edit it to change how he talks.

Firmware settings (top of the `.ino`): `HOSTNAME` (default `pi-eyes`, reachable as `pi-eyes.local`), `BOOT_LOGO_MS`, `FRAME_TIMEOUT_MS`, `AP_PASSWORD`, `AP_CHANNEL`.

### Custom boot logo

Use the converter to turn any picture into a header for the OLED:

```bash
python utility/png_to_oled_h.py
```

Save the result as `boot.h` (or `boot_logo.h`) in `pi_eyes_stream/` and re-flash.

## Network ports

| Port | Protocol | Direction | Use |
|---|---|---|---|
| 8000 | TCP | Browser to PC | Web chat |
| 4210 | UDP | PC to ESP32 | Eye frames (1024 bytes each) |
| 4211 | UDP | ESP32 to PC | MPU-6050 sensor data |

If the OLED stays on "Waiting for the server" or sensor data never arrives, allow Python through your PC's firewall for these ports.

## Troubleshooting

| Problem | Try this |
|---|---|
| "OLED not found" in the serial log | Check SDA/SCL wiring (21 and 22) and that the OLED address is `0x3C` |
| "MPU-6050 not found" | Check wiring and power. Try address `0x69` if AD0 is HIGH |
| ESP32 not detected in the app | Install the USB driver for your board (CP210x or CH340) and try another cable |
| "Cannot find pi-eyes.local" | `.local` names do not work on every network. Set `PI_EYES_HOST` or `ESP_HOST` to the IP shown on the OLED |
| Chat shows "Error talking to the model" | Make sure Ollama is running and `ollama pull llama3.2:3b` finished |
| No spoken replies | Install `sounddevice` and `piper-tts`, and check the voice file path |
| Replies are slow | Use a smaller model, or lower `MAX_TOKENS` / `NUM_CTX` |
| Eyes are upside down | Set `FLIP = True` |

## Known issues

- `mpu_receiver.py` (the shake-detection helper) is listed in `.gitignore` and is **not in this repository**. The server runs without it, but shake-to-dizzy will not work until the file is added.
- The header of `pi_control_ctk2.py` still refers to the file as `pi_control_ctk.py`. Run `pi_control_ctk2.py`.

## Credits

Made by Ritartha.
