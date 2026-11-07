import json
import os
from email.message import Message
from pathlib import Path
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from unittest.mock import patch

from huntmob.huntbox_binding import HuntBoxBinding
from huntmob.ui import HuntMobHandler, SESSION_TOKEN


class HuntBoxBindingTests(unittest.TestCase):
    def setUp(self):
        self.binding = HuntBoxBinding(7, 42, 'android')
        self.headers = Message()
        for key, value in [('X-HuntBox-Company', '7'), ('X-HuntBox-Engagement', '42'), ('X-HuntBox-Platform', 'android')]:
            self.headers[key] = value

    def test_bound_worker_requires_all_matching_server_headers(self):
        self.assertTrue(self.binding.allows(self.headers, '/api/runtime'))
        for key in ('X-HuntBox-Company', 'X-HuntBox-Engagement', 'X-HuntBox-Platform'):
            changed = Message()
            for name, value in self.headers.items():
                changed[name] = 'another' if name == key else value
            self.assertFalse(self.binding.allows(changed, '/api/runtime'))
        self.headers['X-HuntBox-Platform'] = 'android'
        self.assertFalse(self.binding.allows(self.headers, '/api/runtime'))

    def test_other_platform_and_companion_routes_are_denied(self):
        for path in ['/api/ios/action', '/api/workspace/device/action', '/api/remote/status', '/api/device/drop',
                     '/api/pentest/readiness?platform=ios', '/api/pentest/readiness?platform=android&platform=ios']:
            self.assertFalse(self.binding.allows(self.headers, path), path)

    def test_only_main_device_context_is_accepted(self):
        lab = 'huntmob_lab_' + 'a' * 32
        self.assertTrue(self.binding.allows(self.headers, f'/api/dynamic/readiness?workspace={lab}&device={lab}'))
        self.assertFalse(self.binding.allows(self.headers, f'/api/dynamic/readiness?workspace={lab}&device=ios-companion'))
        self.assertFalse(self.binding.allows_payload({'platform': 'ios'}))
        self.assertFalse(self.binding.allows_payload({'engagement': '99'}))
        self.assertTrue(self.binding.allows_payload({'workspace': lab, 'device': lab, 'engagement': '42'}))

    def test_incomplete_binding_and_unavailable_ios_fail_closed(self):
        with patch.dict(os.environ, {'HUNTBOX_PLATFORM': 'android'}, clear=True):
            with self.assertRaises(ValueError): HuntBoxBinding.from_environment('s' * 48)
        with self.assertRaises(ValueError): HuntBoxBinding(7, 42, 'ios')

    def test_fresh_private_home_is_pinned_and_cannot_be_reassigned(self):
        with tempfile.TemporaryDirectory() as home, patch.dict(os.environ, {'HOME': home, 'HUNTBOX_INSTANCE_HOME': home,
                'HUNTBOX_COMPANY_ID': '7', 'HUNTBOX_ENGAGEMENT_ID': '42', 'HUNTBOX_PLATFORM': 'android'}, clear=True):
            self.assertEqual(HuntBoxBinding.from_environment('s' * 48).snapshot(), self.binding.snapshot())
            self.assertEqual(HuntBoxBinding.from_environment('s' * 48).snapshot(), self.binding.snapshot())
            with patch.dict(os.environ, {'HUNTBOX_ENGAGEMENT_ID': '99'}):
                with self.assertRaises(ValueError): HuntBoxBinding.from_environment('s' * 48)
            with self.assertRaises(ValueError): HuntBoxBinding.from_environment(None)

    def test_existing_operator_state_cannot_be_assigned_to_customer(self):
        with tempfile.TemporaryDirectory() as home, patch.dict(os.environ, {'HOME': home, 'HUNTBOX_INSTANCE_HOME': home,
                'HUNTBOX_COMPANY_ID': '7', 'HUNTBOX_ENGAGEMENT_ID': '42', 'HUNTBOX_PLATFORM': 'android'}, clear=True):
            folder = Path(home) / '.huntmob'
            folder.mkdir(); (folder / 'current.json').write_text('{}')
            with self.assertRaises(ValueError): HuntBoxBinding.from_environment('s' * 48)


class HuntBoxHTTPBoundaryTests(unittest.TestCase):
    def setUp(self):
        self.server = ThreadingHTTPServer(('127.0.0.1', 0), HuntMobHandler)
        self.server.worker_secret = 'test-only-worker-secret-not-for-production'
        self.server.huntbox_binding = HuntBoxBinding(7, 42, 'android')
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.server.shutdown(); self.server.server_close(); self.thread.join()

    def request(self, path, headers=None, payload=None):
        headers = headers or {}
        data = json.dumps(payload).encode() if payload else None
        request = urllib.request.Request(f'http://127.0.0.1:{self.server.server_port}{path}', data=data, headers=headers)
        try:
            with urllib.request.urlopen(request, timeout=3) as response:
                return response.status, response.read()
        except urllib.error.HTTPError as error:
            return error.code, error.read()

    def headers(self):
        return {'X-HuntMob-Worker-Secret': self.server.worker_secret, 'X-HuntBox-Company': '7',
                'X-HuntBox-Engagement': '42', 'X-HuntBox-Platform': 'android', 'X-HuntMob-CSRF': SESSION_TOKEN}

    def test_direct_access_and_forged_company_cannot_reach_static_ui_or_api(self):
        for path in ('/', '/api/session', '/api/huntbox/binding'):
            self.assertEqual(self.request(path)[0], 403)
            wrong = self.headers(); wrong['X-HuntBox-Company'] = '8'
            self.assertEqual(self.request(path, wrong)[0], 403)

    def test_real_handler_checks_binding_before_issuing_session(self):
        code, body = self.request('/api/huntbox/binding', self.headers())
        self.assertEqual(code, 200)
        self.assertEqual(json.loads(body), {'companyId': 7, 'engagementId': 42, 'platform': 'android'})
        self.assertEqual(self.request('/api/session', self.headers())[0], 200)

    def test_opposite_platform_and_payload_are_blocked_before_runtime_actions(self):
        self.assertEqual(self.request('/api/ios/action', self.headers(), {'action': 'start'})[0], 403)
        self.assertEqual(self.request('/api/device/action', self.headers(),
            {'authorized': True, 'approved': True, 'action': 'start', 'platform': 'ios'})[0], 403)
        self.assertEqual(self.request('/api/device/action', self.headers(),
            {'authorized': True, 'approved': True, 'action': 'start', 'engagement': '99'})[0], 403)


if __name__ == '__main__': unittest.main()
