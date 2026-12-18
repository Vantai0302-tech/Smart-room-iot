"""Run at repo root: python apply_n06.py. Idempotent, backups gateway/src/main.py."""
from pathlib import Path
import shutil
import sys

root = Path(__file__).resolve().parent
source = root / 'gateway' / 'src' / 'main.py'
if not source.exists():
    sys.exit('ERROR: chạy từ thư mục gốc Smart-room-iot, cạnh thư mục gateway')
s = source.read_text(encoding='utf-8')
if 'from n06_event_store import EventRecorder' in s:
    print('N06 đã được cài vào main.py — không sửa lại.')
    sys.exit(0)


def replace_once(old, new, label):
    global s
    count = s.count(old)
    if count != 1:
        sys.exit(f'ERROR: Không tìm thấy chính xác vị trí {label} (matches={count}). main.py chưa bị chỉnh sửa.')
    s = s.replace(old, new, 1)

replace_once('from bridge_core import Bridge\n',
             'from bridge_core import Bridge\nfrom n06_event_store import EventRecorder\nfrom pathlib import Path\n', 'import')
replace_once('bridge_lock = threading.RLock()\n',
             'bridge_lock = threading.RLock()\n\n# N06: SQLite event detector/recorder\nn06 = EventRecorder(Path(__file__).with_name("n06_events.db"))\n', 'bridge_lock')
replace_once('    print("[LOCAL] Connected", flush=True)\n',
             '    print("[LOCAL] Connected", flush=True)\n    n06.record("LOCAL_MQTT_CONNECTED", "gateway", "INFO", "Gateway kết nối Mosquitto")\n', 'on_connect')
replace_once('    with bridge_lock:\n        if bridge is not None:\n            bridge.device_online = False\n',
             '    n06.record("LOCAL_MQTT_DISCONNECTED", "gateway", "WARNING", "Gateway mất kết nối Mosquitto")\n\n    with bridge_lock:\n        if bridge is not None:\n            bridge.device_online = False\n', 'on_disconnect')
replace_once('        if not valid:\n            print(f"[REJECTED] {reason}", flush=True)\n            return\n',
             '        if not valid:\n            print(f"[REJECTED] {reason}", flush=True)\n            n06.invalid_telemetry(data, reason)\n            return\n\n        n06.telemetry(data)\n', 'validator')
replace_once('                validator=validator\n',
             '                validator=validator,\n                on_event=n06.on_bridge_event\n', 'Bridge on_event')
backup = source.with_name('main_before_n06.py.bak')
shutil.copy2(source, backup)
source.write_text(s, encoding='utf-8')
print('SUCCESS: N06 đã tích hợp vào gateway/src/main.py')
print('Backup:', backup)
print('Giữ nguyên DEVICE_ID/TELEMETRY_TOPIC và các cấu hình hiện có.')
