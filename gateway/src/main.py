"""Smart Room Gateway: Node A telemetry, Node B control/ACK and Decision Trace."""

import json
import queue
import threading
import getpass
from pathlib import Path

import paho.mqtt.client as mqtt

from telemetry_validator import TelemetryValidator
from coreiot_client import CoreIOTClient
from bridge_core import Bridge
from n06_event_store import EventRecorder


# ==========================================
# CONFIGURATION
# ==========================================

LOCAL_BROKER = "127.0.0.1"
LOCAL_PORT = 1883

DEVICE_ID = "nodeB"
BASE_TOPIC = f"smartroom/{DEVICE_ID}"

# Node A is the source of sensor telemetry.
TELEMETRY_TOPIC = "smartroom/nodeA/telemetry"

# Node B owns device state, ACK, connectivity and Decision Trace.
STATE_TOPIC = f"{BASE_TOPIC}/state"
ACK_TOPIC = f"{BASE_TOPIC}/ack"
STATUS_TOPIC = f"{BASE_TOPIC}/status"
TRACE_TOPIC = f"{BASE_TOPIC}/trace"


# ==========================================
# SHARED RESOURCES
# ==========================================

validator = TelemetryValidator()
telemetry_queue = queue.Queue(maxsize=100)

bridge = None
bridge_lock = threading.RLock()

# N06: SQLite event detector/recorder.
n06 = EventRecorder(Path(__file__).with_name("n06_events.db"))


# ==========================================
# LOCAL MQTT CALLBACKS
# ==========================================

def on_connect(client, userdata, flags, reason_code, properties):
    if reason_code != 0:
        print(f"[LOCAL ERROR] {reason_code}", flush=True)
        return

    print("[LOCAL] Connected", flush=True)
    n06.record("LOCAL_MQTT_CONNECTED", "gateway", "INFO", "Gateway kết nối Mosquitto")

    # Preserve all old subscriptions. Add Node B trace as a separate topic.
    topics = [
        TELEMETRY_TOPIC,
        STATE_TOPIC,
        ACK_TOPIC,
        STATUS_TOPIC,
        TRACE_TOPIC,
    ]
    for topic in topics:
        result, _ = client.subscribe(topic, qos=1)
        if result == mqtt.MQTT_ERR_SUCCESS:
            print(f"[SUBSCRIBE] {topic}", flush=True)
        else:
            print(f"[SUBSCRIBE ERROR] {topic}: {result}", flush=True)


def on_disconnect(client, userdata, flags, reason_code, properties):
    print(f"[LOCAL] Disconnected: {reason_code}", flush=True)
    n06.record("LOCAL_MQTT_DISCONNECTED", "gateway", "WARNING", "Gateway mất kết nối Mosquitto")

    with bridge_lock:
        if bridge is not None:
            bridge.device_online = False


def on_message(client, userdata, msg):
    global bridge

    # Decision Trace has its own MQTT topic. bridge_core.py validates and
    # forwards it to CoreIoT on the EXISTING cloud client.
    # Do not send trace payload through the Node A telemetry validator.
    if msg.topic == TRACE_TOPIC:
        with bridge_lock:
            if bridge is None:
                print("[TRACE SKIP] Bridge not initialized", flush=True)
                return
            bridge.on_local(msg.topic, msg.payload)
        return

    # Preserve the original state/ACK/status -> Bridge path.
    if msg.topic != TELEMETRY_TOPIC:
        with bridge_lock:
            if bridge is not None:
                bridge.on_local(msg.topic, msg.payload)
        return

    # Preserve the original Node A telemetry validation and queue.
    try:
        data = json.loads(msg.payload.decode("utf-8"))
        valid, reason = validator.validate(data)

        if not valid:
            print(f"[REJECTED] {reason}", flush=True)
            n06.invalid_telemetry(data, reason)
            return

        n06.telemetry(data)
        try:
            telemetry_queue.put_nowait(data)
        except queue.Full:
            print("[WARNING] Telemetry queue full", flush=True)
            return

        print(
            f"[LOCAL RX] Device={data['device_id']} "
            f"Seq={data['seq']} Temp={data['temperature_c']}",
            flush=True,
        )
    except (UnicodeDecodeError, json.JSONDecodeError, KeyError, TypeError) as error:
        print(f"[TELEMETRY ERROR] {error}", flush=True)


# ==========================================
# CLOUD TELEMETRY WORKER
# ==========================================

def cloud_worker(cloud, stop_event):
    while not stop_event.is_set():
        try:
            data = telemetry_queue.get(timeout=0.5)
        except queue.Empty:
            continue

        try:
            while not stop_event.is_set():
                try:
                    cloud.publish_telemetry(data)
                    print(f"[BRIDGE OK] Seq={data['seq']}", flush=True)
                    break
                except (ConnectionError, TimeoutError, RuntimeError, OSError) as error:
                    print(f"[CLOUD ERROR] {error}", flush=True)
                    stop_event.wait(3)
        finally:
            telemetry_queue.task_done()


# ==========================================
# COREIOT RPC CALLBACK
# ==========================================

def handle_cloud_rpc(topic, payload):
    with bridge_lock:
        if bridge is None:
            print("[RPC ERROR] Bridge not initialized", flush=True)
            return

        print(f"[RPC RX] {topic}", flush=True)
        bridge.on_cloud(topic, payload)


# ==========================================
# RPC TIMEOUT WORKER
# ==========================================

def rpc_sweep_worker(stop_event):
    while not stop_event.is_set():
        with bridge_lock:
            if bridge is not None:
                bridge.sweep()
        stop_event.wait(0.2)


# ==========================================
# MAIN
# ==========================================

def main():
    global bridge

    stop_event = threading.Event()
    cloud = None
    telemetry_worker = None
    rpc_worker = None

    # Local MQTT client.
    local_client = mqtt.Client(
        mqtt.CallbackAPIVersion.VERSION2,
        client_id="smartroom-gateway-local",
    )
    local_client.username_pw_set(
        "smartroom",
        getpass.getpass("Nhap mat khau MQTT local: "),
    )
    local_client.on_connect = on_connect
    local_client.on_disconnect = on_disconnect
    local_client.on_message = on_message

    try:
        cloud = CoreIOTClient()
        with bridge_lock:
            bridge = Bridge(
                device_id=DEVICE_ID,
                local=local_client,
                cloud=cloud,
                validator=validator,
                on_event=n06.on_bridge_event,
            )
        cloud.on_rpc_request = handle_cloud_rpc
        cloud.connect()
        print("[COREIOT] Ready", flush=True)

        telemetry_worker = threading.Thread(
            target=cloud_worker,
            args=(cloud, stop_event),
            daemon=True,
        )
        telemetry_worker.start()

        rpc_worker = threading.Thread(
            target=rpc_sweep_worker,
            args=(stop_event,),
            daemon=True,
        )
        rpc_worker.start()

        local_client.connect(LOCAL_BROKER, LOCAL_PORT, keepalive=60)
        print("[GATEWAY] Bridge started", flush=True)
        local_client.loop_forever()

    except KeyboardInterrupt:
        print("\n[GATEWAY] Stopping...", flush=True)
    except (OSError, ValueError, TimeoutError, RuntimeError) as error:
        print(f"[GATEWAY ERROR] {error}", flush=True)
    finally:
        stop_event.set()
        local_client.disconnect()

        if telemetry_worker is not None:
            telemetry_worker.join(timeout=2)
        if rpc_worker is not None:
            rpc_worker.join(timeout=2)
        if cloud is not None:
            cloud.on_rpc_request = None
            cloud.close()

        with bridge_lock:
            bridge = None
        print("[GATEWAY] Stopped", flush=True)


if __name__ == "__main__":
    main()
