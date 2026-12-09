#include "mqtt_cloud.h"
#include "priority_engine.h"
#include <WiFi.h>
#include <PubSubClient.h>
#include <ArduinoJson.h>
#include <string.h>

// Credentials & broker config (switch mqtt_server to PC Gateway IP later)
static const char* WIFI_SSID   = "YOUR_WIFI_SSID";
static const char* WIFI_PASS   = "YOUR_WIFI_PASSWORD";
static const char* MQTT_SERVER = "app.coreiot.io";
static const int   MQTT_PORT   = 1883;
static const char* MQTT_TOKEN  = "YOUR_DEVICE_TOKEN";

static WiFiClient espClient;
static PubSubClient mqttClient(espClient);

static unsigned long lastReconnectAttempt = 0;
static unsigned long lastTelemetrySend = 0;
static int failCount = 0;

static PrioritySource parse_source(const char* src_str) {
  if (!src_str) return SRC_MANUAL;
  if (strcmp(src_str, "SAFETY") == 0)   return SRC_SAFETY;
  if (strcmp(src_str, "MANUAL") == 0)   return SRC_MANUAL;
  if (strcmp(src_str, "SCHEDULE") == 0) return SRC_SCHEDULE;
  return SRC_AUTO;
}

// Parse incoming CoreIOT RPC: v1/devices/me/rpc/request/<req_id>
static void mqtt_callback(char* topic, byte* payload, unsigned int length) {
  JsonDocument doc;
  DeserializationError err = deserializeJson(doc, payload, length);
  if (err) return;

  const char* method = doc["method"] | "";

  // Case 1: Structured command from RuleChain / PC Gateway
  // Payload: {"method":"control","params":{"command_id":"c1","target":"FAN","source":"SCHEDULE","action":true,"duration_ms":0}}
  if (strcmp(method, "control") == 0 && doc["params"].is<JsonObject>()) {
    JsonObject p = doc["params"];

    if (p["mode"].is<const char*>()) {
      if (xStateMutex != NULL && xSemaphoreTake(xStateMutex, portMAX_DELAY) == pdTRUE) {
        strncpy(glob_room_mode, p["mode"], 15);
        glob_room_mode[15] = '\0';
        xSemaphoreGive(xStateMutex);
      }
      return;
    }

    Command cmd = {};
    strncpy(cmd.command_id, p["command_id"] | "", 31);
    strncpy(cmd.target, p["target"] | "FAN", 15);
    cmd.source = parse_source(p["source"] | "MANUAL");
    cmd.action = p["action"] | false;
    cmd.duration_ms = p["duration_ms"] | 0;
    cmd.age_ms = p["age_ms"] | 0;
    cmd.release = p["release"] | false;

    xQueueSend(xCommandQueue, &cmd, 0);
  }
  // Case 2: Simple CoreIOT Dashboard switch widget (e.g., method: "setFan", params: true)
  else if (strcmp(method, "setFan") == 0 || strcmp(method, "setLight") == 0) {
    Command cmd = {};
    snprintf(cmd.command_id, sizeof(cmd.command_id), "rpc_%lu", millis());
    strcpy(cmd.target, (strcmp(method, "setFan") == 0) ? "FAN" : "LIGHT");
    cmd.source = SRC_MANUAL;
    cmd.action = doc["params"] | false;
    cmd.duration_ms = 600000; // Default 10-min manual override
    cmd.age_ms = 0;
    cmd.release = false;

    xQueueSend(xCommandQueue, &cmd, 0);
  }
  // Case 3: Release manual override button on Dashboard
  else if (strcmp(method, "releaseFan") == 0 || strcmp(method, "releaseLight") == 0) {
    Command cmd = {};
    snprintf(cmd.command_id, sizeof(cmd.command_id), "rel_%lu", millis());
    strcpy(cmd.target, (strcmp(method, "releaseFan") == 0) ? "FAN" : "LIGHT");
    cmd.source = SRC_MANUAL;
    cmd.action = false;
    cmd.duration_ms = 0;
    cmd.age_ms = 0;
    cmd.release = true;

    xQueueSend(xCommandQueue, &cmd, 0);
  }
}

void mqtt_init() {
  WiFi.mode(WIFI_STA);
  WiFi.begin(WIFI_SSID, WIFI_PASS);
  mqttClient.setServer(MQTT_SERVER, MQTT_PORT);
  mqttClient.setCallback(mqtt_callback);
  mqttClient.setBufferSize(512);
}

void mqtt_publish_telemetry() {
  if (!mqttClient.connected()) return;

  char mode_copy[16] = "";
  bool fan_copy = false;
  bool light_copy = false;
  char fan_rsn_copy[48] = "";
  char light_rsn_copy[48] = "";

  if (xStateMutex != NULL && xSemaphoreTake(xStateMutex, portMAX_DELAY) == pdTRUE) {
    strncpy(mode_copy, glob_room_mode, sizeof(mode_copy) - 1);
    fan_copy = fan_state;
    light_copy = light_state;
    strncpy(fan_rsn_copy, fan_reason, sizeof(fan_rsn_copy) - 1);
    strncpy(light_rsn_copy, light_reason, sizeof(light_rsn_copy) - 1);
    xSemaphoreGive(xStateMutex);
  }

  JsonDocument doc;
  doc["temperature"]  = glob_temp;
  doc["humidity"]     = glob_hum;
  doc["light_lux"]    = glob_light;
  doc["door_open"]    = glob_door_open;
  doc["room_mode"]    = mode_copy;
  doc["fan"]          = fan_copy;
  doc["fan_reason"]   = fan_rsn_copy;
  doc["light"]        = light_copy;
  doc["light_reason"] = light_rsn_copy;

  char buffer[384];
  serializeJson(doc, buffer);
  mqttClient.publish("v1/devices/me/telemetry", buffer);
}

static void mqtt_publish_trace_events() {
  if (!mqttClient.connected() || xTraceQueue == NULL) return;

  TraceEvent ev;
  int count = 0;
  while (count < 3 && xQueueReceive(xTraceQueue, &ev, 0) == pdTRUE) {
    JsonDocument doc;
    doc["event"]        = ev.type;
    doc["event_cmd"]    = ev.command_id;
    doc["event_target"] = ev.target;
    doc["event_reason"] = ev.reason;
    doc["event_src"]    = ev.src;

    char buffer[256];
    serializeJson(doc, buffer);
    mqttClient.publish("v1/devices/me/telemetry", buffer);
    count++;
  }
}

void mqtt_loop() {
  wifi_connected = (WiFi.status() == WL_CONNECTED);

  switch (current_fsm_state) {
    case STATE_BOOT:
      if (wifi_connected) {
        current_fsm_state = STATE_OFFLINE_FALLBACK; // Proceed to MQTT connect
      }
      break;

    case STATE_ONLINE:
      if (!wifi_connected || !mqttClient.connected()) {
        cloud_connected = false;
        failCount = 0;
        current_fsm_state = STATE_OFFLINE_FALLBACK;
        Serial.println("[FSM] ONLINE -> OFFLINE_FALLBACK");

        if (xTraceQueue != NULL) {
          TraceEvent ev = {"CLOUD_DISCONNECTED", "", "SYSTEM", "MQTT_LOST", -1};
          xQueueSend(xTraceQueue, &ev, 0);
        }
        break;
      }
      mqttClient.loop();
      mqtt_publish_trace_events();
      if (millis() - lastTelemetrySend >= 5000) {
        lastTelemetrySend = millis();
        mqtt_publish_telemetry();
      }
      break;

    case STATE_OFFLINE_FALLBACK:
      cloud_connected = false;
      if (wifi_connected && millis() - lastReconnectAttempt >= 5000) {
        lastReconnectAttempt = millis();
        if (mqttClient.connect("ESP32S3_NodeB", MQTT_TOKEN, NULL)) {
          failCount = 0;
          mqttClient.subscribe("v1/devices/me/rpc/request/+");
          current_fsm_state = STATE_RECONCILING;
          Serial.println("[FSM] OFFLINE_FALLBACK -> RECONCILING");
        } else {
          failCount++;
          if (failCount == 3) {
            Serial.println("[FSM] Cloud unreachable -> Running local rules");
          }
        }
      }
      break;

    case STATE_RECONCILING:
      // Sync actual state & remaining override durations before resuming online mode
      mqtt_publish_telemetry();
      {
        JsonDocument doc;
        doc["event"]               = "STATE_RECONCILED";
        doc["event_target"]        = "SYSTEM";
        doc["event_reason"]        = "RECONNECTED";
        doc["fan_man_rem_ms"]      = priority_get_remaining_ms(0, SRC_MANUAL);
        doc["light_man_rem_ms"]    = priority_get_remaining_ms(1, SRC_MANUAL);
        doc["fan_sched_rem_ms"]    = priority_get_remaining_ms(0, SRC_SCHEDULE);
        doc["light_sched_rem_ms"]  = priority_get_remaining_ms(1, SRC_SCHEDULE);

        char buffer[256];
        serializeJson(doc, buffer);
        mqttClient.publish("v1/devices/me/telemetry", buffer);
      }
      cloud_connected = true;
      current_fsm_state = STATE_ONLINE;
      Serial.println("[FSM] RECONCILING -> ONLINE");
      break;
  }
}