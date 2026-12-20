#ifndef GLOBAL_H
#define GLOBAL_H

#include <Arduino.h>
#include <freertos/FreeRTOS.h>
#include <freertos/queue.h>
#include <freertos/semphr.h>

// Simulation flag: 1 = allow Serial test commands (TEMP=...), 0 = real Node A sensor only
#define SIM_MODE 0

extern uint32_t stateVersion;

// Shared binary packet over ESP-NOW (Node A -> Node B)
struct __attribute__((packed)) SensorPacket {
  uint8_t  ver;   // Protocol version = 1
  float    temp;  // Celsius
  float    hum;   // %
  int16_t  lux;   // Light intensity
  uint8_t  door;  // 0 = closed, 1 = open
  uint32_t seq;   // Packet sequence number
};

// Sensor health status
extern volatile bool sensor_stale;

struct SensorUpdate {
    float temperature_c;
    float humidity_pct;
    int light_lux;
    bool door_open;
    bool valid;
};

// Queue for transferring sensor data to PriorityTask
extern QueueHandle_t xSensorQueue;

// Priority levels: SAFETY > MANUAL > SCHEDULE > AUTO
enum PrioritySource {
  SRC_AUTO     = 0,
  SRC_SCHEDULE = 1,
  SRC_MANUAL   = 2,
  SRC_SAFETY   = 3
};

// Command payload passed through FreeRTOS Queue
struct Command {
  char command_id[32];        // Idempotency key
  char target[16];            // "FAN" or "LIGHT"
  PrioritySource source;      // Priority tier
  bool action;                // true = ON, false = OFF
  unsigned long duration_ms;  // 0 = persistent, >0 = timed override
  unsigned long age_ms;       // Latency from command creation to arrival at Node B
  bool release;               // true = cancel active override at cmd.source
};

// Decision trace & system event payload
struct TraceEvent {
  char type[20];        // COMMAND_ACCEPTED, COMMAND_REJECTED, COMMAND_CONFLICT, OVERRIDE_EXPIRED, OVERRIDE_RELEASED, CLOUD_DISCONNECTED, STATE_RECONCILED
  char command_id[32];  // Related command ID (if any)
  char target[8];       // "FAN", "LIGHT", or "SYSTEM"
  char reason[32];      // Reason code
  int  src;             // Priority source (-1 if system event)
};

// FreeRTOS queue handles
extern QueueHandle_t xCommandQueue;
extern QueueHandle_t xTraceQueue;

// FSM
enum SystemState {
  STATE_BOOT,
  STATE_ONLINE,
  STATE_OFFLINE_FALLBACK,
  STATE_RECONCILING
};

extern SystemState current_fsm_state;

// Shared sensor & context state
extern float glob_temp;
extern float glob_hum;
extern int   glob_light;
extern bool  glob_door_open;
extern char  glob_room_mode[16]; // "STUDY", "SLEEP", "AWAY"

// Actual actuator state & decision trace
extern bool fan_state;
extern bool light_state;
extern char fan_reason[48];
extern char light_reason[48];

// Network & fallback flags
extern bool wifi_connected;
extern bool cloud_connected;

// FreeRTOS queue handle
extern QueueHandle_t xCommandQueue;
extern QueueHandle_t xTraceQueue;
extern SemaphoreHandle_t xStateMutex;

#endif