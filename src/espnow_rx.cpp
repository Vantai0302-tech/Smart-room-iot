#include "espnow_rx.h"
#include <esp_now.h>
#include <esp_idf_version.h>
#include <WiFi.h>

static volatile unsigned long last_rx_ms = 0;
static bool stale_reported = false;

#if ESP_IDF_VERSION >= ESP_IDF_VERSION_VAL(5, 0, 0)
static void on_espnow_recv(const esp_now_recv_info_t* info, const uint8_t* data, int len) {
#else
static void on_espnow_recv(const uint8_t* mac, const uint8_t* data, int len) {
#endif
  if (len != sizeof(SensorPacket)) return;

  SensorPacket pkt;
  memcpy(&pkt, data, sizeof(SensorPacket));
  if (pkt.ver != 1) return;

  glob_temp      = pkt.temp;
  glob_hum       = pkt.hum;
  glob_light     = pkt.lux;
  glob_door_open = (pkt.door != 0);

  last_rx_ms   = millis();
  sensor_stale = false;
}

void espnow_rx_init() {
  if (esp_now_init() != ESP_OK) {
    Serial.println("[ESPNOW] Init failed!");
    return;
  }
  esp_now_register_recv_cb(on_espnow_recv);
  last_rx_ms = millis();
  Serial.println("[ESPNOW] Receiver ready");
}

void espnow_check_stale() {
  if (SIM_MODE) {
    sensor_stale = false;
    return;
  }

  if (millis() - last_rx_ms > 30000) {
    sensor_stale = true;
    if (!stale_reported && xTraceQueue != NULL) {
      stale_reported = true;
      TraceEvent ev = {"SENSOR_STALE", "", "SYSTEM", "NODE_A_TIMEOUT", -1};
      xQueueSend(xTraceQueue, &ev, 0);
      Serial.println("[TRACE] SENSOR_STALE | Node A timeout > 30s");
    }
  } else {
    stale_reported = false;
  }
}