
import json
import time
import getpass
import threading
import paho.mqtt.client as mqtt

#BASE = "smartroom/nodeA"
BASE = "smartroom/nodeB"
CMD_TOPIC = f"{BASE}/cmd"
ACK_TOPIC = f"{BASE}/ack"
STATUS_TOPIC = f"{BASE}/status"

connected = threading.Event()

actual_state = {
    "fan": False,
    "light": False
}
state_version = 0

username = input("MQTT username: ")
password = getpass.getpass("MQTT password: ")

client = mqtt.Client(
    mqtt.CallbackAPIVersion.VERSION2,
    #client_id="smartroom-nodeA-rpc-mock"
    client_id="smartroom-nodeB-rpc-mock"
)
client.username_pw_set(username, password)

client.will_set(
    STATUS_TOPIC, "offline", qos=1, retain=True
)


def on_connect(client, userdata, flags, reason_code, properties):
    if reason_code.is_failure:
        print(f"[MQTT ERROR] {reason_code}", flush=True)
        return

    client.subscribe(CMD_TOPIC, qos=1)
    client.publish(
        STATUS_TOPIC, "online", qos=1, retain=True
    )

    connected.set()
    print("[NODE A] Online - Waiting for RPC", flush=True)


def on_disconnect(client, userdata, flags, reason_code, properties):
    connected.clear()
    print(f"[MQTT] Disconnected: {reason_code}", flush=True)


def on_message(client, userdata, msg):
    global state_version

    try:
        cmd = json.loads(msg.payload.decode())
        print(f"[COMMAND RX] {cmd}", flush=True)

        command_id = cmd["command_id"]
        target = cmd["target"]
        action = cmd["action"]

        #status = "SUCCESS"
        #reason = "OK"

        status = "APPLIED"
        reason = "OK"

        if target not in actual_state or action not in ("ON", "OFF"):
            status = "REJECTED"
            reason = "INVALID_COMMAND"

        elif int(time.time() * 1000) > cmd["expires_at_ms"]:
            status = "REJECTED"
            reason = "COMMAND_EXPIRED"

        else:
            actual_state[target] = action == "ON"
            state_version += 1

        ack = {
            "command_id": command_id,
            "status": status,
            "reason_code": reason,
            "actual_state": actual_state.copy(),
            "mode": "MANUAL",
            "state_version": state_version,
            "override_remaining_ms": 0
        }

        client.publish(
            ACK_TOPIC, json.dumps(ack), qos=1
        )

        print(f"[ACK TX] {json.dumps(ack)}", flush=True)

     

    except (ValueError, KeyError, TypeError) as error:
        print(f"[COMMAND ERROR] {error}", flush=True)


client.on_connect = on_connect
client.on_disconnect = on_disconnect
client.on_message = on_message

try:
    client.connect("127.0.0.1", 1883, 60)
    client.loop_start()

    if not connected.wait(timeout=10):
        raise RuntimeError("MQTT connection timeout")

    while True:
        time.sleep(1)

except KeyboardInterrupt:
    print("\n[NODE A] Stopping...")

except Exception as error:
    print(f"[NODE A ERROR] {error}")

finally:
    if connected.is_set():
        result = client.publish(
            STATUS_TOPIC, "offline", qos=1, retain=True
        )
        result.wait_for_publish(timeout=3)

    client.disconnect()
    client.loop_stop()
