#include "espnow_tx.h"
#include "espnow_packet_v2.h"
#include <Arduino.h>
#include <WiFi.h>
#include <esp_now.h>
#include <esp_wifi.h>
#include <string.h>
#include <stdio.h>

// IMPORTANT: Replace with the actual Node B STA MAC printed by its firmware.
static constexpr char NODE_B_STA_MAC[] = "A4:CB:8F:F1:10:38";

static bool s_ready = false;
static uint8_t s_peer[6] = {};
static uint32_t s_seq = 0;

static bool parse_mac(const char *value, uint8_t out[6]) {
    unsigned int b[6] = {};
    if (sscanf(value, "%2x:%2x:%2x:%2x:%2x:%2x",
               &b[0], &b[1], &b[2], &b[3], &b[4], &b[5]) != 6) {
        return false;
    }
    for (int i = 0; i < 6; ++i) out[i] = static_cast<uint8_t>(b[i]);
    return true;
}

bool espnow_tx_init() {
    if (s_ready) return true;
    if (WiFi.status() != WL_CONNECTED) return false;
    if (!parse_mac(NODE_B_STA_MAC, s_peer)) {
        Serial.println("[ESPNOW TX] Configure NODE_B_STA_MAC first!");
        return false;
    }
    esp_err_t result = esp_now_init();
    if (result != ESP_OK) {
        Serial.printf("[ESPNOW TX] esp_now_init failed: %d\n", (int)result);
        return false;
    }
    esp_now_peer_info_t peer = {};
    memcpy(peer.peer_addr, s_peer, sizeof(s_peer));
    peer.channel = 0;            // Wi-Fi STA's current channel
    peer.ifidx = WIFI_IF_STA;
    peer.encrypt = false;       // Demo only; no application-layer secrecy
    result = esp_now_add_peer(&peer);
    if (result != ESP_OK && result != ESP_ERR_ESPNOW_EXIST) {
        Serial.printf("[ESPNOW TX] esp_now_add_peer failed: %d\n", (int)result);
        esp_now_deinit();
        return false;
    }
    s_ready = true;
    Serial.printf("[ESPNOW TX] Ready | STA MAC=%s | channel=%d | peer=%s\n",
                  WiFi.macAddress().c_str(), WiFi.channel(), NODE_B_STA_MAC);
    return true;
}

void espnow_tx_send(const sensor_data_t *sample) {
    if (!s_ready || !sample || WiFi.status() != WL_CONNECTED) return;

    // Keep 17-byte packet layout compatible with the Node B receiver.
    float lux = sample->light_lux;
    if (!(lux >= 0.0f)) lux = 0.0f;
    if (lux > 32767.0f) lux = 32767.0f;

    EspNowSensorPacketV2 pkt = {};
    pkt.ver = 2;
    pkt.temp = sample->temperature_c;
    pkt.hum = sample->humidity_pct;
    pkt.lux = static_cast<int16_t>(lux + 0.5f);
    pkt.door = sample->door_open ? 1 : 0;
    pkt.seq = ++s_seq;
    pkt.valid = sample->sensor_valid ? 1 : 0;

    // ESP_OK means accepted by Wi-Fi stack, NOT confirmed at receiver.
    esp_err_t e = esp_now_send(s_peer,
                               reinterpret_cast<const uint8_t*>(&pkt),
                               sizeof(pkt));
    Serial.printf("[ESPNOW TX] seq=%lu valid=%u T=%.1f H=%.1f lux=%d queue=%s\n",
                  (unsigned long)pkt.seq, (unsigned)pkt.valid,
                  pkt.temp, pkt.hum, (int)pkt.lux,
                  e == ESP_OK ? "OK" : "FAIL");
}
