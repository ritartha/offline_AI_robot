/*
  pi_eyes_stream.ino - ESP32 + SSD1306 128x64 OLED "dumb display"

  The PC (chat_eyes_stream.py / roboeyes_gui.py) draws the eyes and sends each
  frame (1024 bytes) over WiFi/UDP. This sketch just shows what it receives.

  Screens:
    1. Boot logo                       robot picture            (boot_logo.h)
    2. Connecting to WiFi              python + server, animated link
    3. Connected + IP                  python + server, solid link
    4. Live eyes                       frames from the PC
    5. Waiting for the server          python + server, animated link
    6. Server not reachable            python + broken link
    7. WiFi lost / reconnecting        python + broken link

  WiFi setup: there is no SSID/password in this file. On first start (or when you
  type  wifi  in the Serial Monitor at any time) Mr. Pi prints the available
  networks and asks for the SSID and password. They are saved in flash, so the
  next start connects automatically. Serial Monitor: 115200 baud.

  Files that must sit in the SAME folder as this .ino:
    boot_logo.h   icons.h

  Wiring (I2C):  OLED VCC->3V3, GND->GND, SDA->GPIO21, SCL->GPIO22

  Libraries (Library Manager):
    - Adafruit SSD1306
    - Adafruit GFX Library
*/
#include <Wire.h>
#include <WiFi.h>
#include <WiFiUdp.h>
#include <ESPmDNS.h>
#include <Preferences.h>
#include <Adafruit_GFX.h>
#include <Adafruit_SSD1306.h>
#include "boot_logo.h" 
#include "boot.h"                // 128x64 boot picture
#include "icons.h"                     // pythonIcon, serverIcon, brokenLinkIcon (32x32)

// ---------- MPU-6050 (GY-521) ACCELEROMETER + GYROSCOPE ----------
// Same I2C bus as the OLED: SDA=GPIO21, SCL=GPIO22, 3V3, GND
#define MPU_ADDR           0x68              // I2C address (AD0 low); 0x69 if AD0 is HIGH
#define MPU_WHO_AM_I       0x75
#define MPU_PWR_MGMT_1     0x6B
#define MPU_ACCEL_XOUT_H   0x3B
#define SENSOR_PORT        4211              // PC listens on this UDP port for sensor data
#define SENSOR_INTERVAL_MS 20               // 50 Hz sensor rate
// -----------------------------------------------------------------

// ---------- NETWORK NAME OF THE ROBOT ----------
const char* HOSTNAME  = "pi-eyes";          // reachable as pi-eyes.local
// (WiFi name + password are entered in the Serial Monitor, not here)

// ---------- ACCESS POINT (AP) MODE ----------
#define AP_PASSWORD  "mrpi1234"             // password for the AP network
#define AP_CHANNEL   6                      // WiFi channel for the AP
#define DISCOVER_MAGIC "DISC"               // 4-byte discovery packet (not a valid 1024-byte frame)

// ---------- CUSTOMISE THE SCREENS ----------
#define BOOT_LOGO_MS      2500             // how long the boot picture stays (0 = skip it)
#define CONNECT_TEXT      "Connecting"     // animated dots are added after it
#define CONNECTED_TITLE   "Connected!"     // max 10 chars (drawn in big letters)
#define WIFI_TIMEOUT_MS   20000            // give up the first attempt after this long
#define WIFI_RETRY_MS     10000            // while WiFi is down, retry this often
#define FRAME_TIMEOUT_MS  4000             // no frame for this long -> "Server not reachable"
// -------------------------------------------

#define SCREEN_WIDTH  128
#define SCREEN_HEIGHT 64
#define OLED_ADDR     0x3C
#define SDA_PIN       21
#define SCL_PIN       22
#define UDP_PORT      4210
#define FRAME_BYTES   (SCREEN_WIDTH * SCREEN_HEIGHT / 8)   // 1024

// icon layout (32x32 icons, left = python, right = server / broken link)
#define ICON_Y        2
#define ICON_LEFT_X   6
#define ICON_RIGHT_X  90
#define LINK_Y        (ICON_Y + 16)    // vertical centre of the link between the icons

Adafruit_SSD1306 display(SCREEN_WIDTH, SCREEN_HEIGHT, &Wire, -1);
WiFiUDP udp;
Preferences prefs;

String wifiSsid = "";                  // current network (loaded from flash or typed in)
String wifiPass = "";
bool setupRequested = false;           // set when the user types something while connecting

bool wifiWasUp = false;                // WiFi state we have already set UDP/mDNS up for
bool live = false;                     // true while frames are arriving
bool haveSeenFrame = false;            // has a server ever sent us a frame?
unsigned long lastFrameMs = 0, lastDrawMs = 0, lastWifiTryMs = 0;

// AP mode
bool apMode = false;                   // true when running as an access point
String apSSID = "";                    // generated from MAC at runtime

// MPU-6050 state
bool mpuOk = false;                    // true if the sensor was found on I2C
IPAddress pcAddr;                      // IP of the PC that sends us frames
bool pcKnown = false;                  // true once we have received at least one frame
unsigned long lastSensorMs = 0;

// ---------------------------------------------------------------
// drawing helpers
// ---------------------------------------------------------------
void drawCentered(const char* txt, int y, uint8_t size) {
  int16_t x1, y1;
  uint16_t w, h;
  display.setTextSize(size);
  display.getTextBounds(txt, 0, y, &x1, &y1, &w, &h);
  display.setCursor((SCREEN_WIDTH - (int)w) / 2, y);
  display.print(txt);
}

// centred text followed by 0-3 animated dots (the dots don't move the text)
void drawWithDots(const char* base, int y, uint8_t dots) {
  int16_t x1, y1;
  uint16_t w, h;
  display.setTextSize(1);
  display.getTextBounds(base, 0, y, &x1, &y1, &w, &h);
  display.setCursor((SCREEN_WIDTH - (int)w) / 2, y);
  display.print(base);
  for (uint8_t i = 0; i < dots; i++) display.print('.');
}

String ssidShort() {
  String s = wifiSsid;
  if (s.length() > 20) s = s.substring(0, 20);
  return s;
}

void drawIcon(int x, int y, const unsigned char* bmp) {
  display.drawBitmap(x, y, bmp, 32, 32, SSD1306_WHITE);
}

// python <-> server with a data packet travelling along a dotted line
void drawConnectIcons(unsigned long now) {
  drawIcon(ICON_LEFT_X, ICON_Y, pythonIcon);
  drawIcon(ICON_RIGHT_X, ICON_Y, serverIcon);
  int pos = (now / 130) % 9;                       // 0..6 = on the line, 7..8 = pause
  for (int i = 0; i < 7; i++) {
    int x = 46 + i * 6;
    if (i == pos) display.fillRect(x - 1, LINK_Y - 3, 5, 6, SSD1306_WHITE);   // the packet
    else          display.fillRect(x, LINK_Y - 1, 2, 2, SSD1306_WHITE);       // idle dot
  }
}

// python <-> server joined by a solid line (connected)
void drawLinkedIcons() {
  drawIcon(ICON_LEFT_X, ICON_Y, pythonIcon);
  drawIcon(ICON_RIGHT_X, ICON_Y, serverIcon);
  display.fillRect(44, LINK_Y - 1, 42, 2, SSD1306_WHITE);
}

// python ... broken link, with a blinking X in the gap
void drawBrokenIcons(unsigned long now) {
  int jitter = ((now / 300) % 2) ? 1 : 0;          // broken link wobbles a little
  drawIcon(ICON_LEFT_X, ICON_Y, pythonIcon);
  drawIcon(ICON_RIGHT_X + jitter, ICON_Y, brokenLinkIcon);
  display.fillRect(44, LINK_Y - 1, 2, 2, SSD1306_WHITE);        // short dashes from each side
  display.fillRect(50, LINK_Y - 1, 2, 2, SSD1306_WHITE);
  display.fillRect(76, LINK_Y - 1, 2, 2, SSD1306_WHITE);
  display.fillRect(82, LINK_Y - 1, 2, 2, SSD1306_WHITE);
  if ((now / 500) % 2) {                                        // blinking X in the gap
    display.drawLine(60, LINK_Y - 3, 68, LINK_Y + 3, SSD1306_WHITE);
    display.drawLine(68, LINK_Y - 3, 60, LINK_Y + 3, SSD1306_WHITE);
  }
}

// ---------------------------------------------------------------
// screens
// ---------------------------------------------------------------
void showBootLogo() {
  if (BOOT_LOGO_MS <= 0) return;
  display.clearDisplay();
  display.drawBitmap(0, 0, bootLogo, SCREEN_WIDTH, SCREEN_HEIGHT, SSD1306_WHITE);
  display.display();
  delay(BOOT_LOGO_MS);
}
void showKrishnaLogo() {
  if (BOOT_LOGO_MS <= 0) return;
  display.clearDisplay();
  display.drawBitmap(0, 0, krishna, SCREEN_WIDTH, SCREEN_HEIGHT, SSD1306_WHITE);
  display.display();
  delay(BOOT_LOGO_MS);
}

// "Connecting to WiFi" screen - edit this function to change how it looks
void drawConnecting(unsigned long elapsed) {
  unsigned long now = millis();
  display.clearDisplay();
  display.setTextColor(SSD1306_WHITE);
  drawConnectIcons(now);
  drawWithDots(CONNECT_TEXT, 37, (elapsed / 400) % 4);     // "Connecting..."
  drawCentered(ssidShort().c_str(), 47, 1);                // network name
  int fill = (int)(96UL * elapsed / WIFI_TIMEOUT_MS);      // progress bar
  if (fill > 96) fill = 96;
  display.drawRect(14, 57, 100, 6, SSD1306_WHITE);
  display.fillRect(16, 59, fill, 2, SSD1306_WHITE);
  display.display();
}

void showConnected() {
  display.clearDisplay();
  display.setTextColor(SSD1306_WHITE);
  drawLinkedIcons();
  drawCentered(CONNECTED_TITLE, 37, 2);
  String ip = "IP: " + WiFi.localIP().toString();
  drawCentered(ip.c_str(), 56, 1);
  display.display();
  delay(2000);
}

void showWifiFailed() {
  unsigned long now = millis();
  display.clearDisplay();
  display.setTextColor(SSD1306_WHITE);
  drawBrokenIcons(now);
  drawCentered("No WiFi", 37, 1);
  drawCentered("Check SSID/password", 47, 1);
  drawCentered("Retrying in background", 56, 1);
  display.display();
  delay(2500);
}

// shown while the router connection is down
void drawWifiLost(unsigned long now) {
  display.clearDisplay();
  display.setTextColor(SSD1306_WHITE);
  drawBrokenIcons(now);
  drawCentered("WiFi not connected", 37, 1);
  drawWithDots("Reconnecting", 47, (now / 400) % 4);
  drawCentered(ssidShort().c_str(), 56, 1);
  display.display();
}

// shown when no PC app is sending frames
void drawServerOffline(unsigned long now) {
  display.clearDisplay();
  display.setTextColor(SSD1306_WHITE);
  String ip = "IP: " + WiFi.localIP().toString();
  if (haveSeenFrame) {                                     // server was there, now gone
    drawBrokenIcons(now);
    drawCentered("Server not reachable", 37, 1);
    drawWithDots("Waiting for PC", 47, (now / 400) % 4);
  } else {                                                 // never connected yet
    drawConnectIcons(now);
    drawWithDots("Waiting for server", 37, (now / 400) % 4);
    drawCentered("Run the Python app", 47, 1);
  }
  drawCentered(ip.c_str(), 56, 1);
  display.display();
}

// ---------------------------------------------------------------
// ---------------------------------------------------------------
// saved credentials
// ---------------------------------------------------------------
void loadCreds() {
  prefs.begin("pieyes", true);
  wifiSsid = prefs.getString("ssid", "");
  wifiPass = prefs.getString("pass", "");
  prefs.end();
}

void saveCreds() {
  prefs.begin("pieyes", false);
  prefs.putString("ssid", wifiSsid);
  prefs.putString("pass", wifiPass);
  prefs.end();
}

void beginWiFi() {
  WiFi.begin(wifiSsid.c_str(), wifiPass.length() ? wifiPass.c_str() : NULL);
}

// ---------------------------------------------------------------
// serial monitor input
// ---------------------------------------------------------------
// Collects typed characters; returns true once Enter was pressed (works with
// "Newline", "Carriage return" and "Both NL & CR" line endings).
bool pollLine(String &out) {
  static String buf;
  static bool lastCR = false;
  while (Serial.available()) {
    char c = Serial.read();
    if (c == '\n' && lastCR) { lastCR = false; continue; }    // second half of CR+LF
    lastCR = (c == '\r');
    if (c == '\n' || c == '\r') { out = buf; buf = ""; return true; }
    if (buf.length() < 100) buf += c;
  }
  return false;
}

String readLine() {                      // waits until the user presses Enter
  String s;
  while (!pollLine(s)) delay(10);
  return s;
}

// ---------------------------------------------------------------
// WiFi connection
// ---------------------------------------------------------------
// Tries to connect with wifiSsid / wifiPass. If interruptible, pressing Enter in
// the Serial Monitor aborts the attempt (setupRequested = true).
bool connectWiFi(bool interruptible) {
  WiFi.mode(WIFI_STA);
  WiFi.disconnect();
  delay(50);
  WiFi.setHostname(HOSTNAME);
  WiFi.setSleep(false);                  // lower latency for streaming
  beginWiFi();
  unsigned long t0 = millis();
  while (WiFi.status() != WL_CONNECTED && millis() - t0 < WIFI_TIMEOUT_MS) {
    drawConnecting(millis() - t0);
    String tmp;
    if (interruptible && pollLine(tmp)) {
      setupRequested = true;
      return false;
    }
    delay(60);
  }
  return WiFi.status() == WL_CONNECTED;
}

// ---------------------------------------------------------------
// WiFi setup through the Serial Monitor
// ---------------------------------------------------------------
#define MAX_NETS 30
String netList[MAX_NETS];
int netCount = 0;

void drawSetupScreen() {
  display.clearDisplay();
  display.setTextColor(SSD1306_WHITE);
  drawCentered("WiFi setup", 0, 2);
  drawCentered("Open Serial Monitor", 24, 1);
  drawCentered("(115200 baud) and", 35, 1);
  drawCentered("choose your WiFi", 46, 1);
  display.display();
}

void printHello() {
  Serial.println();
  Serial.println("==================================================");
  Serial.println("Hello, I am Mr. Pi, a friendly robot made by Ritartha. You need to keep the PC and myself in the same network and run the Python code. Enter the SSID from the list below and connect.");
  Serial.println("==================================================");
  Serial.println("(Serial Monitor: 115200 baud, line ending 'Newline')");
}

void scanAndListNetworks() {
  Serial.println();
  Serial.println("Scanning for WiFi networks, please wait...");
  WiFi.mode(WIFI_STA);
  WiFi.disconnect();
  delay(100);
  int n = WiFi.scanNetworks();
  netCount = 0;
  Serial.println();
  Serial.println("Available WiFi networks:");
  for (int i = 0; i < n && netCount < MAX_NETS; i++) {
    String s = WiFi.SSID(i);
    if (s.length() == 0) continue;                       // hidden network
    bool dup = false;
    for (int j = 0; j < netCount; j++) if (netList[j] == s) dup = true;
    if (dup) continue;                                   // same name on several routers
    netList[netCount++] = s;
    Serial.printf("  %2d) %s   (%d dBm, %s)\n", netCount, s.c_str(), (int)WiFi.RSSI(i),
                  WiFi.encryptionType(i) == WIFI_AUTH_OPEN ? "open" : "secured");
  }
  if (netCount == 0) Serial.println("  (no networks found)");
  WiFi.scanDelete();
}

String askSsid() {
  while (true) {
    Serial.println();
    Serial.println("Step 1/2 - Enter the SSID (type the name, or its number from the list; type r to scan again):");
    String in = readLine();
    in.trim();
    if (in.length() == 0) continue;
    if (in == "r" || in == "R") { scanAndListNetworks(); continue; }
    bool numeric = true;
    for (unsigned i = 0; i < in.length(); i++) if (!isDigit(in.charAt(i))) numeric = false;
    if (numeric) {
      int idx = in.toInt();
      if (idx >= 1 && idx <= netCount) return netList[idx - 1];
    }
    return in;
  }
}

// Runs until the robot is connected; the working SSID/password are saved to flash.
void runWifiSetup() {
  drawSetupScreen();
  while (Serial.available()) Serial.read();              // throw away anything typed earlier
  printHello();

  while (true) {
    scanAndListNetworks();
    wifiSsid = askSsid();
    Serial.println("Selected network: " + wifiSsid);

    Serial.println();
    Serial.println("Step 2/2 - Enter the password (just press Enter if the network is open):");
    wifiPass = readLine();

    Serial.println();
    Serial.println("Connecting to " + wifiSsid + " ...");
    if (connectWiFi(false)) {
      saveCreds();
      Serial.println();
      Serial.println("Connected to " + wifiSsid + "!");
      Serial.println("My IP address: " + WiFi.localIP().toString() + "   (or pi-eyes.local)");
      Serial.println("The network is saved - next time I will connect by myself.");
      Serial.println("Type  wifi  here at any time to choose a different network.");
      Serial.println("Now run the Python code on the PC (same network).");
      return;
    }
    Serial.println();
    Serial.println("Could not connect. Please check the password / signal and try again.");
    drawSetupScreen();
  }
}

void startNetworkServices() {
  MDNS.end();
  MDNS.begin(HOSTNAME);
  udp.stop();
  udp.begin(UDP_PORT);
}

// ---------------------------------------------------------------
// Access Point (AP) mode
// ---------------------------------------------------------------
void buildAPSSID() {
  uint8_t mac[6];
  WiFi.macAddress(mac);
  char buf[20];
  snprintf(buf, sizeof(buf), "MrPi-%02X%02X", mac[4], mac[5]);
  apSSID = String(buf);
}

void drawAPScreen(unsigned long now) {
  display.clearDisplay();
  display.setTextColor(SSD1306_WHITE);
  drawCentered("AP Mode", 0, 2);
  display.setTextSize(1);
  display.setCursor(0, 20);
  display.print("SSID: ");
  display.println(apSSID);
  display.print("Pass: ");
  display.println(AP_PASSWORD);
  display.println();
  display.print("IP:   192.168.4.1");
  display.println();
  drawWithDots("Waiting for PC", 54, (now / 400) % 4);
  display.display();
}

void startAPMode() {
  buildAPSSID();
  WiFi.mode(WIFI_AP);
  WiFi.softAP(apSSID.c_str(), AP_PASSWORD, AP_CHANNEL, 0, 1);
  delay(200);
  apMode = true;
  wifiWasUp = false;
  live = false;
  haveSeenFrame = false;

  udp.stop();
  udp.begin(UDP_PORT);
  MDNS.end();
  MDNS.begin(HOSTNAME);

  Serial.println();
  Serial.println("=== AP MODE ===");
  Serial.println("Network: " + apSSID);
  Serial.println("Password: " AP_PASSWORD);
  Serial.println("IP: 192.168.4.1");
  Serial.println("Connect your PC to this network, then run the Python code.");
  Serial.println("Type  wifi  to switch back to WiFi mode.");
  Serial.println();

  drawAPScreen(millis());
}

// ---------------------------------------------------------------
// MPU-6050
// ---------------------------------------------------------------
bool initMPU() {
  Wire.beginTransmission(MPU_ADDR);
  Wire.write(MPU_WHO_AM_I);
  uint8_t err = Wire.endTransmission(false);
  if (err != 0) {
    Serial.printf("MPU I2C error %d (check wiring SDA=21 SCL=22)\n", err);
    return false;
  }
  Wire.requestFrom(MPU_ADDR, 1);
  if (Wire.available() < 1) {
    Serial.println("MPU WHO_AM_I: no response");
    return false;
  }
  uint8_t who = Wire.read();
  Serial.printf("MPU WHO_AM_I = 0x%02X\n", who);
  // Accept any non-zero response - clones may return various IDs
  if (who == 0x00 || who == 0xFF) return false;

  Wire.beginTransmission(MPU_ADDR);
  Wire.write(MPU_PWR_MGMT_1);
  Wire.write(0);                                   // wake up (clear sleep bit)
  Wire.endTransmission(true);
  delay(30);                                       // let the sensor stabilise
  return true;
}

void readMPU(int16_t* out) {
  Wire.beginTransmission(MPU_ADDR);
  Wire.write(MPU_ACCEL_XOUT_H);
  Wire.endTransmission(false);
  Wire.requestFrom(MPU_ADDR, 14);
  uint8_t buf[14];
  int i = 0;
  while (Wire.available() && i < 14) buf[i++] = Wire.read();
  if (i < 14) { memset(out, 0, 12); return; }     // read failed
  out[0] = (int16_t)((buf[0]  << 8) | buf[1]);    // accel X
  out[1] = (int16_t)((buf[2]  << 8) | buf[3]);    // accel Y
  out[2] = (int16_t)((buf[4]  << 8) | buf[5]);    // accel Z
  // buf[6..7] = temperature (skipped)
  out[3] = (int16_t)((buf[8]  << 8) | buf[9]);    // gyro X
  out[4] = (int16_t)((buf[10] << 8) | buf[11]);   // gyro Y
  out[5] = (int16_t)((buf[12] << 8) | buf[13]);   // gyro Z
}

void sendSensorData(int16_t* data) {
  if (!pcKnown) return;
  uint8_t pkt[14];
  pkt[0] = 'M'; pkt[1] = 'P';
  memcpy(pkt + 2, data, 12);            // 6 × int16_t, little-endian on ESP32
  udp.beginPacket(pcAddr, SENSOR_PORT);
  udp.write(pkt, 14);
  udp.endPacket();
}

void setup() {
  Serial.begin(115200);
  delay(200);
  Serial.println("=== FIRMWARE v2 (MPU-6050 enabled) ===");
  Wire.begin(SDA_PIN, SCL_PIN);
  Wire.setClock(400000);                 // 400 kHz fast mode (max for MPU-6050; also fine for the OLED)

  if (!display.begin(SSD1306_SWITCHCAPVCC, OLED_ADDR)) {
    Serial.println("OLED not found - check wiring / address");
    while (true) delay(1000);
  }

  mpuOk = initMPU();
  if (mpuOk) Serial.println("MPU-6050 (GY-521) found on I2C.");
  else        Serial.println("MPU-6050 not found - sensor data will not be available.");

  showBootLogo();
  /*showKrishnaLogo();*/
  loadCreds();

  bool ok = false;
  if (wifiSsid.length()) {
    Serial.println();
    Serial.println("Connecting to saved network: " + wifiSsid);
    Serial.println("(press Enter here to choose a different network)");
    ok = connectWiFi(true);
  }

  if (!ok && (setupRequested || wifiSsid.length() == 0)) {
    runWifiSetup();                      // returns once connected
    ok = true;
  }

  if (ok) {
    Serial.println("IP: " + WiFi.localIP().toString());
    startNetworkServices();
    wifiWasUp = true;
    showConnected();
  } else {                               // saved network not reachable right now
    Serial.println("Could not reach " + wifiSsid + " - I will keep trying.");
    Serial.println("Type  wifi  to choose a different network.");
    Serial.println("Type  ap   to create an access point instead.");
    wifiWasUp = false;                   // loop() keeps retrying
    lastWifiTryMs = millis();
    showWifiFailed();
  }
}

void loop() {
  unsigned long now = millis();

  // ---- 0) serial commands ----
  String cmd;
  if (pollLine(cmd)) {
    cmd.trim();
    cmd.toLowerCase();
    if (cmd == "wifi" || cmd == "setup") {
      apMode = false;
      runWifiSetup();
      startNetworkServices();
      wifiWasUp = true;
      live = false;
      showConnected();
      return;
    }
    if (cmd == "ap") {
      startAPMode();
      return;
    }
  }

  // ---- AP mode: just serve frames, no WiFi reconnect logic ----
  if (apMode) {
    // receive frames
    bool gotFrame = false;
    int n;
    while ((n = udp.parsePacket()) > 0) {
      if (n == FRAME_BYTES) {
        pcAddr = udp.remoteIP();
        pcKnown = true;
        udp.read(display.getBuffer(), FRAME_BYTES);
        gotFrame = true;
      } else if (n == 4) {
        char disc[5] = {};
        udp.read(disc, 4);
        if (memcmp(disc, DISCOVER_MAGIC, 4) == 0) {
          String reply = "PIEYES\n" + String(HOSTNAME) + "\n" + WiFi.softAPIP().toString() + "\nAP:" + apSSID;
          udp.beginPacket(udp.remoteIP(), udp.remotePort());
          udp.print(reply);
          udp.endPacket();
        }
      } else {
        uint8_t junk[64];
        while (n > 0) { int r = udp.read(junk, min(n, 64)); if (r <= 0) break; n -= r; }
      }
    }
    if (gotFrame) {
      live = true; haveSeenFrame = true; lastFrameMs = now;
      display.display();
    } else if (live && now - lastFrameMs > FRAME_TIMEOUT_MS) {
      live = false;
    }
    // MPU sensor data
    if (mpuOk && pcKnown && now - lastSensorMs >= SENSOR_INTERVAL_MS) {
      lastSensorMs = now;
      int16_t sensor[6];
      readMPU(sensor);
      sendSensorData(sensor);
    }
    if (!live && now - lastDrawMs > 100) {
      lastDrawMs = now;
      drawAPScreen(now);
    }
    delay(1);
    return;
  }

  // ---- 1) WiFi down? show it and reconnect ----
  if (WiFi.status() != WL_CONNECTED) {
    wifiWasUp = false;
    live = false;
    if (now - lastWifiTryMs > WIFI_RETRY_MS) {
      lastWifiTryMs = now;
      WiFi.disconnect();
      beginWiFi();
    }
    if (now - lastDrawMs > 100) {
      lastDrawMs = now;
      drawWifiLost(now);
    }
    delay(10);
    return;
  }
  if (!wifiWasUp) {                      // WiFi just came (back) up
    wifiWasUp = true;
    startNetworkServices();
    live = false;
  }

  // ---- 2) receive frames (keep only the newest, so we never lag behind) ----
  bool gotFrame = false;
  int n;
  while ((n = udp.parsePacket()) > 0) {
    if (n == FRAME_BYTES) {
      pcAddr = udp.remoteIP();
      pcKnown = true;
      udp.read(display.getBuffer(), FRAME_BYTES);
      gotFrame = true;
    } else if (n == 4) {
      // Discovery: respond with device info so the GUI can auto-detect us
      char disc[5] = {};
      udp.read(disc, 4);
      if (memcmp(disc, DISCOVER_MAGIC, 4) == 0) {
        String reply = "PIEYES\n" + String(HOSTNAME) + "\n" + WiFi.localIP().toString() + "\nSTA:" + wifiSsid;
        udp.beginPacket(udp.remoteIP(), udp.remotePort());
        udp.print(reply);
        udp.endPacket();
      }
    } else {
      uint8_t junk[64];
      while (n > 0) { int r = udp.read(junk, min(n, 64)); if (r <= 0) break; n -= r; }
    }
  }

  if (gotFrame) {
    live = true;
    haveSeenFrame = true;
    lastFrameMs = now;
    display.display();
  } else if (live && now - lastFrameMs > FRAME_TIMEOUT_MS) {
    live = false;                        // PC app closed -> offline screen
  }

  // ---- 2b) read the MPU-6050 and send sensor data to the PC ----
  if (mpuOk && pcKnown && now - lastSensorMs >= SENSOR_INTERVAL_MS) {
    lastSensorMs = now;
    int16_t sensor[6];
    readMPU(sensor);
    sendSensorData(sensor);
  }

  // ---- 3) not live: animate the "waiting / not reachable" screen ----
  if (!live && now - lastDrawMs > 100) {
    lastDrawMs = now;
    drawServerOffline(now);
  }

  delay(1);
}
