
#include <Arduino.h>
#include "hw_sensors.h"
#include "network_transport.h"
#include "espnow_tx.h"

// Du lieu cam bien that tu Node A
static void on_sample(const sensor_data_t *s) {
    network_publish_telemetry(s);
    espnow_tx_send(s);

    Serial.printf(
        "[NODE A] T=%.1f C | H=%.1f %% | LUX=%.1f | DOOR=%s | VALID=%d\n",
        s->temperature_c,
        s->humidity_pct,
        s->light_lux,
        s->door_open ? "OPEN" : "CLOSED",
        (int)s->sensor_valid
    );
}

static void on_button() {
    Serial.println("[NODE A] Button pressed");
}

// Tam thoi Node A chi gui telemetry.
// Lenh dieu khien quat se duoc Node B xu ly.
static void on_command(const net_command_t *cmd) {
    Serial.printf(
        "[NODE A] Command received: %s %s\n",
        cmd->target,
        cmd->action
    );
}

void setup() {
    Serial.begin(115200);
    delay(1000);

    Serial.println("=== SMART ROOM NODE A ===");

    // Khoi dong Wi-Fi va MQTT
    network_transport_start(on_command);

    // Khoi dong SHT20, BH1750, MC-38
    sensor_hw_start(on_sample, on_button);

    Serial.println("[NODE A] Sensors started");
}

void loop() {
    delay(1000);
}
