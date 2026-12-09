import json
import time
import getpass
import threading
import paho.mqtt.client as mqtt

BROKER = "127.0.0.1"
PORT = 1883
TOPIC = "smartroom/nodeA/telemetry"

connected = threading.Event()

username = input("Nhap username MQTT local: ")
password = getpass.getpass("Nhap mat khau MQTT local: ")

client = mqtt.Client(
    mqtt.CallbackAPIVersion.VERSION2,
    client_id="smartroom-mock-device"
)

client.username_pw_set(username, password)


def on_connect(client, userdata, flags, reason_code, properties):
    if reason_code.is_failure:
        print(f"[MQTT ERROR] {reason_code}", flush=True)
    else:
        print("[MQTT] Connected", flush=True)
        connected.set()


def on_disconnect(client, userdata, flags, reason_code, properties):
    connected.clear()
    print(f"[MQTT] Disconnected: {reason_code}", flush=True)


client.on_connect = on_connect
client.on_disconnect = on_disconnect

try:
    client.connect(BROKER, PORT, 60)
    client.loop_start()

    if not connected.wait(timeout=10):
        raise RuntimeError("MQTT connection timeout or authentication failed")

    sequence = 0

    while True:
        sequence += 1

        sensor_data = {
            "device_id": "yolouno_01",
            "seq": sequence,
            "temperature_c": 33.5,
            "humidity_pct": 65.0,
            "light_lux": 120.0,
            "door_open": False,
            "sensor_valid": True
        }

        payload = json.dumps(sensor_data)

        if not connected.wait(timeout=10):
            raise RuntimeError("MQTT disconnected")

        message = client.publish(TOPIC, payload, qos=1)

        if message.rc != mqtt.MQTT_ERR_SUCCESS:
            raise RuntimeError(f"Publish error: {message.rc}")

        message.wait_for_publish(timeout=5)

        if not message.is_published():
            raise RuntimeError("Publish ACK timeout")

        print(f"[PUBLISH] {payload}", flush=True)

        time.sleep(2)

except KeyboardInterrupt:
    print("\nStopping mock device...")

except Exception as e:
    print(f"[MOCK ERROR] {e}")

finally:
    client.disconnect()
    client.loop_stop()
