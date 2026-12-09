#include "global.h"

// Initial context defaults
float glob_temp       = 25.0f;
float glob_hum        = 60.0f;
int   glob_light      = 500;
bool  glob_door_open  = false;
char  glob_room_mode[16] = "STUDY";

// Initial actuator state
bool fan_state        = false;
bool light_state      = false;
char fan_reason[48]   = "INIT_OFF";
char light_reason[48] = "INIT_OFF";

// Network status
bool wifi_connected   = false;
bool cloud_connected  = false;
SystemState current_fsm_state = STATE_BOOT;

// Command queue handle (initialized in main.cpp)
QueueHandle_t xCommandQueue = NULL;
QueueHandle_t xTraceQueue   = NULL;
SemaphoreHandle_t xStateMutex = NULL;

volatile bool sensor_stale = false;