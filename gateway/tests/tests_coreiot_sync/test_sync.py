"""Unit tests for SmartRoom N06 <-> CoreIOT two-way synchronization.
Run at repository root: python -m unittest discover -s tests_coreiot_sync -v
"""
import json
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'gateway' / 'src'))

import bridge_core as bc


class FakeMQTT:
    def __init__(self):
        self.sent = []
        self.online = True

    def publish(self, topic, payload, qos=1, retain=False):
        if not self.online:
            return False
        self.sent.append((topic, json.loads(payload), qos, retain))
        return True


class TestTwoWaySync(unittest.TestCase):
    def setUp(self):
        self.local = FakeMQTT()
        self.cloud = FakeMQTT()
        self.logs = []
        self.bridge = bc.Bridge('nodeB', self.local, self.cloud,
                                on_event=lambda *a: None, log=self.logs.append)

    def sent(self, topic):
        return [record[1] for record in self.cloud.sent if record[0] == topic]

    def snapshot(self, fan, light, version=1):
        return {'actual_state': {'fan': fan, 'light': light},
                'mode': 'STUDY', 'state_version': version,
                'override_remaining_ms': 0, 'fan_reason': 'MANUAL', 'light_reason': 'AUTO'}

    def test_n06_to_coreiot_state_on_ack(self):
        self.bridge.on_local('smartroom/nodeB/status', b'online')
        ack = {'command_id': 'ui-12345678', 'status': 'APPLIED', 'reason_code': 'OK',
               **self.snapshot(True, False)}
        self.bridge.on_local('smartroom/nodeB/ack', json.dumps(ack).encode())
        self.assertEqual(self.sent(bc.TB_TELEMETRY)[-1]['fan'], True)
        self.assertEqual(self.sent(bc.TB_ATTRIBUTES)[-1]['light'], False)
        self.assertTrue(any('COREIOT STATE SYNC' in msg for msg in self.logs))
        self.assertFalse(self.sent('v1/devices/me/rpc/response/ui-12345678'))

    def test_coreiot_rpc_to_n06_state(self):
        self.bridge.on_local('smartroom/nodeB/status', b'online')
        self.bridge.on_cloud('v1/devices/me/rpc/request/77', json.dumps(
            {'method': 'setLight', 'params': True}).encode())
        topic, cmd, qos, retain = self.local.sent[-1]
        self.assertEqual(topic, 'smartroom/nodeB/cmd')
        self.assertEqual(cmd['target'], 'light')
        self.assertEqual(cmd['action'], 'ON')
        self.assertFalse(retain)
        self.bridge.on_local('smartroom/nodeB/ack', json.dumps({
            'command_id': cmd['command_id'], 'status': 'APPLIED', 'reason_code': 'OK',
            **self.snapshot(False, True, 2)}).encode())
        self.assertEqual(self.sent('v1/devices/me/rpc/response/77')[-1]['status'], 'APPLIED')
        self.assertEqual(self.sent(bc.TB_TELEMETRY)[-1]['light'], True)
        self.assertEqual(self.sent(bc.TB_ATTRIBUTES)[-1]['light'], True)
        self.assertEqual(len(self.bridge.pending), 0)

    def test_repeated_state_is_throttled_but_change_is_sent(self):
        self.bridge.on_local('smartroom/nodeB/status', b'online')
        s1 = self.snapshot(False, False, 1)
        for _ in range(3):
            self.bridge.on_local('smartroom/nodeB/state', json.dumps(s1).encode())
        self.assertEqual(len(self.sent(bc.TB_TELEMETRY)), 1)
        self.bridge.on_local('smartroom/nodeB/state', json.dumps(self.snapshot(False, True, 2)).encode())
        self.assertEqual(len(self.sent(bc.TB_TELEMETRY)), 2)

    def test_no_fake_success_for_ack_without_actual_state(self):
        self.bridge.on_local('smartroom/nodeB/ack', json.dumps(
            {'command_id': 'ui-missing', 'status': 'APPLIED', 'reason_code': 'OK'}).encode())
        self.assertFalse(self.sent(bc.TB_TELEMETRY))
        self.assertTrue(any('SYNC SKIP' in msg for msg in self.logs))

    def test_cloud_offline_retries_identical_state_after_reconnect(self):
        state = json.dumps(self.snapshot(True, True)).encode()
        self.cloud.online = False
        self.bridge.on_local('smartroom/nodeB/state', state)
        self.assertEqual(self.sent(bc.TB_TELEMETRY), [])
        self.cloud.online = True
        self.bridge.on_local('smartroom/nodeB/state', state)
        self.assertEqual(self.sent(bc.TB_TELEMETRY)[-1]['fan'], True)


if __name__ == '__main__':
    unittest.main()
