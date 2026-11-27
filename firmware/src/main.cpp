/**
 * EdgeVolt — grid monitoring node firmware
 * Target : ESP32-WROOM-32 DevKit (PlatformIO, Arduino framework)
 * Sensors: ZMPT101B (voltage), SCT-013-030 CT (30 A : 1 V, built-in burden), DHT22
 * Alerts : active buzzer + red/green LEDs (edge decision tree, works offline)
 * Link   : MQTT (Eclipse Mosquitto) -> backend/mqtt_subscriber.py -> InfluxDB
 *
 * Design notes
 *  - Current: the SCT-013-030 outputs 1 V RMS at 30 A and already contains its burden
 *    resistor, so  I_rms = 30 A/V * V_ct,rms  (NO external burden resistor).
 *  - Voltage: single VOLTAGE_CAL factor, calibrate once against a known mains value.
 *  - WiFi/MQTT are NON-blocking: sampling and local alerts never wait for the network.
 *  - 200 ms sampling windows (10 cycles @ 50 Hz): RMS + zero-cross frequency in one pass.
 *  - Node is powered from a POWER BANK so it survives load shedding and records the collapse.
 *  - Credentials live in include/secrets.h (git-ignored). Copy secrets.example.h to start.
 */

#include <Arduino.h>
#include <WiFi.h>
#include <PubSubClient.h>
#include <ArduinoJson.h>
#include <DHT.h>

// ========================= user configuration =========================
// Put your credentials in firmware/include/secrets.h (see secrets.example.h).
#if __has_include("secrets.h")
#include "secrets.h"
#else
#error "Create firmware/include/secrets.h from secrets.example.h (WiFi + MQTT settings)"
#endif
#ifndef NODE_ID
#define NODE_ID "node1"
#endif
#ifndef MQTT_PORT
#define MQTT_PORT 1883
#endif

// ============ pin map (ADC1 only — ADC2 cannot be used with WiFi) ====
#define PIN_VOLTAGE 34   // ZMPT101B OUT
#define PIN_CURRENT 35   // SCT-013-030 via bias network (J node)
#define PIN_DHT     4    // DHT22 DATA
#define PIN_BUZZER  25   // ACTIVE buzzer module (+ leg)
#define PIN_LED_RED 26   // via 220R
#define PIN_LED_GRN 27   // via 220R

// ========================= calibration ================================
const float ADC_VREF   = 3.3f;
const float ADC_MAX    = 4095.0f;
const float CT_AMPS_PER_VOLT = 30.0f;  // SCT-013-030: 30 A <-> 1 V RMS (built-in burden)
const float I_NOISE_A  = 0.00f;    // ADC noise floor in A (measure with clamp OPEN / no load, then set)
float VOLTAGE_CAL      = 425.0f;   // CALIBRATE: 230 / adc_rms shown at known mains

// Edge decision tree — regenerate with ml/train_edge_tree.py.
// Defaults below are the physical design values; the synthetic-trained
// depth-3 tree (splits at 99.5 V and 201.6 V) confirms these bands.
struct EdgeTree {
  float v_out   = 170.0f;   // V — below this an outage is declared
  float v_low   = 198.0f;   // V — sag / pre-shedding warning
  float dv_1min = -6.0f;    // V — drop accumulated over the last minute
};
EdgeTree tree;

// ========================= objects ====================================
WiFiClient wifiClient;
PubSubClient mqtt(wifiClient);
DHT dht(PIN_DHT, DHT22);

// running DC-offset estimates in ADC counts (start at mid-scale)
float dcV = 2048.0f, dcI = 2048.0f;

// 60-sample (1 minute @ 1 Hz) ring buffer of vRms
const int RING = 60;
float vRing[RING];
int ringIdx = 0, ringFill = 0;

unsigned long lastDht = 0;
float tempC = NAN, humPct = NAN;

// ========================= sampling ===================================
/**
 * One 200 ms window (10 cycles @ 50 Hz) on one pin:
 *  - RMS with DC removed (running offset estimate)
 *  - frequency from zero crossings with hysteresis (+-20 counts)
 * Combining both in one pass keeps the whole loop near 1 Hz.
 */
void sampleWindow(int pin, float &dc, float &rmsVolts, float &freq) {
  const uint32_t WIN_US = 200000UL;
  double s = 0, s2 = 0;
  uint32_t n = 0, cross = 0, tFirst = 0, tLast = 0;
  bool high = false;
  uint32_t t0 = micros();
  while (micros() - t0 < WIN_US) {
    int raw = analogRead(pin);
    s  += raw;
    s2 += (double)raw * raw;
    n++;
    if (!high && raw > dc + 20) {        // hysteresis: no noise double-counts
      high = true;
      uint32_t t = micros();
      if (cross == 0) tFirst = t;
      tLast = t;
      cross++;
    } else if (high && raw < dc - 20) {
      high = false;
    }
  }
  double mean = s / n;
  double rmsCounts = sqrt(max(0.0, s2 / n - mean * mean));
  dc = 0.9f * dc + 0.1f * (float)mean;   // slow-tracking offset estimate
  rmsVolts = (float)(rmsCounts / ADC_MAX * ADC_VREF);
  freq = (cross > 1) ? (cross - 1) * 1.0e6f / (float)(tLast - tFirst) : 0.0f;
}

// ---- 1-minute ring-buffer statistics (matches the edge-tree features) ----
float vAvgOneMin() {
  if (ringFill == 0) return 0.0f;
  float s = 0;
  for (int k = 0; k < ringFill; k++) s += vRing[k];
  return s / ringFill;
}
float dvOneMin(float vNow) {
  if (ringFill < RING) return 0.0f;     // not enough history yet
  return vNow - vRing[ringIdx];         // ringIdx points at the oldest sample
}
void pushV(float v) {
  vRing[ringIdx] = v;
  ringIdx = (ringIdx + 1) % RING;
  if (ringFill < RING) ringFill++;
}

// ---- edge classification (works with WiFi down) ----
int classify(float v, float dv) {
  if (v < tree.v_out)                     return 2;  // outage
  if (v < tree.v_low || dv < tree.dv_1min) return 1;  // sag / pre-outage
  return 0;
}

void setAlerts(int level) {
  digitalWrite(PIN_LED_GRN, level == 0 ? HIGH : LOW);
  digitalWrite(PIN_LED_RED, level  >  0 ? HIGH : LOW);
  digitalWrite(PIN_BUZZER,  level == 2 ? HIGH : LOW);  // active buzzer
}

// ========================= MQTT =======================================
String topicData()   { return String("edgevolt/") + NODE_ID + "/data"; }
String topicStatus() { return String("edgevolt/") + NODE_ID + "/status"; }

// Non-blocking: ONE attempt, rate-limited. Edge alerts must never wait for WiFi/MQTT.
unsigned long lastMqttTry = 0, lastWifiTry = 0;
bool mqttTryConnect() {
  if (mqtt.connected()) return true;
  if (WiFi.status() != WL_CONNECTED) return false;
  if (millis() - lastMqttTry < 5000) return false;
  lastMqttTry = millis();
  String cid = String("edgevolt-") + NODE_ID + "-" + String(random(0xffff), HEX);
  // Last Will: the broker announces "offline" if the node dies
  if (mqtt.connect(cid.c_str(), topicStatus().c_str(), 0, true, "offline")) {
    mqtt.publish(topicStatus().c_str(), "online", true);
    Serial.println("[mqtt] connected");
    return true;
  }
  Serial.printf("[mqtt] failed rc=%d (will retry)\n", mqtt.state());
  return false;
}

void publishReading(float v, float i, float f, float p, int level) {
  JsonDocument doc;
  doc["node"]     = NODE_ID;
  doc["v_rms"]    = roundf(v * 100) / 100;
  doc["i_rms"]    = roundf(i * 100) / 100;
  doc["freq"]     = roundf(f * 100) / 100;
  doc["power_va"] = roundf(p * 10) / 10;   // apparent power; pf not measured
  doc["anomaly"]  = level;
  if (isnan(tempC))  doc["temp"] = nullptr;  // JSON null -> skipped by subscriber
  else               doc["temp"] = roundf(tempC * 10) / 10;
  if (isnan(humPct)) doc["hum"]  = nullptr;
  else               doc["hum"]  = roundf(humPct * 10) / 10;

  char buf[256];
  size_t len = serializeJson(doc, buf, sizeof(buf));
  mqtt.publish(topicData().c_str(), (const uint8_t *)buf, len);
}

// ========================= setup / loop ================================
void setup() {
  Serial.begin(115200);
  analogReadResolution(12);
  analogSetPinAttenuation(PIN_VOLTAGE, ADC_11db);
  analogSetPinAttenuation(PIN_CURRENT, ADC_11db);

  pinMode(PIN_BUZZER, OUTPUT);
  pinMode(PIN_LED_RED, OUTPUT);
  pinMode(PIN_LED_GRN, OUTPUT);
  digitalWrite(PIN_BUZZER, LOW);
  digitalWrite(PIN_LED_RED, LOW);
  digitalWrite(PIN_LED_GRN, LOW);

  dht.begin();

  WiFi.mode(WIFI_STA);
  WiFi.begin(WIFI_SSID, WIFI_PASS);     // non-blocking: node works offline immediately
  mqtt.setServer(MQTT_HOST, MQTT_PORT);
  mqtt.setBufferSize(512);
  mqtt.setSocketTimeout(2);             // a dead broker must not stall sampling
}

void loop() {
  uint32_t t0 = millis();

  // connectivity is best-effort; sampling + edge alerts ALWAYS run
  if (WiFi.status() != WL_CONNECTED && millis() - lastWifiTry > 10000) {
    lastWifiTry = millis();
    WiFi.disconnect(); WiFi.begin(WIFI_SSID, WIFI_PASS);
  }
  bool online = mqttTryConnect();
  if (online) mqtt.loop();

  // ---- acquire: two 200 ms windows, ~1 Hz cadence ----
  float vAdc, vF, iAdc, iF;
  sampleWindow(PIN_VOLTAGE, dcV, vAdc, vF);
  sampleWindow(PIN_CURRENT, dcI, iAdc, iF);

  float vRms  = vAdc * VOLTAGE_CAL;
  float iRaw  = iAdc * CT_AMPS_PER_VOLT;
  float iRms  = sqrtf(fmaxf(0.0f, iRaw * iRaw - I_NOISE_A * I_NOISE_A));   // remove noise floor in quadrature
  float power = vRms * iRms;            // apparent power (VA)
  float dv    = dvOneMin(vRms);
  float vAvg  = vAvgOneMin();
  pushV(vRms);

  int level = classify(vRms, dv);
  setAlerts(level);

  // ---- DHT22 every 5 s ----
  if (millis() - lastDht > 5000) {
    lastDht = millis();
    float t = dht.readTemperature();
    float h = dht.readHumidity();
    if (!isnan(t)) tempC = t;
    if (!isnan(h)) humPct = h;
  }

  if (online) publishReading(vRms, iRms, vF, power, level);   // offline: edge alerts still active

  Serial.printf("V=%.1fV  I=%.2fA  f=%.2fHz  P=%.0fVA  dv=%.2fV  avg=%.1fV  lvl=%d\n",
                vRms, iRms, vF, power, dv, vAvg, level);

  // ---- hold the 1 Hz cadence (the two windows already cost ~400 ms) ----
  uint32_t spent = millis() - t0;
  if (spent < 1000) delay(1000 - spent);
}
