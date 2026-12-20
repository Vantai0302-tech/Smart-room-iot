
/*
 * Node A - WiFi + MQTT Transport
 * ESP32-S3 / Arduino / FreeRTOS / PubSubClient
 *
 * MQTT operations run in one task: NetTask.
 * Other tasks communicate through FreeRTOS Queue.
 *
 * Added diagnostics:
 * 1. Print configured MQTT host and port.
 * 2. Print ESP32 WiFi IP.
 * 3. Test TCP connection to Mosquitto.
 * 4. Print MQTT connection status and errors.
 */

#include <Arduino.h>
#include <WiFi.h>
#include <PubSubClient.h>
#include <Preferences.h>
#include "espnow_tx.h"
#include "secrets.h"
#include "network_transport.h"

// =============================================
// MQTT PUBLISH QUEUE
// =============================================

struct Pub {
    char topic[64];
    char payload[384];
    bool retain;
};

static QueueHandle_t pubq;

static WiFiClient wifi;
static PubSubClient mqtt(wifi);

static net_command_cb_t cmd_cb;

static uint32_t seq_base;
static uint32_t seq_n;

static char t_telemetry[64];
static char t_state[64];
static char t_ack[64];
static char t_cmd[64];
static char t_status[64];

// =============================================
// QUEUE PUBLISH
// =============================================

static void enqueue(
    const char *topic,
    const char *payload,
    bool retain
) {
    if (!pubq) return;

    Pub p = {};

    strlcpy(p.topic, topic, sizeof(p.topic));
    strlcpy(p.payload, payload, sizeof(p.payload));

    p.retain = retain;

    if (xQueueSend(pubq, &p, 0) != pdTRUE) {
        Serial.println("[QUEUE] Publish queue full");
    }
}

// =============================================
// TELEMETRY
// =============================================

void network_publish_telemetry(
    const sensor_data_t *s
) {
    char buf[256];

    if (net_encode_telemetry(
            s,
            DEVICE_ID,
            seq_base + (++seq_n),
            buf,
            sizeof(buf)
        ) > 0) {

        enqueue(t_telemetry, buf, false);
    }
}

// =============================================
// COMMAND RESULT / ACK
// =============================================

void network_publish_result(
    const net_result_t *r
) {
    char buf[384];

    if (net_encode_result(
            r,
            buf,
            sizeof(buf)
        ) > 0) {

        enqueue(t_ack, buf, false);
    }
}

// =============================================
// ACTUAL DEVICE STATE
// =============================================

void network_publish_state(
    const net_result_t *r
) {
    char buf[384];

    if (net_encode_result(
            r,
            buf,
            sizeof(buf)
        ) > 0) {

        enqueue(t_state, buf, true);
    }
}

// =============================================
// MQTT COMMAND CALLBACK
// =============================================

static void on_message(
    char *topic,
    uint8_t *payload,
    unsigned int len
) {
    net_command_t c = {};

    net_parse_t p = net_parse_command(
        (const char *)payload,
        len,
        &c
    );

    if (p == NET_PARSE_OK) {
        Serial.printf(
            "[MQTT RX] Command received: %s\n",
            c.command_id
        );

        if (cmd_cb) {
            cmd_cb(&c);
        }

        return;
    }

    // Invalid command -> NACK
    net_result_t r = {};

    strlcpy(
        r.command_id,
        c.command_id,
        sizeof(r.command_id)
    );

    strcpy(r.status, "REJECTED");

    strcpy(
        r.reason_code,
        p == NET_PARSE_BAD_VALUE
            ? "BAD_VALUE"
            : "BAD_FORMAT"
    );

    Serial.printf(
        "[MQTT] Bad command (%d)\n",
        (int)p
    );

    network_publish_result(&r);
}

// =============================================
// TCP DIAGNOSTIC
// =============================================

static void test_mqtt_tcp_connection()
{
    Serial.println();
    Serial.println("========== TCP TEST ==========");

    Serial.printf(
        "[CONFIG] MQTT HOST=%s PORT=%d\n",
        MQTT_HOST,
        MQTT_PORT
    );

    Serial.printf(
        "[CONFIG] ESP32 IP=%s\n",
        WiFi.localIP().toString().c_str()
    );

    Serial.printf(
        "[CONFIG] Gateway IP=%s\n",
        WiFi.gatewayIP().toString().c_str()
    );

    WiFiClient testClient;

    Serial.println("[TEST] Connecting to MQTT TCP...");

    bool tcp_ok = testClient.connect(
        MQTT_HOST,
        MQTT_PORT,
        3000
    );

    if (tcp_ok) {
        Serial.println("[TEST] TCP CONNECT OK");
        testClient.stop();
    } else {
        Serial.println("[TEST] TCP CONNECT FAILED");
        Serial.println(
            "[HINT] Check PC IP, broker and firewall"
        );
    }

    Serial.println("================================");
    Serial.println();
}

// =============================================
// MQTT NETWORK TASK
// =============================================

static void net_task(void *arg)
{
    // WiFi setup
    WiFi.mode(WIFI_STA);

    Serial.printf("[WiFi] Connecting to SSID: %s\n", WIFI_SSID);
    WiFi.begin(
        WIFI_SSID,
        WIFI_PASSWORD
    );

    // MQTT setup
    mqtt.setServer(
        MQTT_HOST,
        MQTT_PORT
    );

    mqtt.setBufferSize(512);
    mqtt.setSocketTimeout(3);
    mqtt.setCallback(on_message);

    Serial.println("[NET] Network task started");

    Serial.printf(
        "[CONFIG] MQTT HOST=%s PORT=%d\n",
        MQTT_HOST,
        MQTT_PORT
    );

    uint32_t last_try = 0;
    bool had_ip = false;
    uint32_t last_wifi_log = 0;

    // Main network loop
    for (;;) {

        wl_status_t wifi_status = WiFi.status();
        bool wifi_ok = (wifi_status == WL_CONNECTED);

        // Diagnostic every 5 seconds while Wi-Fi is disconnected.
        // Do not print passwords or other credentials.
        if (!wifi_ok && millis() - last_wifi_log >= 5000) {
            last_wifi_log = millis();
            Serial.printf(
                "[WiFi DEBUG] status=%d SSID=%s\n",
                static_cast<int>(wifi_status),
                WIFI_SSID
            );
        }

        // =====================================
        // WIFI JUST CONNECTED
        // =====================================

        if (wifi_ok && !had_ip) {

            Serial.printf(
                "[net] wifi ok, ip=%s\n",
                WiFi.localIP().toString().c_str()
            );

            // Run TCP test once per WiFi connection
            test_mqtt_tcp_connection();
            espnow_tx_init();
        }

        // =====================================
        // WIFI DISCONNECTED
        // =====================================

        if (!wifi_ok && had_ip) {
            Serial.println(
                "[WiFi] Disconnected"
            );
        }

        had_ip = wifi_ok;

        // =====================================
        // MQTT CONNECTION
        // =====================================

        if (wifi_ok) {

            if (!mqtt.connected()) {

                if (
                    last_try == 0 ||
                    millis() - last_try > 3000
                ) {

                    last_try = millis();

                    Serial.printf(
                        "[MQTT] Connecting to %s:%d...\n",
                        MQTT_HOST,
                        MQTT_PORT
                    );

                    bool connected = mqtt.connect(
                        DEVICE_ID,
                        MQTT_USER,
                        MQTT_PASSWORD,
                        t_status,
                        1,
                        true,
                        "offline",
                        true
                    );

                    if (connected) {

                        Serial.println(
                            "[net] mqtt connected"
                        );

                        bool subscribed =
                            mqtt.subscribe(t_cmd, 1);

                        if (subscribed) {
                            Serial.printf(
                                "[MQTT] SUBSCRIBED %s\n",
                                t_cmd
                            );
                        } else {
                            Serial.println(
                                "[MQTT] Subscribe failed"
                            );
                        }

                        mqtt.publish(
                            t_status,
                            "online",
                            true
                        );

                        Serial.println(
                            "[MQTT] STATUS = online"
                        );

                    } else {

                        Serial.printf(
                            "[net] mqtt fail rc=%d\n",
                            mqtt.state()
                        );

                        if (mqtt.state() == -2) {
                            Serial.println(
                                "[MQTT ERROR] TCP connection failed"
                            );
                        }
                        else if (mqtt.state() == 4) {
                            Serial.println(
                                "[MQTT ERROR] Bad username/password"
                            );
                        }
                        else if (mqtt.state() == 5) {
                            Serial.println(
                                "[MQTT ERROR] Not authorized"
                            );
                        }
                    }
                }

            } else {

                // Keep MQTT connection alive
                mqtt.loop();
            }
        }

        // =====================================
        // PUBLISH QUEUE
        // =====================================

        Pub p;

        while (
            xQueueReceive(
                pubq,
                &p,
                0
            ) == pdTRUE
        ) {

            if (mqtt.connected()) {

                mqtt.publish(
                    p.topic,
                    p.payload,
                    p.retain
                );
            }
        }

        vTaskDelay(
            pdMS_TO_TICKS(10)
        );
    }
}

// =============================================
// NETWORK INITIALIZATION
// =============================================

void network_transport_start(
    net_command_cb_t on_command
) {
    cmd_cb = on_command;

    Preferences prefs;

    prefs.begin("nodea", false);

    uint32_t boot =
        prefs.getUInt("boot", 0) + 1;

    prefs.putUInt("boot", boot);

    prefs.end();

    seq_base = boot * 1000000UL;
    seq_n = 0;

    net_topic(
        t_telemetry,
        sizeof(t_telemetry),
        DEVICE_ID,
        "telemetry"
    );

    net_topic(
        t_state,
        sizeof(t_state),
        DEVICE_ID,
        "state"
    );

    net_topic(
        t_ack,
        sizeof(t_ack),
        DEVICE_ID,
        "ack"
    );

    net_topic(
        t_cmd,
        sizeof(t_cmd),
        DEVICE_ID,
        "cmd"
    );

    net_topic(
        t_status,
        sizeof(t_status),
        DEVICE_ID,
        "status"
    );

    pubq = xQueueCreate(
        8,
        sizeof(Pub)
    );

    if (pubq == NULL) {
        Serial.println(
            "[ERROR] Cannot create MQTT queue"
        );
        return;
    }

    BaseType_t result = xTaskCreate(
        net_task,
        "NetTask",
        6144,
        NULL,
        3,
        NULL
    );

    if (result != pdPASS) {
        Serial.println(
            "[ERROR] Cannot create NetTask"
        );
    }
}
