#ifndef MQTT_CLOUD_H
#define MQTT_CLOUD_H

#include "global.h"

void mqtt_init();
void mqtt_loop();             // Non-blocking MQTT handler & offline fallback
void mqtt_publish_telemetry(); // Send sensor data & actual state

#endif