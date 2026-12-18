"""N06: detect/record discrete Smart Room events into SQLite, independent of UI."""
import json
import os
import sqlite3
import threading
from datetime import datetime, timezone
from pathlib import Path

DB_PATH = Path(os.environ.get('N06_DB_PATH', Path(__file__).with_name('n06_events.db')))


class EventRecorder:
    def __init__(self, db_path=DB_PATH, threshold_c=35.0, reset_c=33.0):
        self.db_path = Path(db_path)
        self.threshold = threshold_c
        self.reset = reset_c
        self._lock = threading.RLock()
        self._temperature_high = {}
        self._sensor_failed = {}
        self._online = {}
        self._last_state = {}
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as db:
            db.execute('''CREATE TABLE IF NOT EXISTS events (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                timestamp_utc TEXT NOT NULL,
                device_id TEXT NOT NULL,
                event_type TEXT NOT NULL,
                severity TEXT NOT NULL,
                command_id TEXT,
                description TEXT NOT NULL,
                details_json TEXT NOT NULL
            )''')
            db.execute('CREATE INDEX IF NOT EXISTS ix_n06_time ON events(timestamp_utc DESC)')
            db.execute('CREATE INDEX IF NOT EXISTS ix_n06_type ON events(event_type)')

    def _connect(self):
        conn = sqlite3.connect(str(self.db_path), timeout=10)
        conn.execute('PRAGMA journal_mode=WAL')
        conn.execute('PRAGMA busy_timeout=10000')
        return conn

    def record(self, event_type, device='gateway', severity='INFO', description='', command_id='', details=None):
        details = details or {}
        with self._lock, self._connect() as db:
            db.execute('''INSERT INTO events
                (timestamp_utc,device_id,event_type,severity,command_id,description,details_json)
                VALUES (?,?,?,?,?,?,?)''', (
                datetime.now(timezone.utc).isoformat(timespec='seconds'),
                str(device), str(event_type), str(severity), str(command_id or ''),
                str(description or event_type), json.dumps(details, ensure_ascii=False, default=str)
            ))
        print(f'[N06 EVENT] {event_type} dev={device} id={command_id}', flush=True)

    def telemetry(self, data):
        device = str(data.get('device_id', 'nodeA'))
        temp = float(data['temperature_c'])
        with self._lock:
            high = self._temperature_high.get(device, False)
            if not high and temp >= self.threshold:
                self._temperature_high[device] = True
                self.record('TEMP_HIGH', device, 'WARNING',
                            f'Nhiệt độ {temp:g}°C vượt ngưỡng {self.threshold:g}°C',
                            details={'temperature_c': temp, 'threshold_c': self.threshold, 'seq': data.get('seq')})
            elif high and temp <= self.reset:
                self._temperature_high[device] = False
                self.record('TEMP_NORMAL', device, 'INFO', f'Nhiệt độ về {temp:g}°C',
                            details={'temperature_c': temp, 'reset_c': self.reset})
            if self._sensor_failed.get(device):
                self._sensor_failed[device] = False
                self.record('SENSOR_RECOVERED', device, 'INFO', 'Dữ liệu cảm biến hợp lệ trở lại')

    def invalid_telemetry(self, data, reason):
        device = str(data.get('device_id', 'nodeA')) if isinstance(data, dict) else 'nodeA'
        if reason == 'SENSOR_ERROR':
            with self._lock:
                if self._sensor_failed.get(device):
                    return
                self._sensor_failed[device] = True
        self.record('SENSOR_ERROR' if reason == 'SENSOR_ERROR' else 'TELEMETRY_REJECTED',
                    device, 'WARNING', f'Telemetry bị từ chối: {reason}',
                    details={'reason': reason, 'seq': data.get('seq') if isinstance(data, dict) else None})

    def on_bridge_event(self, kind, data):
        data = data if isinstance(data, dict) else {}
        if kind == 'status':
            dev = 'nodeB'
            online = bool(data.get('online'))
            with self._lock:
                if self._online.get(dev) == online:
                    return
                self._online[dev] = online
            self.record('DEVICE_CONNECTED' if online else 'DEVICE_DISCONNECTED', dev,
                        'INFO' if online else 'WARNING', 'Node B online' if online else 'Node B offline', details=data)
        elif kind == 'command_sent':
            self.record('COMMAND_SENT', 'nodeB', 'INFO',
                        f"Gửi lệnh {data.get('target')}={data.get('action')}",
                        data.get('command_id', ''), data)
        elif kind == 'ack':
            status = str(data.get('status', 'UNKNOWN'))
            reason = str(data.get('reason_code', 'UNKNOWN'))
            kind_name = 'COMMAND_APPLIED' if status == 'APPLIED' else 'COMMAND_REJECTED'
            if reason in ('SAFETY_ACTIVE', 'MANUAL_OVERRIDE_ACTIVE', 'HIGHER_PRIO_ACTIVE'):
                kind_name = 'COMMAND_CONFLICT'
            self.record(kind_name, 'nodeB', 'INFO' if status == 'APPLIED' else 'WARNING',
                        f'ACK {status}: {reason}', data.get('command_id', ''), data)
        elif kind == 'rpc_timeout':
            self.record('RPC_TIMEOUT', 'nodeB', 'ERROR', 'Không nhận ACK trước timeout',
                        data.get('command_id', ''), data)
        elif kind == 'rpc_rejected':
            cmd = data.get('command') or {}
            self.record('COMMAND_REJECTED', 'nodeB', 'WARNING',
                        f"RPC bị từ chối: {data.get('reason')}", cmd.get('command_id', ''), data)
        elif kind == 'state':
            actual = data.get('actual_state') or {}
            key = (actual.get('fan'), actual.get('light'), data.get('mode'),
                   data.get('fan_reason'), data.get('light_reason'))
            with self._lock:
                if self._last_state.get('nodeB') == key:
                    return
                self._last_state['nodeB'] = key
            self.record('STATE_CHANGED', 'nodeB', 'INFO',
                        f"Fan={actual.get('fan')} Light={actual.get('light')}", details=data)
        else:
            self.record(str(kind).upper(), 'gateway', 'INFO', str(kind), details=data)
