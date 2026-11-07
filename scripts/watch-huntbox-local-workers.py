#!/usr/bin/env python3
"""Development only: pair bounded Android workers with a cloned local HuntBox database.

Does not approve engagements, boot emulators, install apps or run scans.
"""
import argparse
import json
import os
from pathlib import Path
import secrets
import signal
import socket
import subprocess
import sys
import time
import urllib.request


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--database', required=True)
    parser.add_argument('--company-id', type=int, action='append', required=True)
    parser.add_argument('--state-dir', type=Path, required=True)
    parser.add_argument('--db-container', default='huntbox-db-1')
    parser.add_argument('--allow-local-database', action='store_true', help='Explicit operator opt-in for a dedicated local test company in the primary local database')
    args = parser.parse_args()
    if (not args.database.startswith('huntbox_android_local_') and not args.allow_local_database) or not args.database.replace('_', '').isalnum() or any(i < 1 for i in args.company_id):
        parser.error('Use only a named local database clone and positive company IDs')
    root = Path(__file__).resolve().parents[1]
    state = args.state_dir.expanduser().resolve()
    registry = state / 'registry'; registry.mkdir(mode=0o700, parents=True, exist_ok=True)
    workers = {}
    running = True

    def terminate(*_):
        nonlocal running
        running = False
    signal.signal(signal.SIGTERM, terminate)
    signal.signal(signal.SIGINT, terminate)

    def publish():
        entries = {str(eid): {'android': {'CompanyId': item['company'],
            'BaseUrl': f"http://host.docker.internal:{item['port']}/",
            'WorkerSecretFile': f'/run/huntmob/worker-{eid}.key'}} for eid, item in workers.items()}
        temporary = registry / 'instances.tmp'
        temporary.write_text(json.dumps({'HuntMob': {'Instances': entries}}))
        temporary.chmod(0o600); temporary.replace(registry / 'instances.json')

    def stop(item):
        # Stop only the dedicated instance's device; preserve its saved lab/evidence.
        try:
            headers = {'X-HuntMob-Worker-Secret': item['secret'], 'X-HuntBox-Company': str(item['company']),
                'X-HuntBox-Engagement': str(item['engagement']), 'X-HuntBox-Platform': 'android'}
            base = f"http://127.0.0.1:{item['port']}"
            with urllib.request.urlopen(urllib.request.Request(base + '/api/session', headers=headers), timeout=2) as response:
                session = json.load(response)
            headers['X-HuntMob-CSRF'] = session['csrf_token']
            headers['Content-Type'] = 'application/json'
            payload = json.dumps({'authorized': True, 'approved': True, 'action': 'stop', 'engagement': str(item['engagement'])}).encode()
            with urllib.request.urlopen(urllib.request.Request(base + '/api/device/action', data=payload, headers=headers), timeout=10):
                pass
        except (OSError, ValueError, KeyError):
            pass
        item['process'].terminate()
        try: item['process'].wait(timeout=15)
        except subprocess.TimeoutExpired:
            item['process'].kill(); item['process'].wait(timeout=5)
        item['log'].close()

    publish()
    print('Local worker supervisor ready; no emulator is started automatically.', flush=True)
    try:
        while running:
            companies = ','.join(str(i) for i in args.company_id)
            sql = f"SELECT id,company_id FROM engagements WHERE company_id IN ({companies}) AND test_type='mobile' AND COALESCE(target_details_json::jsonb->>'Platform',target_details_json::jsonb->>'platform') IN ('android','both') AND status IN ('requested','queued','running_recon','running_analysis','running_exploit','awaiting_findings') ORDER BY id DESC LIMIT 4"
            result = subprocess.run(['docker', 'exec', '-e', f'HUNTBOX_LOCAL_DB={args.database}', args.db_container,
                'sh', '-c', 'psql -U "$POSTGRES_USER" -d "$HUNTBOX_LOCAL_DB" -At -v ON_ERROR_STOP=1 -c "$1"', 'sh', sql],
                capture_output=True, text=True, timeout=10)
            if result.returncode:
                print('Local database unavailable; registry closed.', flush=True)
                desired = {}
            else:
                desired = {int(row.split('|')[0]): int(row.split('|')[1]) for row in result.stdout.splitlines() if row}
            changed = False
            for eid in list(workers):
                if eid not in desired or workers[eid]['process'].poll() is not None:
                    item = workers.pop(eid); publish(); stop(item); changed = True
            for eid, company in desired.items():
                if eid in workers: continue
                port = next((p for p in range(8093, 8105) if port_free(p)), None)
                if port is None: continue
                key = registry / f'worker-{eid}.key'
                if not key.exists():
                    with os.fdopen(os.open(key, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), 'w') as output:
                        output.write(secrets.token_urlsafe(48))
                log = (state / f'worker-{eid}.log').open('a')
                command = [sys.executable, str(root / 'scripts/run-huntbox-worker.py'), '--company-id', str(company),
                    '--engagement-id', str(eid), '--platform', 'android', '--instance-home', str(state / f'instances/{eid}'),
                    '--worker-secret-file', str(key), '--port', str(port)]
                process = subprocess.Popen(command, stdout=log, stderr=log)
                workers[eid] = {'company': company, 'engagement': eid, 'port': port, 'secret': key.read_text().strip(), 'process': process, 'log': log}
                changed = True
                print(f'Paired Android worker for local engagement {eid} (company {company}, port {port}).', flush=True)
                # Let the worker reserve the port before allocating another instance.
                for _ in range(30):
                    if not port_free(port) or process.poll() is not None: break
                    time.sleep(.1)
            if changed: publish()
            for _ in range(20):
                if not running: break
                time.sleep(.1)
    finally:
        active = list(workers.values()); workers.clear(); publish()
        for item in active: stop(item)


def port_free(port):
    with socket.socket() as sock:
        try: sock.bind(('127.0.0.1', port)); return True
        except OSError: return False


if __name__ == '__main__': main()
