"""Install Smart Room N06 <-> CoreIOT two-way state synchronization.
Run once from the Smart-room-iot repository root: python install_sync.py
Backs up changed local files and preserves existing N06 integration.
"""
from __future__ import annotations

import ast
import re
import shutil
from datetime import datetime
from pathlib import Path

ROOT = Path.cwd()
BRIDGE = ROOT / 'gateway' / 'src' / 'bridge_core.py'
MAIN = ROOT / 'gateway' / 'src' / 'main.py'
MARKER = '# N06_COREIOT_SYNC_V1'

METHOD = '''    # N06_COREIOT_SYNC_V1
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

'''


def safe_backup(path: Path) -> Path:
    dst = path.with_name(path.name + '.backup_before_sync_' + datetime.now().strftime('%Y%m%d_%H%M%S'))
    i = 1
    while dst.exists():
        dst = path.with_name(path.name + '.backup_before_sync_' + datetime.now().strftime('%Y%m%d_%H%M%S') + f'_{i}')
        i += 1
    shutil.copy2(path, dst)
    return dst


def replace_exact(src: str, old: str, new: str, label: str) -> str:
    occurrences = src.count(old)
    if occurrences != 1:
        raise ValueError(f'{label}: expected one matching block, found {occurrences}; file left unchanged.')
    return src.replace(old, new, 1)


def modify_bridge(src: str) -> str:
    if MARKER in src:
        print('[SKIP] bridge_core.py already has N06/CoreIOT sync.')
        return src
    src = replace_exact(
        src, '        self._sensor_ok = None',
        '        self._sensor_ok = None\n'
        '        self._last_coreiot_state_signature = None\n'
        '        self._last_coreiot_state_time = 0.0', 'Initialize sync cache'
    )
    src = replace_exact(
        src, 'self.cloud.publish(TB_ATTRIBUTES, json.dumps(state_to_cloud(d)))',
        'self._sync_actual_state(d, "state")', 'Handle state'
    )
    # Replace old ACK -> CoreIOT attribute publish with authoritative dual write.
    src = replace_exact(
        src, '            self.cloud.publish(\n'
             '                TB_ATTRIBUTES,\n'
             '                json.dumps(state_to_cloud(ack))\n'
             '            )',
        '            self._sync_actual_state(ack, "ack")', 'Handle ACK'
    )
    src = replace_exact(
        src,
        '            self.device_online = text == "online"',
        '            previously_online = self.device_online\n'
        '            self.device_online = text == "online"\n'
        '            if self.device_online and not previously_online:\n'
        '                self._last_coreiot_state_signature = None', 'Handle online transition'
    )
    insert_point = '    def _set_sensor_ok(self, ok):'
    src = replace_exact(src, insert_point, METHOD + insert_point, 'Install state synchronizer')
    ast.parse(src)
    return src


def modify_main(src: str) -> str:
    # Keep all existing N06 hooks and telemetry processing in main.py unchanged.
    device = re.search(r'(?m)^DEVICE_ID\s*=\s*[\'\"](nodeA|nodeB)[\'\"]\s*$', src)
    if not device:
        raise ValueError('main.py: cannot find DEVICE_ID = "nodeA" or "nodeB"; no files changed.')
    if device.group(1) == 'nodeA':
        src = src[:device.start()] + 'DEVICE_ID = "nodeB"' + src[device.end():]

    expr = re.search(r'(?m)^TELEMETRY_TOPIC\s*=\s*.*$', src)
    if not expr:
        raise ValueError('main.py: no TELEMETRY_TOPIC config found; no files changed.')
    desired = 'TELEMETRY_TOPIC = "smartroom/nodeA/telemetry"'
    src = src[:expr.start()] + desired + src[expr.end():]
    ast.parse(src)
    return src


def main() -> None:
    if not BRIDGE.is_file() or not MAIN.is_file():
        raise SystemExit('ERROR: run from Smart-room-iot root (gateway/src/main.py and bridge_core.py required).')
    old_bridge = BRIDGE.read_text(encoding='utf-8-sig')
    old_main = MAIN.read_text(encoding='utf-8-sig')
    try:
        new_bridge = modify_bridge(old_bridge)
        new_main = modify_main(old_main)
    except (ValueError, SyntaxError) as error:
        raise SystemExit(f'[ABORT] {error}\nNo files changed. Send error with your bridge_core.py for a targeted patch.')
    for target, old, new in ((BRIDGE, old_bridge, new_bridge), (MAIN, old_main, new_main)):
        if old == new:
            print(f'[OK] No changes needed: {target.relative_to(ROOT)}')
            continue
        backup = safe_backup(target)
        target.write_text(new, encoding='utf-8')
        print(f'[UPDATED] {target.relative_to(ROOT)}')
        print(f'[BACKUP] {backup.name}')
    print('\nREADY: Device nodeB controls; nodeA telemetry remains on its own topic.')
    print('NEXT: run python -m unittest discover -s tests_coreiot_sync -v (if tests are installed).')
    print('Restart gateway/src/main.py and observe [COREIOT STATE SYNC] after Node B state/ACK.')


if __name__ == '__main__':
    main()
