"""Dedicated worker boundary for HuntBox's authenticated backend bridge.

Standalone local labs keep their current behavior. A bound worker requires a
private worker secret and a fresh, dedicated HOME; it never accepts browser
eligibility flags as authorization.
"""
import json
import os
import re
from pathlib import Path
from urllib.parse import parse_qs, urlsplit


class HuntBoxBinding:
    def __init__(self, company_id, engagement_id, platform):
        if not str(company_id).isdigit() or int(company_id) < 1 or not str(engagement_id).isdigit() or int(engagement_id) < 1:
            raise ValueError('Invalid HuntBox worker binding')
        if platform != 'android':
            raise ValueError('Integrated iOS runtime is not available')
        self.company_id = int(company_id)
        self.engagement_id = int(engagement_id)
        self.platform = platform

    @classmethod
    def from_environment(cls, worker_secret):
        values = [os.environ.get(name) for name in ('HUNTBOX_COMPANY_ID', 'HUNTBOX_ENGAGEMENT_ID', 'HUNTBOX_PLATFORM')]
        if not any(value is not None for value in values):
            return None
        if worker_secret is None or not all(values):
            raise ValueError('Bound HuntBox workers require a secret and a complete binding')
        binding = cls(*values)
        # Explicit instance home prevents accidentally assigning the operator's existing labs.
        private_home = os.environ.get('HUNTBOX_INSTANCE_HOME')
        if not private_home or Path(private_home).resolve() != Path.home().resolve():
            raise ValueError('Bound HuntBox worker requires a dedicated HOME')
        marker = Path.home() / '.huntmob' / 'huntbox-binding.json'
        expected = binding.snapshot()
        if marker.exists():
            if json.loads(marker.read_text()) != expected:
                raise ValueError('Instance HOME belongs to a different HuntBox engagement')
        else:
            state = marker.parent
            if state.exists() and any(state.iterdir()):
                raise ValueError('Existing local labs cannot be assigned to a HuntBox customer')
            state.mkdir(mode=0o700, parents=True, exist_ok=True)
            with os.fdopen(os.open(marker, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), 'w') as output:
                json.dump(expected, output)
        return binding

    def snapshot(self):
        return {'companyId': self.company_id, 'engagementId': self.engagement_id, 'platform': self.platform}

    def allows(self, headers, path):
        expected = {'X-HuntBox-Company': str(self.company_id), 'X-HuntBox-Engagement': str(self.engagement_id),
                    'X-HuntBox-Platform': self.platform}
        if any(headers.get_all(key) != [value] for key, value in expected.items()):
            return False
        parsed = urlsplit(path)
        if parsed.path.startswith(('/api/ios', '/api/workspace', '/api/remote', '/api/viewer')) or parsed.path == '/api/device/drop':
            return False
        # Generic probes must not select another platform through query parameters.
        params = parse_qs(parsed.query, keep_blank_values=True)
        if 'platform' in params and params['platform'] != [self.platform]:
            return False
        # Bound integration currently operates the main device only, no companion routing.
        if not self.main_context(params.get('workspace', ['']), params.get('device', [''])):
            return False
        return True

    @staticmethod
    def main_context(workspaces, devices):
        if workspaces == [''] and devices == ['']:
            return True
        return (len(workspaces) == len(devices) == 1
                and isinstance(workspaces[0], str)
                and re.fullmatch(r'huntmob_lab_[a-f0-9]{32}', workspaces[0]) is not None
                and devices[0] in ('', workspaces[0]))

    def allows_payload(self, payload):
        return (payload.get('platform', self.platform) == self.platform
                and self.main_context([payload.get('workspace') or ''], [payload.get('device') or ''])
                and payload.get('engagement', str(self.engagement_id)) in ('', str(self.engagement_id)))
