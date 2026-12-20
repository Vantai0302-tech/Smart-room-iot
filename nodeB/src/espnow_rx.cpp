#include "espnow_rx.h"
#include "espnow_packet_v2.h"
#include "global.h"
#include <Arduino.h>
#include <WiFi.h>
#include <esp_now.h>
#include <esp_idf_version.h>
#include <string.h>

// Wi-Fi callback is time-sensitive; only copy the packet to a queue there.
static QueueHandle_t s_packet_queue = nullptr;
static bool s_ready = false;
static uint32_t s_received = 0;

#if ESP_IDF_VERSION >= ESP_IDF_VERSION_VAL(5, 0, 0)
static void on_espnow_recv(const esp_now_recv_info_t *info,
                           const uint8_t *data, int len) {
    (void)info;
#else
static void on_espnow_recv(const uint8_t *mac,
                           const uint8_t *data, int len) {
    (void)mac;
#endif
    if (len != (int)sizeof(EspNowSensorPacketV2) || !s_packet_queue) return;
    EspNowSensorPacketV2 pkt;
    memcpy(&pkt, data, sizeof(pkt));
    if (pkt.ver != 2 || pkt.valid > 1 || pkt.door > 1) return;
    xQueueSend(s_packet_queue, &pkt, 0); // No blocking in Wi-Fi callback.
}

bool espnow_rx_init() {
    if (s_ready) return true;
    if (WiFi.status() != WL_CONNECTED) return false;
    if (!xSensorQueue) {
        Serial.println("[ESPNOW RX] xSensorQueue not ready");
        return false;
    }
    if (!s_packet_queue) s_packet_queue = xQueueCreate(8, sizeof(EspNowSensorPacketV2));
    if (!s_packet_queue) {
        Serial.println("[ESPNOW RX] Cannot create packet queue");
        return false;
    }
    esp_err_t e = esp_now_init();
    if (e != ESP_OK) {
        Serial.printf("[ESPNOW RX] esp_now_init failed: %d\n", (int)e);
        return false;
    }
    e = esp_now_register_recv_cb(on_espnow_recv);
    if (e != ESP_OK) {
        Serial.printf("[ESPNOW RX] register_recv_cb failed: %d\n", (int)e);
        esp_now_deinit();
        return false;
    }
    s_ready = true;
    Serial.printf("[ESPNOW RX] Ready | Node B MAC=%s | channel=%d\n",
                  WiFi.macAddress().c_str(), WiFi.channel());
    return true;
}

void espnow_rx_poll() {
    if (!s_ready || !s_packet_queue || !xSensorQueue) return;
    EspNowSensorPacketV2 pkt;
    int drained = 0;
    while (drained++ < 8 && xQueueReceive(s_packet_queue, &pkt, 0) == pdTRUE) {
        SensorUpdate update = {};
        update.temperature_c = pkt.temp;
        update.humidity_pct = pkt.hum;
        update.light_lux = pkt.lux;
        update.door_open = (pkt.door != 0);
        update.valid = (pkt.valid != 0);
        xQueueOverwrite(xSensorQueue, &update);
        ++s_received;
        Serial.printf("[ESPNOW RX] seq=%lu valid=%u T=%.1f H=%.1f lux=%d total=%lu\n",
                      (unsigned long)pkt.seq, (unsigned)pkt.valid,
                      pkt.temp, pkt.hum, (int)pkt.lux,
                      (unsigned long)s_received);
    }
}
