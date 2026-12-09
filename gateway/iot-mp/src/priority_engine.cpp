#include "priority_engine.h"
#include <string.h>

// Active command slot per priority tier
struct CommandSlot {
  bool active;
  bool action;
  unsigned long expires_at; // 0 = no expiration
  char command_id[32];
};

// 2 targets (0 = FAN, 1 = LIGHT), 4 priority tiers (0..3)
static CommandSlot slots[2][4];

static void set_auto_slot(int target, bool action) {
    CommandSlot &slot = slots[target][SRC_AUTO];

    slot.active = true;
    slot.action = action;
    slot.expires_at = 0;
    slot.command_id[0] = '\0';
}

// Ring buffer for duplicate command_id detection
#define HISTORY_SIZE 10
static char id_history[HISTORY_SIZE][32];
static int history_idx = 0;

static bool is_duplicate_id(const char* cmd_id) {
  if (strlen(cmd_id) == 0) return false;
  for (int i = 0; i < HISTORY_SIZE; i++) {
    if (strcmp(id_history[i], cmd_id) == 0) return true;
  }
  return false;
}

static void record_id(const char* cmd_id) {
  if (strlen(cmd_id) == 0) return;
  strncpy(id_history[history_idx], cmd_id, 31);
  id_history[history_idx][31] = '\0';
  history_idx = (history_idx + 1) % HISTORY_SIZE;
}

static int get_target_idx(const char* target) {
  if (strcmp(target, "FAN") == 0) return 0;
  if (strcmp(target, "LIGHT") == 0) return 1;
  return -1;
}

static const char* get_reason_label(int tier, bool action) {
  switch (tier) {
    case SRC_SAFETY:   return action ? "SAFETY_OVERHEAT_ON" : "SAFETY_LOCK_OFF";
    case SRC_MANUAL:   return action ? "MANUAL_OVERRIDE_ON" : "MANUAL_OVERRIDE_OFF";
    case SRC_SCHEDULE: return action ? "SCHEDULE_MODE_ON"   : "SCHEDULE_MODE_OFF";
    case SRC_AUTO:     return action ? "AUTO_CONTEXT_ON"    : "AUTO_CONTEXT_OFF";
    default:           return "DEFAULT_OFF";
  }
}

void priority_init() {
  pinMode(PIN_FAN, OUTPUT);
  pinMode(PIN_LIGHT, OUTPUT);
  digitalWrite(PIN_FAN, LOW);
  digitalWrite(PIN_LIGHT, LOW);

  memset(slots, 0, sizeof(slots));
  memset(id_history, 0, sizeof(id_history));
}

static void trace_emit(const char* type, const char* cmd_id, const char* target, const char* reason, int src) {
  Serial.printf("[TRACE] %s | id=%s | target=%s | src=%d | reason=%s\n",
                type, cmd_id, target, src, reason);

  if (xTraceQueue == NULL) return;
  TraceEvent ev = {};
  strncpy(ev.type, type, sizeof(ev.type) - 1);
  strncpy(ev.command_id, cmd_id, sizeof(ev.command_id) - 1);
  strncpy(ev.target, target, sizeof(ev.target) - 1);
  strncpy(ev.reason, reason, sizeof(ev.reason) - 1);
  ev.src = src;
  xQueueSend(xTraceQueue, &ev, 0); // Non-blocking: drop if queue is full
}

unsigned long priority_get_remaining_ms(int target_idx, int source) {
  if (target_idx < 0 || target_idx > 1 || source < 0 || source > 3) return 0;
  if (!slots[target_idx][source].active || slots[target_idx][source].expires_at == 0) return 0;
  unsigned long now = millis();
  return (slots[target_idx][source].expires_at > now) ? (slots[target_idx][source].expires_at - now) : 0;
}

void priority_process_command(const Command& cmd) {
  int t_idx = get_target_idx(cmd.target);
  if (t_idx < 0) return;

  // 1. Idempotency check
  if (is_duplicate_id(cmd.command_id)) {
    trace_emit("COMMAND_REJECTED", cmd.command_id, cmd.target, "DUPLICATE_CMD", cmd.source);
    return;
  }

  // 1.2. Release active override (only MANUAL or SCHEDULE allowed, never SAFETY)
  if (cmd.release) {
    if (cmd.source == SRC_MANUAL || cmd.source == SRC_SCHEDULE) {
      slots[t_idx][cmd.source].active = false;
      trace_emit("OVERRIDE_RELEASED", cmd.command_id, cmd.target, "USER_RELEASED", cmd.source);
    } else {
      trace_emit("COMMAND_REJECTED", cmd.command_id, cmd.target, "RELEASE_FORBIDDEN_PRIO", cmd.source);
    }
    record_id(cmd.command_id);
    return;
  }

  // 1.5. Stale / late command check
  if (cmd.duration_ms > 0 && cmd.age_ms >= cmd.duration_ms) {
    trace_emit("COMMAND_REJECTED", cmd.command_id, cmd.target, "EXPIRED_BEFORE_ARRIVAL", cmd.source);
    record_id(cmd.command_id);
    return;
  }

  // 2. Check if blocked by a higher active priority
  for (int p = SRC_SAFETY; p > cmd.source; p--) {
    if (slots[t_idx][p].active) {
      const char* conflict_reason = (p == SRC_SAFETY) ? "SAFETY_ACTIVE" :
                                    (p == SRC_MANUAL) ? "MANUAL_OVERRIDE_ACTIVE" : "HIGHER_PRIO_ACTIVE";
      trace_emit("COMMAND_CONFLICT", cmd.command_id, cmd.target, conflict_reason, cmd.source);
      record_id(cmd.command_id);
      return;
    }
  }

  // 3. Accept & store into priority slot (subtract arrival age)
  CommandSlot& slot = slots[t_idx][cmd.source];
  slot.active = true;
  slot.action = cmd.action;
  slot.expires_at = (cmd.duration_ms > 0) ? (millis() + (cmd.duration_ms - cmd.age_ms)) : 0;
  strncpy(slot.command_id, cmd.command_id, 31);
  slot.command_id[31] = '\0';

  record_id(cmd.command_id);
  trace_emit("COMMAND_ACCEPTED", cmd.command_id, cmd.target, get_reason_label(cmd.source, cmd.action), cmd.source);
}

// Evaluate safety constraints & local fallback rules
static void evaluate_local_context() {
  static bool prev_cloud = false;

  // Clear local AUTO slots once when transitioning from offline to online
  if (!prev_cloud && cloud_connected) {
    slots[0][SRC_AUTO].active = false;
    slots[1][SRC_AUTO].active = false;
  }
  prev_cloud = cloud_connected;

  // SAFETY tier: Overheat protection (>= 40C forces FAN ON) - runs always
  if (glob_temp >= 40.0f) {
    slots[0][SRC_SAFETY].active = true;
    slots[0][SRC_SAFETY].action = true;
    slots[0][SRC_SAFETY].expires_at = 0;
  } else {
    slots[0][SRC_SAFETY].active = false;
  }

  // AUTO tier: Context-aware local rules (active ONLY when offline)
  if (!cloud_connected) {
    if (sensor_stale) {
        set_auto_slot(0, false); // Fan OFF
        set_auto_slot(1, false); // Light OFF
        return;
    }

    char local_mode[16] = "STUDY";

    if (xStateMutex != NULL &&
        xSemaphoreTake(xStateMutex, portMAX_DELAY) == pdTRUE) {

        strncpy(local_mode, glob_room_mode,
                sizeof(local_mode) - 1);

        local_mode[sizeof(local_mode) - 1] = '\0';

        xSemaphoreGive(xStateMutex);
    }

    if (strcmp(local_mode, "AWAY") == 0) {
        set_auto_slot(0, false);
        set_auto_slot(1, false);

    } else if (strcmp(local_mode, "SLEEP") == 0) {
        set_auto_slot(0, glob_temp > 29.0f);
        set_auto_slot(1, false);

    } else { // STUDY
        set_auto_slot(0, glob_temp > 30.0f);
        set_auto_slot(1, glob_light < 300);
    }
  }
}

void priority_update() {
  unsigned long now = millis();

  // 1. Expire timed overrides
  for (int t = 0; t < 2; t++) {
    for (int p = 0; p < 4; p++) {
      if (slots[t][p].active && slots[t][p].expires_at > 0 && now >= slots[t][p].expires_at) {
        slots[t][p].active = false;
        trace_emit("OVERRIDE_EXPIRED", slots[t][p].command_id, (t == 0 ? "FAN" : "LIGHT"), "TIMER_ELAPSED", p);
      }
    }
  }

  // 2. Refresh safety & local context rules
  evaluate_local_context();

  // 3. Arbitrate highest active priority for FAN (0) & LIGHT (1)
  for (int t = 0; t < 2; t++) {
    bool final_act = false;
    const char* reason = "FALLBACK_OFF";

    for (int p = SRC_SAFETY; p >= SRC_AUTO; p--) {
      if (slots[t][p].active) {
        final_act = slots[t][p].action;
        reason = get_reason_label(p, final_act);
        break;
      }
    }

    if (t == 0) {
      bool changed = false;
      if (xStateMutex != NULL && xSemaphoreTake(xStateMutex, portMAX_DELAY) == pdTRUE) {
        if (fan_state != final_act || strcmp(fan_reason, reason) != 0) {
          fan_state = final_act;
          strncpy(fan_reason, reason, 47);
          fan_reason[47] = '\0';
          changed = true;
        }
        xSemaphoreGive(xStateMutex);
      }
      if (changed) {
        digitalWrite(PIN_FAN, final_act ? HIGH : LOW);
        Serial.printf("[STATE] FAN=%d | reason=%s\n", final_act, reason);
      }
    } else if (t == 1) {
      bool changed = false;
      if (xStateMutex != NULL && xSemaphoreTake(xStateMutex, portMAX_DELAY) == pdTRUE) {
        if (light_state != final_act || strcmp(light_reason, reason) != 0) {
          light_state = final_act;
          strncpy(light_reason, reason, 47);
          light_reason[47] = '\0';
          changed = true;
        }
        xSemaphoreGive(xStateMutex);
      }
      if (changed) {
        digitalWrite(PIN_LIGHT, final_act ? HIGH : LOW);
        Serial.printf("[STATE] LIGHT=%d | reason=%s\n", final_act, reason);
      }
    }
  }
}