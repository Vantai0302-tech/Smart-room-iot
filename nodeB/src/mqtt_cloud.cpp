#include "mqtt_cloud.h"
#include "priority_engine.h"
#include "secrets.h"
#include <WiFi.h>
#include <PubSubClient.h>
#include <ArduinoJson.h>
#include <string.h>

// Node B owns control only; Node A keeps smartroom/nodeA/telemetry.
static constexpr char BASE[] = "smartroom/nodeB";
static constexpr char TOPIC_CMD[] = "smartroom/nodeB/cmd";
static constexpr char TOPIC_ACK[] = "smartroom/nodeB/ack";
static constexpr char TOPIC_TRACE[] = "smartroom/nodeB/trace";
static constexpr char TOPIC_STATE[] = "smartroom/nodeB/state";
static constexpr char TOPIC_STATUS[] = "smartroom/nodeB/status";
static constexpr char TOPIC_NODEA_TELEMETRY[] = "smartroom/nodeA/telemetry";
static constexpr char CLIENT_ID[] = "smartroom-nodeB-control";

static WiFiClient espClient;
static PubSubClient mqttClient(espClient);
static uint32_t lastReconnectAttempt = 0;
static uint32_t lastTelemetrySend = 0;
static uint32_t lastWiFiLog = 0;
uint32_t stateVersion = 0;
static int failCount = 0;

struct RpcOutcome {
  char command_id[32];
  char status[16];
  char reason_code[32];
  uint32_t ready_at;
};

static RpcOutcome pending[16];
static size_t pendingCount = 0;

static void enqueueOutcome(const char *id, const char *status, const char *reason) {
  if (pendingCount >= 16) {
    Serial.println("[ACK ERROR] Pending results full");
    return;
  }
  RpcOutcome &r = pending[pendingCount++];
  memset(&r, 0, sizeof(r));
  strlcpy(r.command_id, id ? id : "", sizeof(r.command_id));
  strlcpy(r.status, status, sizeof(r.status));
  strlcpy(r.reason_code, reason, sizeof(r.reason_code));
  // PriorityTask invokes priority_update() after emitting the trace event.
  // Wait at least 200ms (>100ms task period) before sampling actual state.
  r.ready_at = millis() + 200;
}

static void snapshot(JsonDocument& doc) {
  bool fan = false;
  bool light = false;
  char mode[16] = "";
  char fanReason[48] = "";
  char lightReason[48] = "";
  uint32_t version = 0;
  if (xStateMutex && xSemaphoreTake(xStateMutex, pdMS_TO_TICKS(50)) == pdTRUE) {
    fan = fan_state;
    light = light_state;
    strlcpy(mode, glob_room_mode, sizeof(mode));
    strlcpy(fanReason, fan_reason, sizeof(fanReason));
    strlcpy(lightReason, light_reason, sizeof(lightReason));
    version = stateVersion;
    xSemaphoreGive(xStateMutex);
  }
  JsonObject state = doc["actual_state"].to<JsonObject>();
  state["fan"] = fan;
  state["light"] = light;
  doc["mode"] = mode;
  doc["state_version"] = version;
  doc["override_remaining_ms"] = 0;
  doc["fan_reason"] = fanReason;
  doc["light_reason"] = lightReason;
}

static bool publishJson(const char *topic, JsonDocument& doc, bool retained = false) {
  char out[512];
  size_t n = serializeJson(doc, out, sizeof(out));
  if (n == 0 || n >= sizeof(out)) {
    Serial.printf("[MQTT] JSON too large: %s\n", topic);
    return false;
  }
  bool ok = mqttClient.publish(topic, out, retained);
  if (!ok) Serial.printf("[MQTT] Publish failed: %s\n", topic);
  return ok;
}

static void publishState() {
  if (!mqttClient.connected()) return;
  JsonDocument doc;
  snapshot(doc);
  publishJson(TOPIC_STATE, doc, true);
}

static void publishAck(const RpcOutcome& result) {
  if (!mqttClient.connected()) return;
  JsonDocument doc;
  doc["command_id"] = result.command_id;
  doc["status"] = result.status;
  doc["reason_code"] = result.reason_code;
  snapshot(doc);
  if (publishJson(TOPIC_ACK, doc))
    Serial.printf("[ACK TX] id=%s status=%s reason=%s\n",
                  result.command_id, result.status, result.reason_code);
  publishState();
}

static void queueRejection(const char *id, const char *reason) {
  enqueueOutcome(id, "REJECTED", reason);
}

static void mqtt_callback(char* topic, byte* payload, unsigned int length) {

  // NODE A TELEMETRY
  
  if (strcmp(topic, TOPIC_NODEA_TELEMETRY) == 0) {

    JsonDocument sensor;

    if (deserializeJson(sensor, payload, length)) {
      Serial.println("[NODEA] Invalid JSON");
      return;
    }

    const char* device = sensor["device_id"] | "";

    if (strcmp(device, "nodeA") != 0) {
      return;
    }

    // Kiem tra cac truong bat buoc
    if (sensor["temperature_c"].isNull() ||
        sensor["humidity_pct"].isNull() ||
        sensor["light_lux"].isNull() ||
        sensor["door_open"].isNull() ||
        sensor["sensor_valid"].isNull()) {
      Serial.println("[NODEA] Missing fields");
      return;
    }

    float temp = sensor["temperature_c"].as<float>();
    float hum = sensor["humidity_pct"].as<float>();
    float lux = sensor["light_lux"].as<float>();

    bool door = sensor["door_open"].as<bool>();
    bool valid = sensor["sensor_valid"].as<bool>();

    if (temp < -40.0f || temp > 85.0f ||
    hum < 0.0f || hum > 100.0f ||
    lux < 0.0f || lux > 200000.0f) {

    Serial.println("[NODEA] Sensor values out of range");
    return;
}

// Transfer telemetry to PriorityTask
  SensorUpdate update = {};

  update.temperature_c = temp;
  update.humidity_pct = hum;
  update.light_lux = static_cast<int>(lux + 0.5f);
  update.door_open = door;
  update.valid = valid;

  if (xSensorQueue != nullptr) {
    xQueueOverwrite(xSensorQueue, &update);
  }

    static uint32_t lastLog = 0;
    uint32_t now = millis();

    if (lastLog == 0 || now - lastLog >= 5000) {
      lastLog = now;

      Serial.printf(
        "[NODEA RX] T=%.1f H=%.1f LUX=%.1f DOOR=%d VALID=%d\n",
        temp, hum, lux, door, valid
      );
    }

    return;
  }

  // ==========================================
  // NODE B CONTROL (CODE CU)
  // ==========================================
  if (strcmp(topic, TOPIC_CMD) != 0) return;

  JsonDocument doc;
  if (deserializeJson(doc, payload, length)) {
    Serial.println("[CMD] Bad JSON");
    return; // No command_id to correlate reliably.
  }

  const char *id = doc["command_id"] | "";
  const char *target = doc["target"] | "";
  const char *action = doc["action"] | "";
  const char *source = doc["source"] | "cloud";
  const uint64_t expiresAt = doc["expires_at_ms"] | (uint64_t)0;

  if (!*id || strlen(id) >= 32) {
    Serial.println("[CMD] Invalid command_id");
    return;
  }
  Serial.printf("[COMMAND RX] id=%s target=%s action=%s\n", id, target, action);

  bool validTarget =
    strcmp(target, "fan") == 0 ||
    strcmp(target, "light") == 0;

  bool validAction =
    strcmp(action, "ON") == 0 ||
    strcmp(action, "OFF") == 0 ||
    strcmp(action, "RELEASE") == 0;

  if (!validTarget || !validAction) {
    queueRejection(id, "INVALID_COMMAND");
    return;
  }
  if (strcmp(source, "cloud") != 0 && strcmp(source, "web") != 0 && strcmp(source, "gateway") != 0) {
    queueRejection(id, "BAD_SOURCE");
    return;
  }
  // TTL is enforced by Gateway; device rejects only if wall clock is valid.
  // No SNTP setup in original Node B firmware, so do not pretend this check is enforced here.
  (void)expiresAt;

  Command cmd = {};

  strlcpy(
    cmd.command_id,
    id,
    sizeof(cmd.command_id)
  );

  strlcpy(
    cmd.target,
    strcmp(target, "fan") == 0 ? "FAN" : "LIGHT",
    sizeof(cmd.target)
  );


  cmd.source = SRC_MANUAL;

  if (strcmp(action, "RELEASE") == 0) {

    // Remove the active MANUAL override
    cmd.release = true;
    cmd.action = false;
    cmd.duration_ms = 0;

    Serial.printf(
        "[CMD] Release MANUAL for %s\n",
        cmd.target
    );

  } else {

    // Existing ON / OFF command
    cmd.release = false;
    cmd.action = strcmp(action, "ON") == 0;
    cmd.duration_ms =
        doc["duration_ms"] | (unsigned long)0;
  }

  cmd.age_ms = 0;

  if (!xCommandQueue || xQueueSend(xCommandQueue, &cmd, 0) != pdTRUE) {
    queueRejection(id, "QUEUE_FULL");
    return;
  }
  Serial.printf("[CMD QUEUED] %s\n", id);
}

static void onWiFiEvent(WiFiEvent_t event, WiFiEventInfo_t info) {
    if (event == ARDUINO_EVENT_WIFI_STA_DISCONNECTED) {
        Serial.printf("[WIFI ERROR] Disconnect reason=%u\n",
                      info.wifi_sta_disconnected.reason);
    }

    if (event == ARDUINO_EVENT_WIFI_STA_GOT_IP) {
        Serial.printf("[WIFI OK] IP=%s\n",
                      WiFi.localIP().toString().c_str());
    }
}

void mqtt_init() {
    // Đăng ký theo dõi Wi-Fi trước khi kết nối
    WiFi.onEvent(onWiFiEvent);

    // Khởi tạo Wi-Fi Station
    WiFi.mode(WIFI_STA);
    WiFi.setAutoReconnect(true);
    WiFi.begin(WIFI_SSID, WIFI_PASSWORD);

    // Giữ nguyên cấu hình MQTT hiện tại
    mqttClient.setServer(MQTT_HOST, MQTT_PORT);
    mqttClient.setCallback(mqtt_callback);
    mqttClient.setBufferSize(768);
    mqttClient.setSocketTimeout(3);
    mqttClient.setKeepAlive(30);

    Serial.printf(
        "[NET] WiFi SSID=%s MQTT=%s:%d\n",
        WIFI_SSID,
        MQTT_HOST,
        MQTT_PORT
    );
}

void mqtt_publish_telemetry() {
  // Node A is the sole source of sensor telemetry in Gateway's Node A topic.
  // Publish Node B status/state independently to avoid invalid telemetry schema.
  publishState();
}


static bool publishTraceEvent(const TraceEvent& ev) {
    JsonDocument doc;

    doc["device_id"] = "nodeB";
    doc["trace_event"] = ev.type;
    doc["trace_reason"] = ev.reason;
    doc["trace_command_id"] = ev.command_id;
    doc["trace_target"] = ev.target;
    doc["trace_source"] = ev.src;

    // Gateway sẽ bổ sung UTC timestamp.
    return publishJson(TOPIC_TRACE, doc, false);
}


static void processTraceEvents() {
  if (!xTraceQueue || !mqttClient.connected()) return;
  TraceEvent ev;
  while (xQueueReceive(xTraceQueue, &ev, 0) == pdTRUE) {
    Serial.printf("[TRACE EVENT] %s id=%s reason=%s\n", ev.type, ev.command_id, ev.reason);
    
    bool published = publishTraceEvent(ev);

    Serial.printf(
      "[TRACE MQTT] event=%s result=%s\n",
       ev.type,
      published ? "OK" : "FAILED"
    );

if (!*ev.command_id) continue;

    if (!*ev.command_id) continue;
    if (strcmp(ev.type, "COMMAND_ACCEPTED") == 0) {
      enqueueOutcome(ev.command_id, "APPLIED", "OK");
    } else if (strcmp(ev.type, "COMMAND_REJECTED") == 0 ||
               strcmp(ev.type, "COMMAND_CONFLICT") == 0) {
      enqueueOutcome(ev.command_id, "REJECTED", ev.reason);
    } else if (strcmp(ev.type, "OVERRIDE_RELEASED") == 0) {
      enqueueOutcome(ev.command_id, "APPLIED", "OK");
    }
  }
}

static void flushOutcomes() {
  const uint32_t now = millis();
  size_t i = 0;
  while (i < pendingCount) {
    if ((int32_t)(now - pending[i].ready_at) >= 0) {
      publishAck(pending[i]);
      pending[i] = pending[--pendingCount];
    } else {
      ++i;
    }
  }
}

void mqtt_loop() {
  wifi_connected = WiFi.status() == WL_CONNECTED;
  if (!wifi_connected && millis() - lastWiFiLog > 5000) {
    lastWiFiLog = millis();
    Serial.printf("[WiFi] disconnected status=%d\n", WiFi.status());
  }

  switch (current_fsm_state) {
    case STATE_BOOT:
      if (wifi_connected) {
        Serial.printf("[WiFi] Connected IP=%s\n", WiFi.localIP().toString().c_str());

        Serial.printf(
        "[ESPNOW] Node B STA MAC=%s | Channel=%d\n",
        WiFi.macAddress().c_str(),
        WiFi.channel()
    );
        current_fsm_state = STATE_OFFLINE_FALLBACK;
      }
      break;
    case STATE_ONLINE:
      if (!wifi_connected || !mqttClient.connected()) {
        cloud_connected = false;
        pendingCount = 0; // Discard ACKs that can no longer be correlated reliably.
        current_fsm_state = STATE_OFFLINE_FALLBACK;
        Serial.println("[FSM] ONLINE -> OFFLINE_FALLBACK");
        break;
      }
      mqttClient.loop();
      processTraceEvents();
      flushOutcomes();
      if (millis() - lastTelemetrySend >= 5000) {
        lastTelemetrySend = millis();
        mqtt_publish_telemetry();
      }
      break;
    case STATE_OFFLINE_FALLBACK:
    cloud_connected = false;

    if (wifi_connected && millis() - lastReconnectAttempt >= 3000) {
        lastReconnectAttempt = millis();

        // ===== KIEM TRA TCP DEN MQTT BROKER =====
        WiFiClient tcpTest;

        Serial.printf("[TCP TEST] Node IP=%s\n",
                      WiFi.localIP().toString().c_str());

        Serial.printf("[TCP TEST] Broker=%s:%d\n",
                      MQTT_HOST, MQTT_PORT);

        bool tcpOK = tcpTest.connect(MQTT_HOST, MQTT_PORT, 3000);

        Serial.printf("[TCP TEST] %s\n",
                      tcpOK ? "SUCCESS" : "FAILED");

        tcpTest.stop();
        // ===== KET THUC TCP TEST =====

        if (mqttClient.connect(CLIENT_ID, MQTT_USER, MQTT_PASSWORD,
                               TOPIC_STATUS, 1, true, "offline", true)) {
          failCount = 0;
          mqttClient.subscribe(TOPIC_CMD, 1);
          bool nodeASubscribed =
                mqttClient.subscribe(TOPIC_NODEA_TELEMETRY, 1);
                Serial.printf("[MQTT] Node A telemetry subscribe: %s\n",
                  nodeASubscribed ? "OK" : "FAILED");
                  mqttClient.publish(TOPIC_STATUS, "online", true);
                  current_fsm_state = STATE_RECONCILING;
          Serial.printf("[MQTT] Connected, subscribed %s\n", TOPIC_CMD);
        } else {
          ++failCount;
          Serial.printf("[MQTT] Connection failed rc=%d\n", mqttClient.state());
        }
      }
      break;
    case STATE_RECONCILING:
      publishState();
      cloud_connected = true;
      current_fsm_state = STATE_ONLINE;
      Serial.println("[FSM] RECONCILING -> ONLINE");
      break;
  }
}
