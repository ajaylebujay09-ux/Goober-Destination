/*
  Goober Dashers - ESP32 weather sensor
  ------------------------------------
  Reads temperature + humidity (DHT sensor on GPIO 4) and a water level
  sensor (analog, on GPIO 1) and sends them to the website every 10 seconds:

      POST <SERVER_URL>/sensors/reading      (JSON)

  Wiring
    DHT11/DHT22:   VCC -> 3.3V,  GND -> GND,  DATA -> GPIO 4
                   (a 10k resistor DATA->3.3V if your DHT is a bare sensor, not a small board)
    Water sensor:  +   -> 3.3V,  -   -> GND,  S    -> GPIO 1
    GPIO 1 is an analog (ADC) pin on the ESP32-S3. On the older classic ESP32,
    GPIO 1 is the USB serial TX pin and can NOT read analog: use GPIO 34 there
    and change WATER_PIN below.

  Arduino IDE setup (once)
    1. Boards Manager: install "esp32" by Espressif Systems.
    2. Tools -> Board: "ESP32S3 Dev Module" (or your board).
    3. Library Manager: install "DHT sensor library" by Adafruit
       (accept "Adafruit Unified Sensor" when it asks).
    4. Fill in the settings below, plug in the ESP32, click Upload.
    5. Tools -> Serial Monitor at 115200 baud to see what it sends.
*/

#include <WiFi.h>
#include <WiFiClientSecure.h>
#include <HTTPClient.h>
#include <DHT.h>

// ======================= YOUR SETTINGS ==========================
const char* WIFI_NAME     = "YOUR_WIFI_NAME";
const char* WIFI_PASSWORD = "YOUR_WIFI_PASSWORD";

// The website. Online:  "https://your-project.vercel.app"
// On your laptop (same Wi-Fi): "http://192.168.1.23:8000"  (your laptop's IP address)
const char* SERVER_URL = "https://your-project.vercel.app";

const char* DEVICE_ID  = "esp32-1";
const char* DEVICE_KEY = "";          // only if you set DEVICE_KEY on the server; else leave ""

#define DHT_PIN    4
#define DHT_TYPE   DHT11              // change to DHT22 if you have the white DHT22
#define WATER_PIN  1
const unsigned long SEND_EVERY_MS = 10000;
// ================================================================

DHT dht(DHT_PIN, DHT_TYPE);
unsigned long lastSend = 0;

void connectWifi() {
  if (WiFi.status() == WL_CONNECTED) return;
  Serial.printf("Connecting to Wi-Fi \"%s\"", WIFI_NAME);
  WiFi.mode(WIFI_STA);
  WiFi.begin(WIFI_NAME, WIFI_PASSWORD);
  for (int i = 0; i < 40 && WiFi.status() != WL_CONNECTED; i++) {
    delay(500);
    Serial.print(".");
  }
  Serial.println(WiFi.status() == WL_CONNECTED ? " connected, IP " + WiFi.localIP().toString()
                                               : " FAILED (check name/password, 2.4 GHz network)");
}

int readWaterRaw() {
  long sum = 0;                       // average a few readings: the sensor is noisy
  for (int i = 0; i < 10; i++) {
    sum += analogRead(WATER_PIN);
    delay(5);
  }
  return sum / 10;                    // 0 (dry) ... about 2000-3000 (under water)
}

String jsonNumberOrNull(float v, int decimals) {
  return isnan(v) ? String("null") : String(v, decimals);
}

void sendReading() {
  float temperature = dht.readTemperature();   // °C
  float humidity    = dht.readHumidity();      // %
  int   water       = readWaterRaw();

  String body = String("{\"device_id\":\"") + DEVICE_ID + "\"" +
                ",\"temperature_c\":" + jsonNumberOrNull(temperature, 1) +
                ",\"humidity_pct\":"  + jsonNumberOrNull(humidity, 0) +
                ",\"water_raw\":"     + String(water) + "}";
  Serial.println("Sending: " + body);
  if (isnan(temperature)) Serial.println("  (DHT not answering: check the wire on GPIO 4 and DHT_TYPE)");

  connectWifi();
  if (WiFi.status() != WL_CONNECTED) return;

  HTTPClient http;
  String url = String(SERVER_URL) + "/sensors/reading";
  WiFiClientSecure secure;
  WiFiClient plain;
  if (url.startsWith("https")) {
    secure.setInsecure();             // simple for a demo: do not check the site's certificate
    http.begin(secure, url);
  } else {
    http.begin(plain, url);
  }
  http.addHeader("Content-Type", "application/json");
  if (strlen(DEVICE_KEY) > 0) http.addHeader("X-Device-Key", DEVICE_KEY);
  http.setTimeout(10000);
  int code = http.POST(body);
  Serial.printf("  -> server answered %d: %s\n", code, code > 0 ? http.getString().c_str() : http.errorToString(code).c_str());
  http.end();
}

void setup() {
  Serial.begin(115200);
  delay(500);
  Serial.println("\nGoober Dashers ESP32 sensor");
  analogReadResolution(12);           // 0..4095
  dht.begin();
  connectWifi();
}

void loop() {
  if (millis() - lastSend >= SEND_EVERY_MS || lastSend == 0) {
    lastSend = millis();
    sendReading();
  }
  delay(100);
}
