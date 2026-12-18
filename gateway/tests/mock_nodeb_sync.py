"""Laptop-only Node B simulator for testing CoreIOT <-> Gateway <-> N06.

Do not run at the same time as the physical Node B or another Node B mock.
This is NOT a simulation of the full C++ Priority Engine or physical GPIO.
"""
import getpass
import json
import time
from collections import deque

import paho.mqtt.client as mqtt

BASE = 'smartroom/nodeB'
CMD_TOPIC = BASE + '/cmd'
ACK_TOPIC = BASE + '/ack'
STATE_TOPIC = BASE + '/state'
STATUS_TOPIC = BASE + '/status'

actual_state = {'fan': False, 'light': False}
state_version = 0
seen = set()
recent_ids = deque(maxlen=128)
connected = False


def snapshot():
    return {
        'actual_state': actual_state.copy(),
        'mode': 'MANUAL',
        'state_version': state_version,
        'override_remaining_ms': 0,
        'fan_reason': 'MANUAL_OVERRIDE_ON' if actual_state['fan'] else 'MANUAL_OVERRIDE_OFF',
        'light_reason': 'MANUAL_OVERRIDE_ON' if actual_state['light'] else 'MANUAL_OVERRIDE_OFF',
    }


def on_connect(client, userdata, flags, reason_code, properties):
    global connected
    connected = reason_code == 0
    if not connected:
        print(f'[MQTT ERROR] {reason_code}', flush=True)
        return
    client.subscribe(CMD_TOPIC, qos=1)
    client.publish(STATUS_TOPIC, 'online', qos=1, retain=True)
    client.publish(STATE_TOPIC, json.dumps(snapshot()), qos=1, retain=True)
    print('[NODE B MOCK] ONLINE | cmd/state/ack active', flush=True)


def on_disconnect(client, userdata, flags, reason_code, properties):
    global connected
    connected = False
    print(f'[MQTT] Disconnected: {reason_code}', flush=True)


def on_message(client, userdata, msg):
    global state_version
    if msg.topic != CMD_TOPIC:
        return
    try:
        command = json.loads(msg.payload.decode('utf-8'))
        command_id = command['command_id']
        target = command['target']
        action = command['action']
        if not isinstance(command_id, str) or not command_id:
            return
        status, reason = 'APPLIED', 'OK'
        if target not in actual_state or action not in ('ON', 'OFF'):
            status, reason = 'REJECTED', 'INVALID_COMMAND'
        elif command_id in seen:
            status, reason = 'REJECTED', 'DUPLICATE_CMD'
        elif isinstance(command.get('expires_at_ms'), int) and int(time.time() * 1000) > command['expires_at_ms']:
            status, reason = 'REJECTED', 'COMMAND_EXPIRED'
        else:
            actual_state[target] = (action == 'ON')
            state_version += 1
        if command_id not in seen:
            if len(recent_ids) == recent_ids.maxlen:
                seen.discard(recent_ids.popleft())
            recent_ids.append(command_id)
            seen.add(command_id)
        ack = {'command_id': command_id, 'status': status, 'reason_code': reason, **snapshot()}
        print(f'[CMD RX] {target} {action} id={command_id}', flush=True)
        client.publish(ACK_TOPIC, json.dumps(ack), qos=1, retain=False)
        client.publish(STATE_TOPIC, json.dumps(snapshot()), qos=1, retain=True)
        print(f'[ACK] {status}/{reason} fan={actual_state["fan"]} light={actual_state["light"]}', flush=True)
    except (ValueError, TypeError, KeyError, UnicodeDecodeError) as error:
        print(f'[COMMAND ERROR] {error}', flush=True)


def main():
    user = input('MQTT username [smartroom]: ').strip() or 'smartroom'
    password = getpass.getpass('MQTT password: ')
    client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id='smartroom-nodeb-test-sync')
    client.username_pw_set(user, password)
    client.will_set(STATUS_TOPIC, 'offline', qos=1, retain=True)
    client.on_connect = on_connect
    client.on_disconnect = on_disconnect
    client.on_message = on_message
    client.connect('127.0.0.1', 1883, keepalive=45)
    client.loop_start()
    try:
        while True:
            time.sleep(0.5)
    except KeyboardInterrupt:
        print('\n[NODE B MOCK] Stopping', flush=True)
    finally:
        if connected:
            info = client.publish(STATUS_TOPIC, 'offline', qos=1, retain=True)
            info.wait_for_publish(timeout=2)
        client.disconnect()
        client.loop_stop()


if __name__ == '__main__':
    main()
