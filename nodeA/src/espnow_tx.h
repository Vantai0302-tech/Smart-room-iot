#pragma once
#include "sensor_data.h"

bool espnow_tx_init();
void espnow_tx_send(const sensor_data_t *sample);
