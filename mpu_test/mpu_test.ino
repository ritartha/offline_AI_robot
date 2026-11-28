/*
 * mpu_test.ino — Standalone MPU-6050 test for ESP32
 * 
 * Reads accelerometer + gyroscope data and prints it to Serial Monitor.
 * No WiFi, no OLED — just ESP32 + MPU-6050.
 * 
 * Wiring:
 *   MPU VCC → 3V3
 *   MPU GND → GND
 *   MPU SDA → GPIO 21
 *   MPU SCL → GPIO 22
 *   MPU AD0 → GND  (address = 0x68)
 * 
 * Serial Monitor: 115200 baud
 */

#include <Wire.h>

#define SDA_PIN  21
#define SCL_PIN  22
#define MPU_ADDR 0x68

void setup() {
  Serial.begin(115200);
  delay(500);
  Serial.println();
  Serial.println("============================");
  Serial.println("  MPU-6050 Standalone Test");
  Serial.println("============================");

  // ---- Step 1: Start I2C ----
  Wire.begin(SDA_PIN, SCL_PIN);
  Wire.setClock(400000);
  Serial.printf("I2C started: SDA=%d  SCL=%d  Clock=400kHz\n", SDA_PIN, SCL_PIN);

  // ---- Step 2: I2C bus scan ----
  Serial.println("\nScanning I2C bus...");
  int found = 0;
  for (uint8_t addr = 1; addr < 127; addr++) {
    Wire.beginTransmission(addr);
    if (Wire.endTransmission() == 0) {
      Serial.printf("  Found device at 0x%02X", addr);
      if (addr == 0x68 || addr == 0x69) Serial.print("  ← MPU-6050!");
      if (addr == 0x3C || addr == 0x3D) Serial.print("  ← OLED (SSD1306)");
      Serial.println();
      found++;
    }
  }
  if (found == 0) {
    Serial.println("  *** NO devices found! Check wiring. ***");
    Serial.println("  - Is VCC connected to 3V3?");
    Serial.println("  - Is GND connected?");
    Serial.println("  - SDA on GPIO 21, SCL on GPIO 22?");
    Serial.println("  - Are solder joints solid on the GY-521 header?");
    Serial.println("\nHalting. Fix wiring and reset.");
    while (true) delay(1000);
  }

  // ---- Step 3: Read WHO_AM_I register ----
  Serial.println("\nReading WHO_AM_I (register 0x75)...");
  Wire.beginTransmission(MPU_ADDR);
  Wire.write(0x75);
  uint8_t err = Wire.endTransmission(false);
  if (err != 0) {
    Serial.printf("  I2C error %d when addressing 0x%02X\n", err, MPU_ADDR);
    Serial.println("  Error codes: 1=data too long, 2=NACK on addr, 3=NACK on data, 4=other");
    if (err == 2) {
      Serial.println("  → Device did not acknowledge. Try AD0 pin to VCC (address 0x69).");
    }
    Serial.println("\nHalting.");
    while (true) delay(1000);
  }

  Wire.requestFrom(MPU_ADDR, 1);
  if (Wire.available() < 1) {
    Serial.println("  No data returned from WHO_AM_I read.");
    Serial.println("\nHalting.");
    while (true) delay(1000);
  }

  uint8_t whoAmI = Wire.read();
  Serial.printf("  WHO_AM_I = 0x%02X", whoAmI);
  if (whoAmI == 0x68) Serial.println("  ✓ Genuine MPU-6050");
  else if (whoAmI == 0x72) Serial.println("  ✓ MPU-6052C variant");
  else if (whoAmI == 0x70) Serial.println("  ✓ MPU-6500");
  else if (whoAmI == 0x98) Serial.println("  ✓ ICM-20600 (compatible clone)");
  else if (whoAmI == 0x19) Serial.println("  ✓ MPU-6886 (compatible clone)");
  else Serial.printf("  (unexpected, but trying anyway)\n");

  // ---- Step 4: Wake up the MPU-6050 ----
  Serial.println("\nWaking up MPU-6050 (clear sleep bit)...");
  Wire.beginTransmission(MPU_ADDR);
  Wire.write(0x6B);  // PWR_MGMT_1
  Wire.write(0x00);  // Clear sleep
  err = Wire.endTransmission(true);
  if (err != 0) {
    Serial.printf("  Write error %d\n", err);
  } else {
    Serial.println("  Done.");
  }
  delay(100);

  // ---- Step 5: Configure (defaults: ±2g accel, ±250°/s gyro) ----
  Serial.println("\nUsing default ranges: Accel ±2g, Gyro ±250°/s");
  Serial.println("Scale factors: Accel = 16384 LSB/g, Gyro = 131 LSB/(°/s)\n");

  Serial.println("===== LIVE DATA (every 200ms) =====");
  Serial.println("   Accel (g)             Gyro (°/s)         Temp (°C)");
  Serial.println("   X       Y       Z     X       Y       Z");
  Serial.println("-------------------------------------------------------");
}

void loop() {
  // Read 14 bytes starting at register 0x3B
  Wire.beginTransmission(MPU_ADDR);
  Wire.write(0x3B);
  if (Wire.endTransmission(false) != 0) {
    Serial.println("Read error!");
    delay(500);
    return;
  }

  Wire.requestFrom(MPU_ADDR, (uint8_t)14);
  uint8_t buf[14];
  int i = 0;
  while (Wire.available() && i < 14) {
    buf[i++] = Wire.read();
  }

  if (i < 14) {
    Serial.printf("Only got %d/14 bytes\n", i);
    delay(500);
    return;
  }

  // Parse raw values (big-endian from MPU)
  int16_t ax = (int16_t)((buf[0]  << 8) | buf[1]);
  int16_t ay = (int16_t)((buf[2]  << 8) | buf[3]);
  int16_t az = (int16_t)((buf[4]  << 8) | buf[5]);
  int16_t tmp = (int16_t)((buf[6] << 8) | buf[7]);
  int16_t gx = (int16_t)((buf[8]  << 8) | buf[9]);
  int16_t gy = (int16_t)((buf[10] << 8) | buf[11]);
  int16_t gz = (int16_t)((buf[12] << 8) | buf[13]);

  // Convert to real units
  float ax_g = ax / 16384.0;
  float ay_g = ay / 16384.0;
  float az_g = az / 16384.0;
  float gx_dps = gx / 131.0;
  float gy_dps = gy / 131.0;
  float gz_dps = gz / 131.0;
  float temp_c = tmp / 340.0 + 36.53;

  Serial.printf("  %+6.2f  %+6.2f  %+6.2f  |  %+7.1f  %+7.1f  %+7.1f  |  %.1f\n",
                ax_g, ay_g, az_g, gx_dps, gy_dps, gz_dps, temp_c);

  delay(200);  // 5 readings per second
}
