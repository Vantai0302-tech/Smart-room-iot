#pragma once
#include <stdint.h>

// The SAME file must be present in both Node A and Node B.
struct __attribute__((packed)) EspNowSensorPacketV2 {
    uint8_t ver;          // Always 2
    float temp;           // Celsius
    float hum;            // Relative humidity %
    int16_t lux;          // Lux, clamped to 0..32767
    uint8_t door;         // 0=closed, 1=open
    uint32_t seq;         // Monotonic during each Node A boot
    uint8_t valid;        // 0=invalid, 1=valid
};
static_assert(sizeof(EspNowSensorPacketV2) == 17, "ESP-NOW packet must be 17 bytes");
