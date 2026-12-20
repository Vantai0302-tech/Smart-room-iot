
import json
import time
import uuid

LOCAL = "smartroom"
TB_TELEMETRY = "v1/devices/me/telemetry"
TB_ATTRIBUTES = "v1/devices/me/attributes"
TB_RPC_REQ = "v1/devices/me/rpc/request/"
TB_RPC_RESP = "v1/devices/me/rpc/response/"

RPC_TARGETS = {"setFan": "fan", "setLight": "light"}   # TV3 đối chiếu với widget dashboard
COMMAND_TTL_MS = 10_000      # lệnh quá 10 giây là lệnh cũ
RPC_TIMEOUT_S = 10.0         # chờ ACK từ thiết bị tối đa 10 giây
TELEMETRY_KEYS = ("temperature_c", "humidity_pct", "light_lux", "door_open")
# Sự kiện được phép chuyển tiếp lên RuleChain SmartRoom_DecisionTrace.
# Việc có tên trong tập này KHÔNG có nghĩa firmware Node B đã phát ra sự kiện.
TRACE_EVENT_TYPES = frozenset({
    "COMMAND_ACCEPTED", "COMMAND_REJECTED", "COMMAND_CONFLICT",
    "OVERRIDE_EXPIRED", "OVERRIDE_RELEASED", "STATE_CHANGED",
    "SENSOR_STALE", "SENSOR_RECOVERED", "SAFETY_CLEARED",
    "CLOUD_DISCONNECTED", "STATE_RECONCILED",
})
TRACE_TARGETS = frozenset({"FAN", "LIGHT", "SYSTEM"})


def now_ms():
    return int(time.time() * 1000)


def topics(device_id):
    return {
        k: f"{LOCAL}/{device_id}/{k}"
        for k in (
            "telemetry",
            "state",
            "ack",
            "cmd",
            "status",
            "trace"
        )
    }

def rpc_to_command(method, params, now, new_id=lambda: "gw-" + uuid.uuid4().hex[:12]):
    """RPC của CoreIOT -> lệnh gửi thiết bị. Trả về None nếu method/params không hợp lệ."""
    target = RPC_TARGETS.get(method)
    if target is None:
        return None
    duration = 0
    if isinstance(params, dict):
        duration = params.get("duration_ms", 0)
        params = params.get("value")
    if not isinstance(params, bool) or not isinstance(duration, int) or isinstance(duration, bool) or duration < 0:
        return None
    return {"command_id": new_id(), "target": target, "action": "ON" if params else "OFF",
            "source": "cloud", "duration_ms": duration,
            "issued_at_ms": now, "expires_at_ms": now + COMMAND_TTL_MS, "policy_version": 1}


def telemetry_to_cloud(data):
    """Lấy các khóa telemetry (cùng bộ khóa TV3 đã dùng thử) từ bản tin đã được kiểm tra."""
    return {k: data[k] for k in TELEMETRY_KEYS if k in data}


def state_to_cloud(d):
    """state/ack của thiết bị -> thuộc tính (actual state) trên CoreIOT."""
    actual = d.get("actual_state", {})
    return {"fan": actual.get("fan"), "light": actual.get("light"), "mode": d.get("mode"),
            "state_version": d.get("state_version"), "override_remaining_ms": d.get("override_remaining_ms")}


class Bridge:
    """Nối hai phía. `local` và `cloud` chỉ cần có publish(topic, payload, qos=1, retain=False)."""

    def __init__(self, device_id, local, cloud, validator=None, clock=now_ms, on_event=None, log=print):
        self.t = topics(device_id)
        self.local, self.cloud, self.clock, self.log = local, cloud, clock, log
        self.validator = validator
        self.on_event = on_event or (lambda kind, data: None)   # TV3 gắn SQLite tại đây
        self.pending = {}          # command_id -> (rpc_request_id, deadline_s)
        self.device_online = False
        self._sensor_ok = None
        self._last_coreiot_state_signature = None
        self._last_coreiot_state_time = 0.0
        self._last_trace_ts = 0  # UTC millis, monotonically increasing per Gateway process

    # ---- phía thiết bị -> cloud ----
    def on_local(self, topic, payload):
        try:
            self._on_local(topic, payload)
        except (ValueError, KeyError, AttributeError, TypeError) as error:
            self.log(f"[ERROR] Bad message on {topic}: {error}")

    def _on_local(self, topic, payload):
        if topic == self.t["telemetry"]:
            data = json.loads(payload)
            ok, reason = self.validator.validate(data) if self.validator else (True, "VALID")
            if ok:
                self._set_sensor_ok(True)
                self.cloud.publish(TB_TELEMETRY, json.dumps(telemetry_to_cloud(data)))
                self.log(f"[VALID] Device={data.get('device_id')} Seq={data.get('seq')} "
                         f"Temp={data.get('temperature_c')} C Humidity={data.get('humidity_pct')}%")
                self.on_event("telemetry", data)
            else:
                if reason == "SENSOR_ERROR":    # báo CoreIOT để RuleChain/dashboard cảnh báo cảm biến lỗi
                    self._set_sensor_ok(False)
                self.log(f"[REJECTED] {reason}")
        elif topic == self.t["trace"]:
            # Node B -> local MQTT -> Gateway -> CoreIoT telemetry.
            # Kênh trace độc lập, không đổi luồng Node A sensor / Node B ACK.
            event = json.loads(payload)
            if not isinstance(event, dict):
                self.log("[TRACE REJECT] Expected JSON object")
                return
            if event.get("device_id") != "nodeB":
                self.log("[TRACE REJECT] Invalid device_id")
                return

            event_type = event.get("trace_event")
            reason = event.get("trace_reason", "")
            command_id = event.get("trace_command_id", "")
            target = event.get("trace_target", "SYSTEM")
            source = event.get("trace_source", -1)

            if not isinstance(event_type, str) or event_type not in TRACE_EVENT_TYPES:
                self.log("[TRACE REJECT] Unsupported trace_event")
                return
            if not isinstance(reason, str) or len(reason) > 64:
                self.log("[TRACE REJECT] Invalid trace_reason")
                return
            if not isinstance(command_id, str) or len(command_id) >= 32:
                self.log("[TRACE REJECT] Invalid trace_command_id")
                return
            if not isinstance(target, str) or target not in TRACE_TARGETS:
                self.log("[TRACE REJECT] Invalid trace_target")
                return
            if type(source) is not int or source not in (-1, 0, 1, 2, 3):
                self.log("[TRACE REJECT] Invalid trace_source")
                return

            # ESP32 chỉ có millis() từ lúc boot. Sử dụng UTC milliseconds
            # của Gateway để Save Time Series đọc từ metadata.ts.
            timestamp = max(int(self.clock()), self._last_trace_ts + 1)
            trace = {
                "device_id": "nodeB",
                "trace_event": event_type,
                "trace_reason": reason,
                "trace_command_id": command_id,
                "trace_target": target,
                "trace_source": source,
                "trace_timestamp": timestamp,
            }

            try:
                accepted = self.cloud.publish(
                    TB_TELEMETRY, json.dumps(trace, ensure_ascii=False),
                    qos=1, retain=False,
                )
            except (OSError, ConnectionError, TimeoutError, RuntimeError) as error:
                self.log(f"[TRACE CLOUD ERROR] {error}")
                return
            if accepted is False:
                self.log("[TRACE CLOUD ERROR] CoreIoT offline/publish rejected")
                return

            self._last_trace_ts = timestamp
            self.on_event("trace", trace)
            self.log(f"[TRACE COREIOT] event={event_type} reason={reason} "
                     f"id={command_id or '-'} ts={timestamp}")

        elif topic == self.t["state"]:
            d = json.loads(payload)
            self._sync_actual_state(d, "state")
            self.on_event("state", d)

        elif topic == self.t["ack"]:
            ack = json.loads(payload)

            self._sync_actual_state(ack, "ack")

            self.on_event("ack", ack)

            req = self.pending.pop(
                ack.get("command_id"),
                None
            )

            if req:
                response = {
                    "status": ack.get("status"),
                    "reason_code": ack.get("reason_code")
                }

                result = self.cloud.publish(
                    TB_RPC_RESP + req[0],
                    json.dumps(response)
                )

                if result:
                    self.log(
                        f"[RPC RESPONSE] Request={req[0]} "
                        f"Status={response['status']} "
                        f"Reason={response['reason_code']}"
                    )
                else:
                    self.log(
                        f"[RPC RESPONSE ERROR] Request={req[0]} "
                        "Cloud publish failed"
                    )

            else:
                self.log(
                    f"[ACK UNMATCHED] "
                    f"Command={ack.get('command_id')}"
                )

        elif topic == self.t["status"]:
            text = payload.decode() if isinstance(payload, bytes) else payload
            previously_online = self.device_online
            self.device_online = text == "online"
            if self.device_online and not previously_online:
                self._last_coreiot_state_signature = None
            self.cloud.publish(TB_ATTRIBUTES, json.dumps({"device_online": self.device_online}))
            self.on_event("status", {"online": self.device_online})

    # N06_COREIOT_SYNC_V1
    def _sync_actual_state(self, payload, origin):
        """Publish confirmed Node B state to BOTH attributes and latest telemetry.

        The MQTT ACK/status from the device is the source of truth, never the
        requested UI/RPC value. Repeated 5-second state reports are throttled.
        """
        if not isinstance(payload, dict):
            return
        actual = payload.get("actual_state")
        if not isinstance(actual, dict) or type(actual.get("fan")) is not bool or type(actual.get("light")) is not bool:
            self.log("[COREIOT SYNC SKIP] Missing valid actual_state fan/light")
            return

        snapshot = {
            "fan": actual["fan"],
            "light": actual["light"],
        }
        for key in ("mode", "fan_reason", "light_reason"):
            if isinstance(payload.get(key), str):
                snapshot[key] = payload[key]
        for key in ("state_version", "override_remaining_ms"):
            if type(payload.get(key)) is int and payload[key] >= 0:
                snapshot[key] = payload[key]

        signature = json.dumps(snapshot, sort_keys=True, ensure_ascii=False)
        current = time.monotonic()
        if (signature == self._last_coreiot_state_signature
                and current - self._last_coreiot_state_time < 30.0):
            return

        body = json.dumps(snapshot, ensure_ascii=False)
        try:
            attr_ok = self.cloud.publish(TB_ATTRIBUTES, body, qos=1, retain=False)
            tele_ok = self.cloud.publish(TB_TELEMETRY, body, qos=1, retain=False)
        except (OSError, ConnectionError, TimeoutError, RuntimeError) as error:
            self.log(f"[COREIOT SYNC ERROR] {error}")
            return

        # The cloud adapter returns False when disconnected. Some test doubles
        # return None; count only an explicit False as rejection.
        if attr_ok is not False and tele_ok is not False:
            self._last_coreiot_state_signature = signature
            self._last_coreiot_state_time = current
            self.log(f"[COREIOT STATE SYNC] via={origin} fan={snapshot['fan']} "
                     f"light={snapshot['light']} version={snapshot.get('state_version', '?')}")
        else:
            self.log("[COREIOT SYNC RETRY] Cloud offline or publish not accepted")

    def _set_sensor_ok(self, ok):
        if ok != self._sensor_ok:       # chỉ báo khi đổi trạng thái
            self._sensor_ok = ok
            self.cloud.publish(TB_ATTRIBUTES, json.dumps({"sensor_ok": ok}))

    # ---- cloud -> thiết bị ----
    def on_cloud(self, topic, payload):
        if not topic.startswith(TB_RPC_REQ):
            return
        req_id = topic[len(TB_RPC_REQ):]
        try:
            msg = json.loads(payload)
            cmd = rpc_to_command(msg.get("method"), msg.get("params"), self.clock())
        except (ValueError, AttributeError):
            cmd = None
        if cmd is None:
            return self._reply(req_id, "REJECTED", "BAD_RPC")
        if not self.device_online:       # không xếp hàng lệnh cho thiết bị offline: tránh lệnh cũ bị áp lại
            self.on_event("rpc_rejected", {"command": cmd, "reason": "DEVICE_OFFLINE"})
            return self._reply(req_id, "REJECTED", "DEVICE_OFFLINE")
        self.pending[cmd["command_id"]] = (req_id, time.monotonic() + RPC_TIMEOUT_S)
        self.local.publish(self.t["cmd"], json.dumps(cmd), qos=1, retain=False)   # không retain
        self.on_event("command_sent", cmd)

    def sweep(self):
        """Gọi định kỳ: trả lời RPC quá hạn bằng TIMEOUT."""
        now = time.monotonic()
        for cid, (req_id, deadline) in list(self.pending.items()):
            if now >= deadline:
                del self.pending[cid]
                self._reply(req_id, "REJECTED", "TIMEOUT")
                self.on_event("rpc_timeout", {"command_id": cid})

    def _reply(self, req_id, status, reason):
        result = self.cloud.publish(
            TB_RPC_RESP + req_id,
            json.dumps({
                "status": status,
                "reason_code": reason
            })
        )

        self.log(
            f"[RPC REPLY] Request={req_id} "
            f"Status={status} Reason={reason} "
            f"PublishAccepted={bool(result)}"
        )
