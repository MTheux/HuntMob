"""Persisted per-app labs; switching never wipes an existing device."""
from __future__ import annotations
import json
import os
import re
import threading
import time
import subprocess
import shutil
from pathlib import Path
from uuid import uuid4
from datetime import datetime, timezone
from concurrent.futures import ThreadPoolExecutor

LAB_NAME = re.compile(r'^(?:huntmob_lab_[a-f0-9]{32}|huntmob_api35_arm64)$')
LAB_LOCK = threading.RLock()


def engagement_name(value=''):
    if not isinstance(value,str) or len(value)>120 or any(ord(char)<32 for char in value):
        raise ValueError('Identificador do engagement inválido.')
    return value.strip()


def root():
    return Path.home() / '.huntmob/labs'


def current():
    try:
        record = json.loads((root() / 'current.json').read_text())
        return record if LAB_NAME.fullmatch(record.get('id', '')) and record.get('state') != 'destroyed' else {}
    except (OSError, ValueError, TypeError):
        return {}


def save(record):
    folder = root()
    folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    for name in (record['id'] + '.json', 'current.json'):
        temp = folder / (name + '.' + uuid4().hex + '.tmp')
        with os.fdopen(os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), 'w') as output:
            json.dump(record, output)
        temp.replace(folder / name)
    # Índice de histórico é best-effort: nunca pode quebrar o save do lab.
    try:
        from . import history
        history.record_lab(record)
    except Exception:
        pass


def is_saved(record):
    # Records written before explicit saving existed are already user-visible labs.
    return bool(record) and (record.get('saved_at') is not None if 'saved_at' in record else True)


def save_current_lab(expected_lab_id):
    """Make the current lab resumable without interrupting its Android runtime."""
    if not isinstance(expected_lab_id, str) or not LAB_NAME.fullmatch(expected_lab_id):
        return {'ok': False, 'reason': 'Identidade do laboratório inválida.'}
    with LAB_LOCK:
        record = current()
        if record.get('id') != expected_lab_id:
            return {'ok': False, 'reason': 'O laboratório selecionado mudou. Nenhum lab foi salvo.'}
        record = {**record, 'saved_at': record.get('saved_at') or datetime.now(timezone.utc).isoformat()}
        save(record)
        return {'ok': True, 'saved': True, 'lab': record}


def host_webcam_available(sdk):
    """Discover webcam0 without opening a camera or changing the running AVD."""
    if not sdk or not isinstance(sdk.emulator, Path) or not sdk.emulator.is_file():
        return False
    from .android_worker import _run
    try:
        listed = _run((str(sdk.emulator), '-webcam-list'), timeout=10)
        return listed.returncode == 0 and bool(re.search(r'\bwebcam0\b', listed.stdout + listed.stderr))
    except (OSError, subprocess.TimeoutExpired):
        return False


def front_camera_status(worker, expected_lab_id):
    """Report the source selected at boot separately from the next-boot choice."""
    if not isinstance(expected_lab_id, str) or not LAB_NAME.fullmatch(expected_lab_id):
        return {'ok': False, 'reason': 'Identidade do laboratório inválida.'}
    record = current()
    if record.get('id') != expected_lab_id or worker.avd_name != expected_lab_id:
        return {'ok': False, 'reason': 'O laboratório selecionado mudou.'}
    available = host_webcam_available(worker.sdk)
    requested = record.get('camera_front', 'emulated')
    active = record.get('camera_front_applied', 'emulated')
    return {'ok': True, 'available': available, 'configured': requested == 'webcam0',
            'applied': active == 'webcam0', 'requested_source': requested, 'active_source': active,
            'pending': requested != active,
            'reason': '' if available else 'Nenhuma webcam compatível foi anunciada pelo Android Emulator neste worker.'}


def set_front_camera(worker, expected_lab_id, *, use_webcam):
    """Queue a source for the next boot; never interrupt a running lab."""
    if type(use_webcam) is not bool:
        return {'ok': False, 'reason': 'Escolha de câmera inválida.'}
    if not LAB_LOCK.acquire(blocking=False):
        return {'ok': False, 'reason': 'Outra operação de laboratório está em andamento.'}
    try:
        status = front_camera_status(worker, expected_lab_id)
        if not status.get('ok'):
            return status
        if use_webcam and not status.get('available'):
            return {'ok': False, 'reason': status['reason']}
        record = current()
        desired = 'webcam0' if use_webcam else 'emulated'
        active = record.get('camera_front_applied', 'emulated')
        if record.get('camera_front', 'emulated') != desired:
            save({**record, 'camera_front': desired})
        pending = desired != active
        return {'ok': True, 'configured': use_webcam, 'restarted': False, 'pending': pending,
                'message': ('Fonte preparada para o próximo boot; o Android atual permanece ligado.' if pending
                            else 'Fonte já ativa neste Android; abra a câmera dentro do aplicativo.')}
    finally:
        LAB_LOCK.release()


def reserved_ports(exclude_id=None):
    """Console/adb and Frida ports already claimed by known labs, so a new lab
    is allocated around them instead of colliding (simlock-style per-lab ports)."""
    consoles, forwards = set(), set()
    records = []
    active = current()
    if active:
        records.append(active)
    for path in root().glob('huntmob_*.json'):
        try:
            records.append(json.loads(path.read_text()))
        except (OSError, ValueError, TypeError):
            continue
    for record in records:
        if not isinstance(record, dict) or record.get('id') == exclude_id:
            continue
        console = record.get('console_port')
        if type(console) is int:
            consoles.add(console)
            consoles.add(console + 1)
        forward = record.get('forward_port')
        if type(forward) is int:
            forwards.add(forward)
    return consoles, forwards


def inventory():
    records = []
    for path in root().glob('huntmob_*.json'):
        try:
            record = json.loads(path.read_text())
            if LAB_NAME.fullmatch(record.get('id', '')) and record.get('state') != 'destroyed' and is_saved(record):
                records.append(record)
        except (OSError, ValueError, TypeError):
            continue
    return {'labs': sorted(records, key=lambda item: item.get('created_at', ''), reverse=True), 'current': current()}


def switch(worker, record):
    from .android_worker import AndroidWorker
    state = worker.status()
    active = current()
    if active and active.get('id') != record.get('id') and not is_saved(active):
        return {'ok': False, 'reason': 'Salve ou descarte o laboratório temporário antes de trocar de aparelho.', 'error_code': 'unsaved_lab'}
    if state.get('state') in {'error','unauthorized'}:
        return {'ok':False,'reason':state.get('reason','O device atual não pode ser identificado com segurança.')}
    target = AndroidWorker(worker.sdk, avd_name=record['id'], root_mode=record.get('root_mode','root'), android_api=record.get('android_api',35), port=record.get('console_port'))
    prerequisites=target.prerequisites()
    if not prerequisites.get('ready'):
        return {'ok':False,'reason':prerequisites.get('reason','Runtime do lab solicitado não está instalado; lab atual preservado.')}
    from . import health_gate
    health = record.get('health') if isinstance(record.get('health'), dict) else {}
    blocked = health_gate.blocked_reason(health.get('boot'))
    if blocked:
        return {'ok': False, 'blocked': True, 'error_code': 'quarantined', 'reason': blocked, 'lab': record}
    from .runtime_cleanup import cleanup_primary_session
    cleanup_primary_session((active or {}).get('id', ''))
    if state.get('attached') or state.get('state') == 'device':
        stopped = worker.stop()
        if not stopped.get('ok'):
            return stopped
        deadline = time.monotonic() + 45
        while time.monotonic() < deadline:
            state = worker.status()
            if state.get('state') == 'offline' and not state.get('attached'):
                break
            time.sleep(1)
        else:
            return {'ok': False, 'reason': 'Current lab did not stop; preserved without switching'}
    if not current() and worker.avd_name == 'huntmob_api35_arm64':
        save({'id': worker.avd_name, 'package_id': '', 'legacy': True,
              'created_at': datetime.now(timezone.utc).isoformat()})
    save(record)
    started = target.start()
    if not started.get('ok') and started.get('blocked'):
        # A lab that keeps failing to boot (the frida-sigchain-on-API-30 case)
        # goes into quarantine with a growing backoff instead of burning a full
        # boot cycle on every retry; a later success clears it.
        health = {**health, 'boot': health_gate.record_failure(health.get('boot'), reason=started.get('reason', 'boot falhou'))}
        record = {**record, 'health': health}
        save(record)
        return {**started, 'lab': record}
    if started.get('ok'):
        health = {key: value for key, value in health.items() if key != 'boot'}
        record = {**record, 'health': health}
        if started.get('started'):
            record['camera_front_applied'] = record.get('camera_front', 'emulated')
        if record.get('root_mode', 'root') == 'root':
            enabled = target.enable_adb_root()
            if not enabled.get('ok'):
                return {**enabled, 'lab': record}
        verified = target.root_status()
        record = {**record, 'root_verification': verified}
        save(record)
        if not verified.get('verified'):
            return {'ok': False, 'reason': 'Android iniciou, mas o perfil de root não foi confirmado.', 'lab': record}
    return {**started, 'lab': record}


def create_lab(worker, package_id='', apk_sha256='', *, root_mode='root', profile_group=None, android_api=35, engagement=''):
    engagement=engagement_name(engagement)
    if type(android_api) is not int or android_api not in {30,31,32,33,34,35,36}:
        return {'ok':False,'reason':'Versão Android inválida. Escolha API 30 a 36.'}
    if root_mode not in {'root', 'stock'}:
        return {'ok': False, 'reason': 'Invalid root profile'}
    active = current()
    if active and not is_saved(active):
        return {'ok': False, 'reason': 'Salve ou descarte o laboratório temporário antes de criar outro.', 'error_code': 'unsaved_lab'}
    from .android_worker import AndroidWorker
    if not LAB_LOCK.acquire(blocking=False):
        return {'ok': False, 'reason': 'Another lab operation is in progress'}
    try:
        record = {'id': 'huntmob_lab_' + uuid4().hex, 'package_id': package_id,
                  'apk_sha256': apk_sha256, 'engagement':engagement, 'root_mode': root_mode, 'android_api': android_api, 'profile_group': profile_group or uuid4().hex, 'created_at': datetime.now(timezone.utc).isoformat(), 'saved_at': None}
        record['camera_front'] = 'webcam0' if host_webcam_available(worker.sdk) else 'emulated'
        from .port_allocator import allocate_console_port, allocate_forward_port, NoFreePortError
        consoles, forwards = reserved_ports()
        try:
            record['console_port'] = allocate_console_port(reserved=consoles)
            record['forward_port'] = allocate_forward_port(reserved=forwards)
        except NoFreePortError as error:
            return {'ok': False, 'reason': str(error), 'error_code': 'no_free_port'}
        target = AndroidWorker(worker.sdk, avd_name=record['id'], root_mode=root_mode, android_api=android_api, port=record['console_port'])
        record['architecture']=target.architecture
        if not target.prerequisites().get('ready'):
            prepared = target.prepare_profile(root_mode)
            if not prepared.get('ok'):
                return {**prepared, 'stage': 'prepare', 'lab_created': False}
        result = target.create()
        if not result.get('ok'):
            return result
        configure_graphics(record['id'])
        return switch(worker, record)
    finally:
        LAB_LOCK.release()


def create_play_lab(worker, package_id='', *, android_api=35):
    """Prepare the official store image before switching; the user installs in Play."""
    from .android_worker import AndroidWorker, PACKAGE_ID
    if not isinstance(package_id, str) or (package_id and not PACKAGE_ID.fullmatch(package_id)):
        return {'ok': False, 'reason': 'Package ID do Google Play inválido.'}
    if type(android_api) is not int or android_api not in {30,31,32,33,34,35,36}:
        return {'ok': False, 'reason': 'Versão Android inválida.'}
    active = current()
    if active and not is_saved(active):
        return {'ok': False, 'reason': 'Salve ou descarte o laboratório temporário antes de criar outro.', 'error_code': 'unsaved_lab'}
    if not worker.sdk:
        return {'ok': False, 'reason': 'Android SDK indisponível neste worker.'}
    if not LAB_LOCK.acquire(blocking=False):
        return {'ok': False, 'reason': 'Outra operação de laboratório está em andamento.'}
    try:
        target = AndroidWorker(worker.sdk, root_mode='stock', android_api=android_api)
        prepared = target.prepare_profile('stock')
        if not prepared.get('ok'):
            return {**prepared, 'stage': 'prepare', 'lab_created': False}
        result = create_lab(worker, root_mode='stock', android_api=android_api)
        if not result.get('ok'):
            return {**result, 'stage': 'boot', 'lab_created': bool(result.get('lab'))}
        lab = result['lab']
        try:
            opened = AndroidWorker(worker.sdk, avd_name=lab['id'], root_mode='stock', android_api=android_api).open_play_store(package_id)
        except (OSError, subprocess.TimeoutExpired):
            opened = {'ok': False, 'reason': 'Play Store não respondeu. O Android foi preservado; retome o laboratório.'}
        return {**opened, 'lab': lab, 'lab_created': True, 'stage': 'store',
                'app_installed': False, 'requested_package': package_id}
    finally:
        LAB_LOCK.release()


def resume_lab(worker, identifier):
    if not isinstance(identifier, str) or not LAB_NAME.fullmatch(identifier):
        return {'ok': False, 'reason': 'Invalid lab identifier'}
    if not LAB_LOCK.acquire(blocking=False):
        return {'ok': False, 'reason': 'Another lab operation is in progress'}
    try:
        try:
            record = json.loads((root() / (identifier + '.json')).read_text())
        except (OSError, ValueError):
            return {'ok': False, 'reason': 'Saved lab not found'}
        if record.get('id') != identifier or record.get('state') == 'destroyed' or not is_saved(record):
            return {'ok': False, 'reason': 'Invalid saved lab'}
        if current().get('id') == identifier:
            started = worker.start()
            if started.get('ok') and started.get('started'):
                record = {**record, 'camera_front_applied': record.get('camera_front', 'emulated')}
                save(record)
            return {**started, 'lab': record}
        return switch(worker, record)
    finally:
        LAB_LOCK.release()


def close_current_lab(worker, expected_lab_id, *, preserve):
    """Stop only the selected workspace; preserve or discard its AVD explicitly."""
    if type(preserve) is not bool or not isinstance(expected_lab_id, str) or not LAB_NAME.fullmatch(expected_lab_id):
        return {'ok': False, 'reason': 'Identidade do laboratório inválida.'}
    if not LAB_LOCK.acquire(blocking=False):
        return {'ok': False, 'reason': 'Outra operação de laboratório está em andamento.'}
    try:
        record = current()
        if record.get('id') != expected_lab_id or worker.avd_name != expected_lab_id:
            return {'ok': False, 'reason': 'O laboratório selecionado mudou. Nenhum aparelho foi desligado.'}
        from . import workspace_devices
        companions = [item['id'] for item in workspace_devices.records() if item.get('workspace_id') == expected_lab_id]
        if companions:
            stopped = workspace_devices.stop_many(expected_lab_id, companions)
            if not stopped.get('all_stopped'):
                return {'ok': False, 'reason': 'Um aparelho adicional não desligou; o laboratório foi preservado.', 'devices': stopped.get('results', [])}
        if worker.status().get('state') == 'device':
            worker.clear_proxy()
        result = worker.stop()
        if not result.get('ok'):
            return result
        if not preserve:
            result = worker.destroy()
            if not result.get('ok'):
                return result
        from .runtime_cleanup import cleanup_primary_session
        cleanup_primary_session(expected_lab_id)
        if preserve:
            record = {**record, 'saved_at': record.get('saved_at') or datetime.now(timezone.utc).isoformat()}
            save(record)
            return {'ok': True, 'saved': True, 'stopped': True, 'lab': record}
        lab_folder = root() / expected_lab_id
        if lab_folder.is_dir() and not lab_folder.is_symlink():
            shutil.rmtree(lab_folder)
        return {'ok': True, 'discarded': True, 'stopped': True, 'lab_id': expected_lab_id}
    finally:
        LAB_LOCK.release()


def stop_saved_labs(worker, identifiers, expected_current_id):
    """Stop running devices in selected saved labs without discarding their data."""
    if not isinstance(identifiers, list) or not 1 <= len(identifiers) <= 30 or not all(
        isinstance(identifier, str) and LAB_NAME.fullmatch(identifier) for identifier in identifiers
    ) or len(set(identifiers)) != len(identifiers):
        return {'ok': False, 'reason': 'Seleção de laboratórios inválida.'}
    if not isinstance(expected_current_id, str) or (expected_current_id and not LAB_NAME.fullmatch(expected_current_id)):
        return {'ok': False, 'reason': 'Identidade do laboratório atual inválida.'}
    if not LAB_LOCK.acquire(blocking=False):
        return {'ok': False, 'reason': 'Outra operação de laboratório está em andamento.'}
    try:
        active = current()
        if (active.get('id') or '') != expected_current_id:
            return {'ok': False, 'reason': 'O laboratório atual mudou. Atualize a lista antes de desligar.'}
        saved = {item['id'] for item in inventory()['labs']}
        if not set(identifiers).issubset(saved):
            return {'ok': False, 'reason': 'A seleção inclui um lab que não está mais salvo. Atualize a lista.'}
        from . import workspace_devices
        from .android_worker import AndroidWorker
        selected = set(identifiers)
        try:
            devices = [(record['workspace_id'], record, workspace_devices.worker(record))
                       for record in workspace_devices.records() if record['workspace_id'] in selected]
            if expected_current_id in selected:
                if worker.avd_name != expected_current_id:
                    raise ValueError('Identidade do Android atual divergente.')
                devices.append((expected_current_id, None, worker))
        except (OSError, ValueError, TypeError, KeyError, RuntimeError, subprocess.TimeoutExpired):
            return {'ok': False, 'reason': 'Não foi possível verificar todos os aparelhos selecionados. Nenhum desligamento foi iniciado.'}

        def shutdown_status(target):
            # Keep exact AVD ownership checks; Android version/ABI are irrelevant here.
            return target.status(include_properties=False) if isinstance(target, AndroidWorker) else target.status()

        def inspect_device(device):
            status = shutdown_status(device[2])
            if status.get('state') == 'offline' and not status.get('attached'):
                return (*device, False)
            if status.get('state') == 'device' and status.get('ownership_verified') is True:
                return (*device, True)
            raise ValueError('Identidade de aparelho não confirmada.')

        def stop_device(device):
            identifier, record, target, running = device
            try:
                if record is None and not running:
                    # An offline Android can still have proxy/video handles left
                    # from an interrupted session; close them without stopping it again.
                    from .runtime_cleanup import cleanup_primary_session
                    cleanup_primary_session(identifier)
                    return identifier, True
                if record is None:
                    target.clear_proxy()
                else:
                    workspace_devices.relay(record).restart()
                if not target.stop().get('ok'):
                    return identifier, False
                deadline = time.monotonic() + 15
                while time.monotonic() < deadline:
                    status = shutdown_status(target)
                    if status.get('state') == 'offline' and not status.get('attached'):
                        if record is None:
                            from .runtime_cleanup import cleanup_primary_session
                            cleanup_primary_session(identifier)
                        return identifier, True
                    time.sleep(.25)
                return identifier, False
            except (OSError, ValueError, TypeError, KeyError, RuntimeError, subprocess.TimeoutExpired):
                return identifier, False

        # Complete the entire preflight before any shutdown. The main thread
        # keeps LAB_LOCK; worker threads perform only addressed native I/O.
        with ThreadPoolExecutor(max_workers=4, thread_name_prefix='lab-stop') as pool:
            try:
                inspected = list(pool.map(inspect_device, devices))
            except (OSError, ValueError, TypeError, KeyError, RuntimeError, subprocess.TimeoutExpired):
                return {'ok': False, 'reason': 'Não foi possível verificar todos os aparelhos selecionados. Nenhum desligamento foi iniciado.'}
            pending = [device for device in inspected if device[3] or device[1] is None]
            outcomes = list(pool.map(stop_device, pending))
        active_labs = {device[0] for device in inspected if device[3]}
        failed_labs = {identifier for identifier, ok in outcomes if not ok}
        results = [{'lab_id': identifier,
                    'state': 'failed' if identifier in failed_labs else 'stopped' if identifier in active_labs else 'inactive',
                    'reason': 'Confira os aparelhos deste lab e tente novamente.' if identifier in failed_labs else ''}
                   for identifier in identifiers]
        return {'ok': True, 'results': results, 'stopped': sum(item['state'] == 'stopped' for item in results),
                'inactive': sum(item['state'] == 'inactive' for item in results),
                'failed': sum(item['state'] == 'failed' for item in results)}
    finally:
        LAB_LOCK.release()


def configure_graphics(identifier):
    # New AVD userdata is independent; only validated graphics preferences are copied.
    avd_root = Path(os.environ.get('ANDROID_AVD_HOME', str(Path.home() / '.android/avd')))
    source = avd_root / 'huntmob_api35_arm64.avd/config.ini'
    target = avd_root / (identifier + '.avd/config.ini')
    if not target.exists():
        return
    values = {}
    if source.exists():
        for line in source.read_text().splitlines():
            if '=' in line:
                key, value = line.split('=', 1)
                if key in {'hw.gpu.enabled', 'hw.gpu.mode'}:
                    values[key] = value
    lines = target.read_text().splitlines()
    lines = [line for line in lines if line.split('=', 1)[0] not in values]
    target.write_text('\n'.join(lines + [key + '=' + value for key, value in values.items()]) + '\n')


def network_store():
    identifier = current().get('id')
    return root() / identifier / 'network.json' if identifier and identifier != 'huntmob_api35_arm64' else Path.home() / '.huntmob/run/network.json'


def change_root_profile(worker, mode, *, expected_lab_id=None):
    if not LAB_LOCK.acquire(blocking=False):
        return {'ok': False, 'reason': 'Another lab operation is in progress'}
    try:
        if expected_lab_id is not None and current().get('id') != expected_lab_id:
            return {'ok': False, 'reason': 'O laboratório selecionado mudou. Abra o controle Root novamente.'}
        return _change_root_profile(worker, mode)
    finally:
        LAB_LOCK.release()


def _change_root_profile(worker, mode):
    import hashlib
    from .android_worker import AndroidWorker, _run, PACKAGE_ID
    if mode not in {'root', 'stock'}:
        return {'ok': False, 'reason': 'Invalid root profile'}
    source = current()
    if not source:
        return {'ok': False, 'reason': 'Crie um laboratório primeiro.'}
    if source.get('root_mode', 'root') == mode:
        return {'ok': True, 'lab': source, 'root_verification': worker.root_status()}
    target = AndroidWorker(worker.sdk, root_mode=mode, android_api=source.get('android_api',35))
    if not target.prerequisites().get('ready'):
        return {'ok': False, 'reason': 'Imagem do perfil ausente. Prepare o runtime deste perfil antes da troca.', 'required_package': target.package}
    group = source.get('profile_group', source['id'])
    existing = next((item for item in inventory()['labs'] if item.get('profile_group', item['id']) == group and item.get('root_mode', 'root') == mode and item.get('android_api',35)==source.get('android_api',35)), None)
    if existing:
        worker.clear_proxy()
        resumed = resume_lab(worker, existing['id'])
        if resumed.get('ok') and existing.get('package_id'):
            launched = AndroidWorker(worker.sdk, avd_name=existing['id']).launch_app(existing['package_id'])
            return {**resumed, **launched}
        return resumed
    package = source.get('package_id', '')
    apks = []
    if package:
        if not PACKAGE_ID.fullmatch(package):
            return {'ok': False, 'reason': 'Invalid package'}
        listing = _run((str(worker.sdk.adb), '-s', worker.serial, 'shell', 'pm', 'path', package), timeout=10)
        locations = listing.stdout.splitlines()
        if listing.returncode or not 1 <= len(locations) <= 128 or len(set(locations)) != len(locations) or any(not re.fullmatch(r'package:/data/app/[^\s\x00]+\.apk', path) or '..' in path.split('/') for path in locations):
            return {'ok': False, 'reason': 'Não foi possível localizar o conjunto completo de APKs. Perfil atual preservado.'}
        bases = [path for path in locations if path.endswith('/base.apk')]
        if len(bases) != 1:
            return {'ok': False, 'reason': 'APK base não identificado. Perfil atual preservado.'}
        locations = bases + [path for path in locations if path not in bases]
        folder = root() / source['id'] / ('profile-apks-' + uuid4().hex)
        folder.mkdir(parents=True, mode=0o700)
        for index, remote in enumerate(locations):
            apk = folder / ('base.apk' if not index else f'split-{index}.apk')
            pulled = _run((str(worker.sdk.adb), '-s', worker.serial, 'pull', remote[8:], str(apk)), timeout=60)
            if pulled.returncode or not apk.is_file() or not apk.stat().st_size:
                return {'ok': False, 'reason': 'Não foi possível preservar todos os APKs. Perfil atual preservado.'}
            apk.chmod(0o600); apks.append(apk)
        if hashlib.sha256(apks[0].read_bytes()).hexdigest() != source.get('apk_sha256'):
            return {'ok': False, 'reason': 'Hash do APK divergente. Perfil atual preservado.'}
        manifest = [{'file': path.name, 'sha256': hashlib.sha256(path.read_bytes()).hexdigest(), 'size': path.stat().st_size} for path in apks]
        (folder / 'manifest.json').write_text(json.dumps({'package_id': package, 'apks': manifest}))
        (folder / 'manifest.json').chmod(0o600)
    source = {**source, 'profile_group': group, 'root_mode': source.get('root_mode', 'root')}
    save(source)
    worker.clear_proxy()
    result = create_lab(worker, package, source.get('apk_sha256', ''), root_mode=mode, profile_group=group, engagement=source.get('engagement',''), android_api=source.get('android_api',35))
    if result.get('ok') and apks:
        installed = AndroidWorker(worker.sdk, avd_name=result['lab']['id']).install_apk_set(apks, package, legacy_sdk=True)
        if installed.get('installed'):
            return {**installed, 'lab': result['lab']}
        restored = resume_lab(AndroidWorker(worker.sdk, avd_name=result['lab']['id']), source['id'])
        return {**installed, 'source_restored': restored.get('ok') is True, 'reason': installed.get('reason', 'Instalação falhou.') + (' Perfil anterior retomado.' if restored.get('ok') else ' Retome o perfil anterior na lista de labs.')}
    if not result.get('ok') and current().get('id') != source['id']:
        restored = resume_lab(AndroidWorker(worker.sdk, avd_name=current()['id']), source['id'])
        return {**result, 'source_restored': restored.get('ok') is True}
    return result

