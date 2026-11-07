#!/usr/bin/env python3
"""Start a dedicated, secret-authenticated HuntBox Android worker; never boots a device."""
import argparse
import os
from pathlib import Path
import subprocess
import signal
import sys


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--company-id', type=int, required=True)
    parser.add_argument('--engagement-id', type=int, required=True)
    parser.add_argument('--platform', choices=['android'], required=True)
    parser.add_argument('--instance-home', type=Path, required=True)
    parser.add_argument('--worker-secret-file', type=Path, required=True)
    parser.add_argument('--port', type=int, default=8093)
    args = parser.parse_args()
    if args.company_id < 1 or args.engagement_id < 1 or not 1024 <= args.port <= 65535:
        parser.error('Invalid company, engagement or port')
    instance_home = args.instance_home.expanduser().absolute()
    if instance_home.is_symlink() or instance_home.resolve() == Path.home().resolve():
        parser.error('Use a dedicated instance home, not the operator HOME')
    secret_file = args.worker_secret_file.expanduser().resolve(strict=True)
    secret = secret_file.read_text(encoding='ascii').strip()
    if not 32 <= len(secret) <= 256 or any(ord(c) < 33 or ord(c) > 126 for c in secret):
        parser.error('Invalid worker bridge secret')
    if os.name != 'nt' and secret_file.stat().st_mode & 0o077:
        parser.error('Worker secret file must be private (mode 0600)')
    instance_home.mkdir(mode=0o700, parents=True, exist_ok=True)
    root = Path(__file__).resolve().parents[1]
    environment = os.environ.copy()
    # Discover SDK using the operator environment before replacing HOME. SDK is read-only
    # infrastructure; AVDs, user data and evidence remain in the dedicated instance home.
    sys.path.insert(0, str(root / 'src'))
    from huntmob.android_worker import AndroidSdk
    sdk = AndroidSdk.discover()
    if sdk:
        environment['ANDROID_HOME'] = str(sdk.root)
    environment.update(HOME=str(instance_home), USERPROFILE=str(instance_home),
        ANDROID_USER_HOME=str(instance_home / '.android'), ANDROID_AVD_HOME=str(instance_home / '.android/avd'),
        HUNTBOX_INSTANCE_HOME=str(instance_home), HUNTBOX_COMPANY_ID=str(args.company_id),
        HUNTBOX_ENGAGEMENT_ID=str(args.engagement_id), HUNTBOX_PLATFORM=args.platform,
        PYTHONPATH=str(root / 'src'), PYTHONDONTWRITEBYTECODE='1')
    command = [sys.executable, '-m', 'huntmob.cli', 'ui', '--bind', '127.0.0.1', '--port', str(args.port),
        '--worker-secret-file', str(secret_file)]
    process = subprocess.Popen(command, cwd=root, env=environment)
    previous = signal.signal(signal.SIGTERM, lambda *_: process.terminate() if process.poll() is None else None)
    try:
        return process.wait()
    except KeyboardInterrupt:
        return 130
    finally:
        if process.poll() is None:
            process.terminate()
            try: process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                process.kill(); process.wait(timeout=5)
        signal.signal(signal.SIGTERM, previous)


if __name__ == '__main__':
    raise SystemExit(main())
