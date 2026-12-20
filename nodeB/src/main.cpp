#include <Arduino.h>
#include "global.h"
#include "priority_engine.h"
#include "mqtt_cloud.h"
#include "espnow_rx.h"
#include <WiFi.h>


QueueHandle_t xSensorQueue = nullptr;
// Serial command parser for local conflict testing
// Format: <CMD> (e.g., TEMP=33 | MAN_OFF | MAN_ON | MAN_REL | MODE=SLEEP)
static void handle_serial_test() {
  if (!Serial.available()) return;
  String input = Serial.readStringUntil('\n');
  input.trim();

#if SIM_MODE
  if (input.startsWith("TEMP=")) {
    glob_temp = input.substring(5).toFloat();
    Serial.printf("[TEST] glob_temp set to %.1f C\n", glob_temp);
  }
  else if (input.startsWith("LUX=")) {
    glob_light = input.substring(4).toInt();
    Serial.printf("[TEST] glob_light set to %d\n", glob_light);
  }
  else
#endif
  if (input.startsWith("MODE=")) {
    char mode_buf[16];
    input.substring(5).toCharArray(mode_buf, sizeof(mode_buf));
    if (xStateMutex != NULL && xSemaphoreTake(xStateMutex, portMAX_DELAY) == pdTRUE) {
      strncpy(glob_room_mode, mode_buf, sizeof(glob_room_mode) - 1);
      glob_room_mode[sizeof(glob_room_mode) - 1] = '\0';
      xSemaphoreGive(xStateMutex);
    }
    Serial.printf("[TEST] room_mode set to %s\n", mode_buf);
  }
  else if (input == "MAN_OFF") {
    Command c = {};
    snprintf(c.command_id, sizeof(c.command_id), "cmd_man_off_%lu", millis());
    strcpy(c.target, "FAN");
    c.source = SRC_MANUAL;
    c.action = false;
    c.duration_ms = 15000;
    xQueueSend(xCommandQueue, &c, 0);
  }
  else if (input == "MAN_ON") {
    Command c = {};
    snprintf(c.command_id, sizeof(c.command_id), "cmd_man_on_%lu", millis());
    strcpy(c.target, "FAN");
    c.source = SRC_MANUAL;
    c.action = true;
    c.duration_ms = 15000;
    xQueueSend(xCommandQueue, &c, 0);
  }
  else if (input == "MAN_REL") {
    Command c = {};
    snprintf(c.command_id, sizeof(c.command_id), "cmd_rel_%lu", millis());
    strcpy(c.target, "FAN");
    c.source = SRC_MANUAL;
    c.release = true;
    xQueueSend(xCommandQueue, &c, 0);
  }
}

// Core 0: Network, MQTT & Cloud FSM
void task_mqtt_cloud(void* pvParameters) {
    mqtt_init();

    bool espnow_started = false;

    for (;;) {
        if (!espnow_started &&
            WiFi.status() == WL_CONNECTED) {
            espnow_started = espnow_rx_init();
        }

        espnow_rx_poll();
        mqtt_loop();

        vTaskDelay(pdMS_TO_TICKS(10));
    }
}

// Core 1: Deterministic Priority Engine (100ms cycle)
void task_priority_engine(void* pvParameters) {
  Command cmd;
  SensorUpdate sensor;

  uint32_t lastValidSensorMs = 0;
  const uint32_t SENSOR_TIMEOUT_MS = 5000;

  for (;;) {
    if (xSensorQueue != nullptr &&
        xQueueReceive(xSensorQueue, &sensor, 0) == pdTRUE) {

      if (sensor.valid) {

        glob_temp = sensor.temperature_c;
        glob_hum = sensor.humidity_pct;
        glob_light = sensor.light_lux;
        glob_door_open = sensor.door_open;

        lastValidSensorMs = millis();
        sensor_stale = false;

      } else {

        sensor_stale = true;
        Serial.println("[SENSOR] Node A reports invalid data");
      }
    }

    // 2. Detect missing Node A telemetry
    if (lastValidSensorMs == 0 ||
        (uint32_t)(millis() - lastValidSensorMs) >
            SENSOR_TIMEOUT_MS) {

      if (!sensor_stale) {
        Serial.println("[SENSOR] Node A telemetry timeout");
      }

      sensor_stale = true;
    }

    // 3. Process commands from N06 / CoreIOT
    while (xQueueReceive(xCommandQueue, &cmd, 0) == pdTRUE) {
      priority_process_command(cmd);
    }

    // 4. Apply priority-based control
    priority_update();

    // 5. Serial test commands
    handle_serial_test();

    vTaskDelay(pdMS_TO_TICKS(100));
  }
}

void setup() {
  Serial.begin(115200);
  delay(1000);

  // Create FreeRTOS synchronization primitives & queues
  xStateMutex   = xSemaphoreCreateMutex();
  xCommandQueue = xQueueCreate(16, sizeof(Command));
  xTraceQueue   = xQueueCreate(16, sizeof(TraceEvent));

  xSensorQueue = xQueueCreate(1, sizeof(SensorUpdate));

  if (xSensorQueue == nullptr) {
    Serial.println("[ERROR] Cannot create Sensor Queue");
    return;
  }

  sensor_stale = true;

  priority_init();
  // Pin tasks to ESP32-S3 dual cores
  xTaskCreatePinnedToCore(task_priority_engine, "PriorityTask", 4096, NULL, 2, NULL, 1);
  xTaskCreatePinnedToCore(task_mqtt_cloud,      "MqttTask",     8192, NULL, 1, NULL, 0);

  Serial.println("=== Node B Ready | Type: TEMP=33, MAN_OFF, MAN_ON, MAN_REL, MODE=AWAY ===");
}

void loop() {
  vTaskDelay(pdMS_TO_TICKS(1000));
}