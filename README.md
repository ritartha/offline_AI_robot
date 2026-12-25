<p align="center"><img src="RoboDP.png" alt="Mr. Pi" width="140"></p>
<h1 align="center">Mr. Pi - Offline AI Robot</h1>
<p align="center">A desktop robot with an animated OLED face, a local AI brain and a motion sensor.<br>No cloud, no subscription: after the one-time model download everything runs on your own network.</p>

Mr. Pi is a small desktop robot. An **ESP32** drives a **0.96" OLED** (the eyes) and reads an **MPU-6050** motion sensor, while a **local AI model** running on your PC does the thinking. Chat with him and his eyes react to his mood. Shake him and he gets dizzy. Ask him what his sensor feels and he tells you the real numbers.
<p align="center"><b>➡️SKILLS USED⬅️</b></p>
<p align="center">
  <img src="https://img.shields.io/badge/PYTHON-3776AB?style=flat&logo=python&logoColor=white" alt="PYTHON">
  <img src="https://img.shields.io/badge/ESP32-E7352C?style=flat&logo=espressif&logoColor=white" alt="ESP32">
  <img src="https://img.shields.io/badge/OLLAMA%20AGENT-000000?style=flat&logo=ollama&logoColor=white" alt="OLLAMA AGENT">
  <img src="https://img.shields.io/badge/DISCORD-5865F2?style=flat&logo=discord&logoColor=white" alt="DISCORD webhooks">
  <img border-radius: 2px; src="roboeyes.gif" alt="OLED eyes animation" width="36">
  <img src="https://img.shields.io/badge/PCB%20DESIGN-2E7D32?style=flat" alt="PCB DESIGN">
  <img src="https://img.shields.io/badge/KICAD-314CB0?style=flat&logo=kicad&logoColor=white" alt="KICAD">
  <img src="https://img.shields.io/badge/3D%20BLENDER-E87D0D?style=flat&logo=blender&logoColor=white" alt="3D BLENDER">
  <img src="https://img.shields.io/badge/THREE.JS-000000?style=flat&logo=threedotjs&logoColor=white" alt="THREE.JS">
</p>


## Contents

- [What Mr. Pi can do](#what-mr-pi-can-do)
- [How it works](#how-it-works)
- [Hardware](#hardware)
- [PCB design](#pcb-design)
- [Software requirements](#software-requirements)
- [Project layout](#project-layout)
- [Installation](#installation)
- [Instructions for use](#instructions-for-use)
- [The Control Center app](#the-control-center-app)
- [Ask Mr. Pi about his sensor](#ask-mr-pi-about-his-sensor)
- [Send a sensor report to Discord](#send-a-sensor-report-to-discord)
- [Live sensor viewer](#live-sensor-viewer)
- [ESP32 reference](#esp32-reference)
- [Configuration](#configuration)
- [Network ports and files](#network-ports-and-files)
- [Troubleshooting](#troubleshooting)
- [Good to know](#good-to-know)

## What Mr. Pi can do

- **Chat.** Talk to him in the Control Center, in a browser, or from another device on your network. Replies come from a local model through [Ollama](https://ollama.com).
- **Show moods.** Every reply starts with a mood chosen by the AI (26 of them, such as smile, laugh, angry, love, dizzy) and the eyes change to match.
- **Speak.** Optional spoken replies with a Piper voice and an adjustable "small robot" sound.
- **Feel motion.** Shake him and the eyes wobble angrily, then go dizzy.
- **Tell you what he feels.** Ask for the MPU values and he quotes the live numbers. The OLED also switches to a values page for a few seconds.
- **Report to Discord.** Ask him to send the sensor data to Discord and he posts a formatted report to your channel. The OLED plays a "SENT" animation.
- **Show his orientation in 3D.** Load a 3D model and watch it follow the sensor in real time.
- **Set up without a serial terminal.** The Control Center finds the ESP32, connects it to your WiFi and starts the server. A built-in access-point mode works without a router.

## How it works

```
 You  --->  Chat (Control Center, browser, or another device)
                |
                v
        chat_eyes_stream.py  (PC)
          - local LLM via Ollama (llama3.2:3b)
          - picks a mood for each reply, e.g. [smile]
          - roboeyes_emotions.py draws the eyes (128x64)
          - optional spoken replies (Piper TTS)
          - adds the live sensor values to the prompt when you ask about them
          - posts a sensor report to Discord when you ask
                |
                |  WiFi / UDP, 1024-byte frame, 20 fps (port 4210)
                v
        ESP32 + SSD1306 OLED   <--- "dumb display": it only shows what it receives
                |
        MPU-6050 --> UDP packets, 50 per second (port 4211) --> PC
                                                                 |
                              mpu_receiver.py: shake detection + Data/mpu_latest.json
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

The OLED and the MPU-6050 share the same I2C bus.

| OLED / MPU-6050 | ESP32 |
|---|---|
| VCC | 3V3 |
| GND | GND |
| SDA | GPIO 21 |
| SCL | GPIO 22 |

## PCB design 


<!-- Put the images below into docs/pcb/ using these exact file names (or edit the paths in this section):
     schematic.png, layer-top-copper.png, layer-bottom-copper.png, layer-silkscreen.png, 3d-top.png, 3d-bottom.png -->

A custom PCB brings the ESP32, the OLED and the MPU-6050 together on one board, so the jumper wires are no longer needed. The connections are the same as in [Wiring](#wiring).

### Connections the board must provide

| Signal | ESP32 | OLED (SSD1306) | MPU-6050 (GY-521) |
|---|---|---|---|
| 3.3 V power | 3V3 | VCC | VCC |
| Ground | GND | GND | GND |
| I2C data | GPIO 21 | SDA | SDA |
| I2C clock | GPIO 22 | SCL | SCL |

The firmware uses only these four connections. The MPU-6050's `INT` pin is not used. The OLED is at I2C address `0x3C` and the MPU-6050 at `0x68`, so both share the bus without a conflict.

### Design notes

- **MPU-6050 address:** keep the `AD0` pin low (GND) for `0x68`. If you tie it high the address becomes `0x69`, and `MPU_ADDR` in the firmware must be changed to match.
- **Pull-up resistors:** I2C needs pull-ups on SDA and SCL. Most OLED and GY-521 breakout modules already have them. If the PCB uses the bare chips instead, add them (4.7 kOhm is a common value).
- **Short I2C traces:** the firmware runs the bus at 400 kHz, so keep SDA and SCL short and away from noisy lines.
- **Sensor orientation:** the direction the MPU-6050 is mounted decides how its X, Y and Z axes point, and so how the 3D model moves. If it ends up rotated, the **Fix X / Y / Z** and invert options of the [3D Model tab](#3d-model-tab) can correct it in software.

### Schematic

![Schematic](hardware/schematic.png)

### Perfboard Design and PCB layers:
**Perfboard Designs**
| Front Side | Backside | Connections |
|---|---|---|
| ![Frontside](hardware/frontside.png) | ![Backside](hardware/backside_soldered.png) | ![Connections](hardware/connections.png) |

**Protype using Perfboard**
![Perfboard Prototype](hardware/_DSC4803.jpg)
#### PCB Design(*still under development*):
The final PCB design will have more features. MAX98357 module along for Speaker along with a mic will be integrated. The following PCB layout is the current status, it will be updated soon. 
| Top copper |
|---|
| ![Top copper layer](hardware/FC.jpg) |

| Silkscreen |
|---|
| ![Silkscreen layer](hardware/silk.jpg) |

### 3D model

| View 1 | View 2 |
|---|---|
| ![3D model, top side](hardware/ESP32f.png) | ![3D model, bottom side](hardware/ESP32b.png) |

## Software requirements 

- **PC:** Python 3.10 or newer (developed on 3.13). Only the embedded 3D view needs Windows (Edge WebView2); everything else is plain Python.
- **[Ollama](https://ollama.com)** with the `llama3.2:3b` model
- **Arduino IDE** with ESP32 board support
- PC and ESP32 on the **same WiFi network** (or use [AP mode](#ap-mode-no-router-needed))

## Project layout

**ESP32 firmware** (`pi_eyes_stream/`)

| File | Purpose |
|---|---|
| `pi_eyes_stream.ino` | Firmware: display, WiFi setup, MPU-6050 reader |
| `boot_logo.h` | The boot picture that is shown at start-up (array `bootLogo`) |
| `icons.h` | Status icons (Python, server, broken link) |
| `boot.h` | A second picture. It is included by the sketch but not shown by default |
| `boot_logo_old.h` | Older copy of the logo, not used |

**Chat server and eyes**

| File | Purpose |
|---|---|
| `chat_eyes_stream.py` | Chat server: Ollama, eyes, voice, sensor questions, Discord. Streams frames to the ESP32 |
| `roboeyes_emotions.py` | The eye animations (26+ emotions, drawn with pygame) |
| `roboeyes_gui.py` | Small stand-alone panel with a button for every emotion |

**Sensor**

| File | Purpose |
|---|---|
| `mpu_receiver.py` | Receives the sensor packets, detects shakes, writes `Data/mpu_latest.json` |
| `mpu_oled.py` | The "MPU values" page shown on the OLED when you ask about the sensor |
| `mpu_live_viewer.py` | Live window with the values and two scrolling graphs |

**Discord**

| File | Purpose |
|---|---|
| `discord_notify.py` | Builds and sends the sensor report to a Discord webhook |
| `discord_oled.py` | The "SENT" animation shown on the OLED after a successful send |

**Control apps**

| File | Purpose |
|---|---|
| `pi_control3D.py` | **Control Center (latest):** setup, chat, test eyes, 3D model, console |
| `eyes_panel_ctk.py` | "Test Eyes" page and the shared theme of the Control Center |
| `pi_control_ctk2.py` | Earlier Control Center without the 3D tab |
| `pi_control.py`, `eyes_panel.py` | First, plain-Tkinter version of the Control Center |

**Utilities and data**

| File / folder | Purpose |
|---|---|
| `utility/png_to_oled_h.py` | Converts a PNG into a 128x64 `.h` bitmap (for boot logos) |
| `web_cache/` | three.js files for the 3D tab, so it works offline |
| `Data/` | Files the programs write while running (for example `mpu_latest.json`) |
| `docs/` | Screenshots and the PCB images (`docs/pcb/`) |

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

Optional extras:

| Feature | Command |
|---|---|
| Spoken replies | `pip install sounddevice piper-tts` |
| Sensor graph in the Test Eyes tab | `pip install matplotlib` |
| 3D view inside the Control Center window (Windows, needs Edge WebView2) | `pip install tkwebview2` |

Without `tkwebview2` the 3D tab still works: it offers a button that opens the 3D view in your normal browser. `numpy` makes the eyes smoother.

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
3. Open `pi_eyes_stream/pi_eyes_stream.ino`. Keep `boot_logo.h`, `boot.h` and `icons.h` in the same folder (the sketch will not compile without them).
4. Select your ESP32 board and COM port, then **Upload**.

The MPU-6050 is read directly over I2C, so it needs no extra library.

### 5. (Optional) Add a voice for spoken replies

Voices are not included in the repository. Download a [Piper](https://github.com/rhasspy/piper) voice (an `.onnx` file plus its `.onnx.json` file) and put both in a `voices/` folder next to the scripts. The default is:

```
voices/en_US-kusal-medium.onnx
voices/en_US-kusal-medium.onnx.json
```

Change `PIPER_VOICE` in `chat_eyes_stream.py` to use another voice. To turn speech off, set `ENABLE_VOICE = False`.

### 6. (Optional) Set up Discord reports

See [Send a sensor report to Discord](#send-a-sensor-report-to-discord).

## Instructions for use

### First start (connect Mr. Pi to WiFi)

The firmware has no WiFi name or password written in it. You enter them once and they are saved in the ESP32's flash.

**Easy way (Control Center app):**

1. Plug the ESP32 into your PC with USB.
2. Run the app:
   ```bash
   python pi_control3D.py
   ```
3. On the **Setup** tab the ESP32 is detected automatically (or pick its COM port by hand).
4. Choose your WiFi network from the list, type the password and press **Connect WiFi**.
5. The OLED shows **Connected!** and an IP address. Mr. Pi reconnects by himself from now on, and the app remembers his IP so it can find him over WiFi next time.

**Manual way (Arduino Serial Monitor):** open it at **115200 baud** with line ending **Newline**, and follow the prompts (pick the SSID, then enter the password).

### Start chatting

1. Make sure **Ollama is running**.
2. In the Control Center press **Start server** (or run `python chat_eyes_stream.py` yourself).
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

The ESP32 sends MPU-6050 readings to the PC at 50 Hz. A jolt above 2.2 g counts as a shake. While you keep shaking, Mr. Pi's eyes wobble angrily. A moment after you stop they go **dizzy** (1.5 seconds by default). The timing is set at the top of `mpu_receiver.py`.

### AP mode (no router needed)

If you have no WiFi network available, Mr. Pi can create his own:

- Press **AP Mode** in the Control Center (the ESP32 must be connected by USB), or type `ap` in the Serial Monitor.
- The OLED shows the network name (`MrPi-XXXX`), the password and the IP `192.168.4.1`.
- Connect your PC to that network, then start the server.

The default AP password is `mrpi1234`. Change `AP_PASSWORD` in the `.ino` file if you want something private.

## The Control Center app

`python pi_control3D.py` opens the main app. The bar at the bottom shows the WiFi status and the robot's IP, and holds the **Start server / Stop server** button.

| Tab | What it does |
|---|---|
| **Setup** | Detects the ESP32, lists WiFi networks and connects the robot. Switches AP mode on |
| **Chat** | Talk to Mr. Pi without a browser (the server must be running) |
| **Test Eyes** | Every emotion, look pad, colours, demo. Also shows a live sensor graph if `matplotlib` is installed |
| **3D Model** | Loads a 3D model and rotates it live with the MPU-6050 |
| **Console** | The ESP32's messages and the server log side by side |

### 3D Model tab

![3D Model tab](Gif%20and%20images/Recording%202026-12-20%20164759.png)

- **Load 3D model** accepts `.fbx`, `.dae` and `.obj` files. Textures and `.mtl` files next to the model are picked up automatically.
- The panel shows the live update rate and **Roll / Pitch / Yaw**.
- **Zero yaw** makes the current heading the new "forward". **Tare** makes the current pose the model's rest pose.
- **Calibrate gyro** measures the gyro offset: keep the robot still while it runs.
- **Fix X / Y / Z** turns a model that lies on its side, **Reset fix** undoes it. Mouse: drag to orbit, wheel to zoom, right-drag to pan.
- The options let you pick the gyro units, turn yaw on or off (yaw drifts because there is no compass), invert roll, pitch or yaw, and run **Demo motion** without hardware.
- The first three.js files are in `web_cache/`. The `.obj` and `.dae` loaders are downloaded once on first use, so that needs internet one time.

## Ask Mr. Pi about his sensor

Ask in the chat, for example:

- "What are the MPU values?"
- "How much are you tilted?"
- "Are you being shaken right now?"

What happens:

1. The server reads the latest sensor snapshot and gives it to the model for that one message, so Mr. Pi can quote the real numbers in his own words.
2. The OLED switches to a values page for 8 seconds (the numbers keep updating), then the eyes come back.

![MPU page on the OLED](mpu_oled_preview.png)

The page shows acceleration in g, rotation speed in degrees per second, roll and pitch, the number of shakes detected so far, and a status: `still`, `moving`, `being shaken` or `no data`. Data older than 2 seconds counts as `no data`.

Roll and pitch here are calculated from gravity (accelerometer only), so there is no yaw. They are most reliable while the robot is not being accelerated. The 3D tab uses a filter that also uses the gyro, so its angles can differ slightly.

You can change which words trigger this: `SENSOR_WORDS` in `chat_eyes_stream.py` (the model gets the numbers) and `OLED_WORDS` in `mpu_oled.py` (the OLED page pops up).

Preview the OLED page without the robot: `python mpu_oled.py` (writes `mpu_oled_preview.png`).

## Send a sensor report to Discord

Mr. Pi can post his sensor values to a Discord channel when you ask. Nothing is ever sent unless you ask for it.

**Setup (once):**

1. In Discord open **Channel settings > Integrations > Webhooks > New Webhook** and copy the **Webhook URL**.
2. Create a text file called `discord.txt` in the same folder as `discord_notify.py` and paste the URL into it (just the URL, one line).
3. Start the server. The console should print `[discord] ready - webhook loaded ...`.

The webhook URL is a secret: anyone who has it can post to your channel. `discord.txt` is listed in `.gitignore`, so it is not uploaded to GitHub. Only the Python standard library is used, so there is nothing extra to install.

**Use it:** say something like "send the sensor data to Discord" in the chat. The message needs the word *discord* (or *webhook*) plus a send word such as send, post, share, push, upload, forward or report, and must not contain "don't", "never" or "stop". A 5-second cooldown prevents spamming.

**What you get:** one embedded message with the status, the number of shakes, the data age, acceleration, gyroscope, tilt and the raw sensor values. The colour shows the state: green for still, orange for moving, red for being shaken, grey if the sensor was not live (then the last known values are sent). Mr. Pi confirms in his own words, and the OLED plays a "SENT" animation. If sending fails, he tells you why and the OLED shows nothing.
<p align="center">
<img src="https://raw.githubusercontent.com/ritartha/offline_AI_robot/refs/heads/main/Gif%20and%20images/eyes_sky_blue.gif" width="256"></img>
<p>
* Screenshot of Discord message from Mr. Pi:
<a href="https://gyazo.com/f989d9b03e43606c3948c096165b6b25"><img src="https://i.gyazo.com/f989d9b03e43606c3948c096165b6b25.png" alt="Image from Gyazo" width="432.8"/></a>
Test without the chat: `python discord_notify.py` sends whatever is in `Data/mpu_latest.json`. Preview the animation: `python discord_oled.py`.

## Live sensor viewer

```bash
python mpu_live_viewer.py
```

Shows the live values and two scrolling graphs (30 seconds), so you can compare them with what Mr. Pi says. It reads `Data/mpu_latest.json`, which is written while the Control Center or the chat server is running. It uses only Python's built-in tkinter.

| Key | Action |
|---|---|
| `Space` | Capture a timestamped snapshot (compare it with Pi's answer). **Save CSV...** exports the captures |
| `P` | Pause / resume the display |

Use `--file <path>` to read a different JSON file.

## ESP32 reference

### Serial Monitor commands

115200 baud, line ending Newline.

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

When you ask about the sensor or send a Discord report, the PC temporarily replaces the eyes with the values page or the "SENT" animation.

### Custom boot logo

Turn any picture into a header for the OLED:

```bash
python utility/png_to_oled_h.py
```

In the converter set **Array name** to `bootLogo`, save the result as `boot_logo.h` in `pi_eyes_stream/` and re-flash.

## Configuration

**Chat server** (top of `chat_eyes_stream.py`)

| Setting | Default | Meaning |
|---|---|---|
| `LLM` | `llama3.2:3b` | Ollama model used for chat |
| `PORT` | `8000` | Web chat port |
| `SHOW_WINDOW` | `True` | Show the eye preview window on the PC |
| `SCALE` | `4` | Size of the preview window (128 x 64 times this) |
| `ESP_HOST` | `pi-eyes.local` | Where to send the frames. The `PI_EYES_HOST` environment variable overrides it (the Control Center sets it to the robot's IP) |
| `FPS` | `20` | Frames per second sent to the OLED |
| `FLIP` | `False` | Rotate the picture 180 degrees |
| `THRESHOLD` | `60` | Brightness cut-off for lit pixels |
| `MAX_TOKENS` | `100` | Maximum reply length (shorter is faster) |
| `NUM_CTX` | `1024` | Model context size (smaller is faster) |

Mr. Pi's personality is the `SYSTEM` prompt in the same file. Edit it to change how he talks.

**Voice** (same file)

| Setting | Default | Meaning |
|---|---|---|
| `ENABLE_VOICE` | `True` | Speak replies aloud |
| `PIPER_VOICE` | `voices/en_US-kusal-medium.onnx` | Voice file |
| `SPEAKER_DEVICE` | `None` | Default speaker, or an index from `python -m sounddevice` |
| `SPEECH_LENGTH_SCALE` | `1.0` | Speaking speed: 0.9 faster, 1.2 slower |
| `ROBOT_VOICE` | `True` | Apply the robot sound effect |
| `ROBOT_PITCH` | `1.35` | Above 1 = smaller, higher robot; below 1 = big and deep |
| `ROBOT_RING_HZ`, `ROBOT_RING_MIX` | `140`, `0` | Metallic ring-modulator pitch and strength (0 = off) |
| `ROBOT_CRUSH_BITS` | `16` | Bit crusher: 16 = off, 8 = retro, 5-6 = very crunchy |
| `ROBOT_DOWNSAMPLE` | `1` | 1 = off, 2-3 = lo-fi "old computer" sound |
| `ROBOT_COMB_MS`, `ROBOT_COMB_GAIN` | `6.0`, `0.45` | Short delay that adds a metallic "tube" ring (gain 0 = off) |

**Sensor and Discord**

| File | Setting | Default | Meaning |
|---|---|---|---|
| `mpu_receiver.py` | `SHAKE_THRESHOLD` | `2.2` | Acceleration in g that counts as a shake |
| `mpu_receiver.py` | `ANGRY_MIN`, `SHAKE_GAP`, `DIZZY_TIME` | `3.5`, `0.8`, `1.5` | Minimum seconds of angry wobble, quiet seconds before a shake counts as over, and seconds of dizzy eyes |
| `mpu_receiver.py` | `STALE_AFTER` | `2.0` | Seconds without a packet before the sensor counts as not live |
| `mpu_oled.py` | `SHOW_S` | `8.0` | How long the values page stays on the OLED |
| `discord_notify.py` | `COOLDOWN_S` | `5.0` | Minimum seconds between two Discord sends |
| `discord_notify.py` | `BOT_NAME` | `Mr. Pi` | Name shown on the Discord message |

**Firmware** (top of the `.ino`)

| Setting | Default | Meaning |
|---|---|---|
| `HOSTNAME` | `pi-eyes` | Network name, reachable as `pi-eyes.local` |
| `BOOT_LOGO_MS` | `2500` | How long the boot picture stays (0 = skip it) |
| `CONNECT_TEXT`, `CONNECTED_TITLE` | `Connecting`, `Connected!` | Texts on the WiFi screens |
| `WIFI_TIMEOUT_MS`, `WIFI_RETRY_MS` | `20000`, `10000` | First connection attempt and retry interval |
| `FRAME_TIMEOUT_MS` | `4000` | No frame for this long shows "Server not reachable" |
| `AP_PASSWORD`, `AP_CHANNEL` | `mrpi1234`, `6` | Access point settings |
| `MPU_ADDR`, `OLED_ADDR` | `0x68`, `0x3C` | I2C addresses |
| `SENSOR_INTERVAL_MS` | `20` | Sensor rate (50 Hz) |
| `SDA_PIN`, `SCL_PIN` | `21`, `22` | I2C pins |

## Network ports and files

| Port | Protocol | Direction | Use |
|---|---|---|---|
| 8000 | TCP | Browser to PC | Web chat |
| 4210 | UDP | PC to ESP32 | Eye frames (1024 bytes each). Also answers a 4-byte `DISC` message, which the Control Center uses to find the robot |
| 4211 | UDP | ESP32 to PC | MPU-6050 sensor data |
| 8765 | TCP | This PC only | Local page server for the 3D tab (a free port is used if it is busy) |

If the OLED stays on "Waiting for the server" or sensor data never arrives, allow Python through your PC's firewall for these ports.

| File | Written by | Notes |
|---|---|---|
| `Data/mpu_latest.json` | The program that receives the sensor packets | Latest sensor snapshot, rewritten 5 times per second |
| `discord.txt` | You | Discord webhook URL. Secret, not uploaded to GitHub |
| `pi_control_settings.json` | Control Center | Your saved settings |
| `voices/` | You | Piper voice files |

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
| OLED page says "NO LIVE SENSOR DATA" / Pi says he cannot feel anything | Check the ESP32 is powered, on WiFi and found the MPU-6050 (serial log), and that UDP 4211 is allowed through the firewall. The Control Center or the chat server must be running to receive the data |
| Console says `[discord] NOT READY` | `discord.txt` is missing, empty, or does not start with a Discord webhook URL |
| `[discord] FAILED` or `SKIPPED` | Check the webhook URL and your internet connection. `SKIPPED` means the 5-second cooldown was active |
| 3D tab shows only a button | The embedded view needs `tkwebview2` and Edge WebView2 (Windows). Use **Open the 3D view in my browser** instead |
| 3D model lies on its side | Use **Fix X / Y / Z** in the viewer |
| 3D model does not move | Check that the live rate is above 0 Hz. Try the **Demo motion** switch to test the viewer itself |
| Chat and 3D tab show different angles | Expected: see [Good to know](#good-to-know) |

## Good to know

- **One program receives each sensor packet.** If the Control Center and the chat server run at the same time, both open UDP port 4211, and the operating system delivers each packet to only one of them. Either one keeps `Data/mpu_latest.json` up to date, so questions about the sensor, the OLED page and Discord reports work either way. The shake reaction is triggered inside the chat server, so it only happens while the server is the one receiving.
- **Angles differ between the chat and the 3D tab.** The chat, the OLED page and Discord use roll and pitch from the accelerometer alone. The 3D tab fuses accelerometer and gyro, and also shows yaw, which slowly drifts because the MPU-6050 has no compass.
- **Everything stays on your network.** The only internet use is the one-time model download, the first load of the `.obj` / `.dae` 3D loaders, and Discord reports if you enable them.

## Credits

![Name](https://img.shields.io/badge/Name-Ritartha_Chaki-blue?style=for-the-badge)
[![GitHub](https://img.shields.io/badge/GitHub-ritartha-181717?style=for-the-badge&logo=github&logoColor=white)](https://github.com/ritartha)
[![Email](https://img.shields.io/badge/Email-ritartha@gmail.com-D14836?style=for-the-badge&logo=gmail&logoColor=white)](mailto:ritartha@gmail.com)
---
![Stars](https://img.shields.io/github/stars/ritartha/offline_AI_robot?style=flat)
![Forks](https://img.shields.io/github/forks/ritartha/offline_AI_robot?style=flat)
![Watchers](https://img.shields.io/github/watchers/ritartha/offline_AI_robot?style=flat)
![Issues](https://img.shields.io/github/issues/ritartha/offline_AI_robot?style=flat)
![Last Commit](https://img.shields.io/github/last-commit/ritartha/offline_AI_robot?style=flat)
![Repo Size](https://img.shields.io/github/repo-size/ritartha/offline_AI_robot?style=flat)
![Top Language](https://img.shields.io/github/languages/top/ritartha/offline_AI_robot?style=flat)
![License](https://img.shields.io/github/license/ritartha/offline_AI_robot?style=flat)
![Commit Activity](https://img.shields.io/github/commit-activity/m/ritartha/offline_AI_robot?style=flat)
![Contributors](https://img.shields.io/github/contributors/ritartha/offline_AI_robot?style=flat)
![Downloads](https://img.shields.io/github/downloads/ritartha/offline_AI_robot/total?style=flat)
![Release](https://img.shields.io/github/v/release/ritartha/offline_AI_robot?style=flat)
