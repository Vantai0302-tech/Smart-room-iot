#ifndef PRIORITY_ENGINE_H
#define PRIORITY_ENGINE_H

#include "global.h"

// GPIO pin mapping (adjust to YoloUNO wiring)
#define PIN_FAN   4
#define PIN_LIGHT 5

void priority_init();
void priority_process_command(const Command& cmd);
void priority_update(); // Check expirations, local rules & arbitrate
unsigned long priority_get_remaining_ms(int target_idx, int source);

#endif