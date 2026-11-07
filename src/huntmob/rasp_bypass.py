"""RASP kill-chain discovery and owner-lab in-memory neutralization.

Static pass parses arm64-v8a ELF images inside the authorized APK only — the
APK is never modified — and lists native call sites whose neutralization
respects the return flow: call sites of hubs that reach an in-image kill
syscall, the imported abort (via .rela.plt mapping), or a named panic
symbol. Every candidate carries the exact bytes expected at that address,
so nothing is patched blind.

Dynamic pass supervises the lab package from the host over ADB: it derives
the load bias of each process from /proc/<pid>/maps, verifies the expected
bytes through /proc/<pid>/mem with su, writes a 4-byte NOP (copy-on-write
memory) and requires continuous survival across the watch window before a
pass. Relaunched processes — including children forked from zygote — are
picked up by pid polling within about a second.

All operations stay inside an owned lab with a bound package and explicit
approval: the lab-modify lane of the script catalog.
"""
import hashlib
import json
import os
import re
import struct
import subprocess
import tempfile
import threading
import time
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

from .android_worker import _run
from .lab_sessions import current, root

# arm64 encodings decoded here (little-endian words):
#   bl        0x94000000 | imm26
#   svc #0    0xd4000001
#   add imm   sf=1,op=0,S=0,100010 (0x91<<24); rd must be x0 for the prep probe
#   movz x8   opc=10 100101 00, hw=00, rd must be x8
NOP_BYTES = (0xd503201f).to_bytes(4, 'little')
BL_OP, BL_MASK = 0x94000000, 0xfc000000
SVC_OP = 0xd4000001
ADD_PREP_OP, ADD_PREP_MASK = 0x91000000, 0xff800000
MOVZ_OP, MOVZ_MASK = 0xd2800000, 0xffe00000
KILL_SYSCALLS = {129: 'kill', 130: 'tkill', 131: 'tgkill'}

MAX_SO_BYTES = 48 * 1024 * 1024
MAX_SO_FILES = 32
MAX_CANDIDATES = 256
MAX_HUBS = 5000
BODY_STEP = 0x2000
MIN_CALLERS = 2
MAX_SMALL_HUB = 64
REMOTE_DIR = '/data/local/tmp/huntmob-rasp'
PULL_TIMEOUT = 180

MAP_LINE = re.compile(r'^([0-9a-f]+)-([0-9a-f]+) (\S+) ([0-9a-f]+) \S+ \S+ *(.*)$', re.M)
JOB_RE = re.compile(r'rasp_[a-f0-9]{32}')


def _signed(word):
    return word - (1 << 26) if word & (1 << 25) else word


def _loads(blob):
    """PT_LOAD slices of an ELF64 little-endian arm64 image."""
    if blob[:4] != b'\x7fELF' or blob[4:7] != b'\x02\x01\x01':
        raise ValueError('não é ELF64 little-endian')
    if struct.unpack_from('<H', blob, 0x12)[0] != 0xb7:
        raise ValueError('não é arm64')
    phoff = struct.unpack_from('<Q', blob, 0x20)[0]
    phentsize, phnum = struct.unpack_from('<HH', blob, 0x36)
    loads = []
    for index in range(phnum):
        base = phoff + index * phentsize
        if base + 56 > len(blob):
            break
        p_type, p_flags = struct.unpack_from('<II', blob, base)
        if p_type != 1:
            continue
        offset, vaddr = struct.unpack_from('<QQ', blob, base + 8)
        filesz = struct.unpack_from('<Q', blob, base + 32)[0]
        loads.append({'offset': offset, 'vaddr': vaddr, 'filesz': filesz, 'flags': p_flags})
    if not loads:
        raise ValueError('ELF sem segmentos')
    return loads


def _sections(blob):
    shoff = struct.unpack_from('<Q', blob, 0x28)[0]
    shentsize, shnum, shstrndx = struct.unpack_from('<HHH', blob, 0x3a)
    raw = []
    for index in range(shnum):
        base = shoff + index * shentsize
        if base + 64 > len(blob):
            break
        name_idx, kind = struct.unpack_from('<II', blob, base)
        addr, offset, size = struct.unpack_from('<QQQ', blob, base + 16)
        link, _info = struct.unpack_from('<II', blob, base + 40)
        entsize = struct.unpack_from('<Q', blob, base + 56)[0]
        raw.append({'index': index, 'name_idx': name_idx, 'type': kind, 'addr': addr,
                    'offset': offset, 'size': size, 'link': link, 'entsize': entsize, 'name': ''})
    if not raw:
        return raw, {}
    if shstrndx < len(raw):
        names = blob[raw[shstrndx]['offset']:raw[shstrndx]['offset'] + raw[shstrndx]['size']]
        for section in raw:
            if 0 <= section['name_idx'] < len(names):
                end = names.find(b'\0', section['name_idx'])
                section['name'] = names[section['name_idx']:end if end > 0 else len(names)].decode('latin-1')
    return raw, {section['name']: section for section in raw}


def _dynsym_ordered(blob, sym, strtab):
    """Dynsym entries in symbol-index order (needed by relocation mapping)."""
    table = blob[sym['offset']:sym['offset'] + sym['size']]
    names = blob[strtab['offset']:strtab['offset'] + strtab['size']]
    ordered = []
    for index in range(sym['size'] // 24):
        base = index * 24
        if base + 24 > len(table):
            break
        name_idx = struct.unpack_from('<I', table, base)[0]
        value = struct.unpack_from('<Q', table, base + 8)[0]
        end = names.find(b'\0', min(name_idx, len(names) - 1))
        name = (names[name_idx:end if end > 0 else None].decode('latin-1', 'replace')
                if 0 <= name_idx < len(names) else '')
        ordered.append({'name': name, 'value': value})
    return ordered


def _abort_stubs(blob, sections, dynsym):
    """Direct abort export or the PLT stub of the imported abort."""
    direct = [item['value'] for item in dynsym if item['name'] == 'abort' and item['value']]
    rela = sections.get('.rela.plt')
    plt = sections.get('.plt')
    if rela is None or plt is None or rela['type'] != 4:
        return sorted(set(direct))
    index = next((i for i, item in enumerate(dynsym) if item['name'] == 'abort'), None)
    if index is None:
        return sorted(set(direct))
    table = blob[rela['offset']:rela['offset'] + rela['size']]
    slots = [struct.unpack_from('<Q', table, entry * 24 + 8)[0] >> 32
             for entry in range(rela['size'] // 24)
             if entry * 24 + 16 <= len(table)]
    if index not in slots:
        return sorted(set(direct))
    entsize = plt['entsize'] or 16
    stub = plt['addr'] + 32 + slots.index(index) * entsize
    return sorted(set(direct + [stub + offset * entsize for offset in (0, 1)]))


class _CodeMap:
    """vaddr/file-offset translation and instruction reads for one image."""

    def __init__(self, blob, execs):
        self.blob = blob
        self.execs = execs

    def word(self, vaddr):
        for area in self.execs:
            if area['vaddr'] <= vaddr < area['vaddr'] + area['filesz']:
                base = area['offset'] + (vaddr - area['vaddr'])
                if base + 4 > len(self.blob):
                    return None
                return int.from_bytes(self.blob[base:base + 4], 'little')
        return None

    def offset(self, vaddr):
        for area in self.execs:
            if area['vaddr'] <= vaddr < area['vaddr'] + area['filesz']:
                base = area['offset'] + (vaddr - area['vaddr'])
                return base if base + 4 <= len(self.blob) else None
        return None

    def inside(self, vaddr):
        return any(area['vaddr'] <= vaddr < area['vaddr'] + area['filesz'] for area in self.execs)


def analyze_elf(name, blob):
    """Static kill-chain analysis for one arm64 .so image. Bounded, stdlib only."""
    report = {'path': name, 'size': len(blob), 'candidates': [], 'sinks': [],
              'panic_symbols': [], 'skipped': ''}
    if len(blob) > MAX_SO_BYTES:
        report['skipped'] = 'imagem acima do limite de varredura'
        return report
    try:
        loads = _loads(blob)
    except ValueError as error:
        report['skipped'] = str(error)
        return report
    execs = [item for item in loads if item['flags'] & 1]
    if not execs:
        report['skipped'] = 'sem segmento executável'
        return report
    code = _CodeMap(blob, execs)

    sites, callers, sinks = [], {}, []
    for area in execs:
        for i in range(0, area['filesz'] // 4 * 4, 4):
            base = area['offset'] + i
            if base + 4 > len(blob):
                break
            w = int.from_bytes(blob[base:base + 4], 'little')
            vaddr = area['vaddr'] + i
            if (w & BL_MASK) == BL_OP:
                target = vaddr + _signed(w & 0x03ffffff) * 4
                if code.inside(target):
                    sites.append({'vaddr': vaddr, 'target': target})
                    callers[target] = callers.get(target, 0) + 1
            elif w == SVC_OP:
                syscall = None
                for back in range(1, 9):
                    probe = code.word(vaddr - back * 4)
                    if probe is not None and (probe & MOVZ_MASK) == MOVZ_OP and probe & 0x1f == 8:
                        imm16 = (probe >> 5) & 0xffff
                        if imm16 in KILL_SYSCALLS:
                            syscall = KILL_SYSCALLS[imm16]
                        break
                if syscall:
                    sinks.append({'vaddr': vaddr, 'syscall': syscall})

    report['sha256'] = hashlib.sha256(blob).hexdigest()
    report['sinks'] = sinks[:24]

    try:
        raw, named = _sections(blob)
        sym = next((item for item in raw if item['name'] == '.dynsym' and item['type'] == 11), None)
        dynsym = _dynsym_ordered(blob, sym, named['.dynstr']) if sym and '.dynstr' in named else []
        aborts = _abort_stubs(blob, named, dynsym)
    except (ValueError, IndexError, struct.error):
        dynsym, aborts = [], []

    panic_by_address = {}
    for symbol in dynsym:
        if 'panic' not in symbol['name'].lower() or not symbol['value'] or not code.inside(symbol['value']):
            continue
        panic_by_address[symbol['value']] = symbol['name']
    report['panic_symbols'] = sorted(set(panic_by_address.values()))[:8]

    starts = sorted(target for target in callers if code.inside(target))
    by_target = {}
    for site in sites:
        by_target.setdefault(site['target'], []).append(site)

    def body_calls(target):
        cached = body_cache.get(target)
        if cached is not None:
            return cached
        later = [item for item in starts if item > target]
        end = min(later[0] if later else target + BODY_STEP, target + BODY_STEP)
        words = []
        here = target
        while here < end:
            w = code.word(here)
            if w is None:
                break
            words.append((here, w))
            here += 4
        body_cache[target] = words
        return words

    body_cache = {}

    budget = {'nodes': 240}

    def kill_depth(fn, limit=4):
        """Min hop count to a kill path: a kill svc inside a reachable body,
        or a bl whose target lies in the imported/exported abort landing.
        BFS is bounded so a huge hub cannot blow the scan up."""
        frontier, seen = [(fn, 1)], {fn}
        while frontier:
            node, depth = frontier.pop(0)
            if depth > limit:
                break
            for site, w in body_calls(node)[:2048]:
                if w == SVC_OP:
                    return depth
                if (w & BL_MASK) == BL_OP:
                    reachable = site + _signed(w & 0x03ffffff) * 4
                    if any(abs(reachable - abort) <= 32 for abort in aborts):
                        return depth
                    if depth < limit and reachable not in seen and budget['nodes'] > 0:
                        seen.add(reachable)
                        budget['nodes'] -= 1
                        frontier.append((reachable, depth + 1))
        return None

    def prep_site(vaddr):
        """Immediate or one-back add x0, xN, #imm payload for a panic call."""
        for back in (1, 2):
            w = code.word(vaddr - back * 4)
            if w is not None and (w & ADD_PREP_MASK) == ADD_PREP_OP and w & 0x1f == 0:
                return True
        return False

    candidates = []
    small_hubs = [(target, count) for target, count in callers.items() if MIN_CALLERS <= count <= MAX_SMALL_HUB]
    hubs = sorted(small_hubs, key=lambda item: (item[1], item[0]))[:MAX_HUBS]
    for target, count in hubs:
        if not code.inside(target):
            continue
        budget['nodes'] = 240
        depth = kill_depth(target)
        if depth is None:
            continue
        hub_sites = sorted(by_target.get(target, []), key=lambda item: item['vaddr'])
        prepped = sum(1 for site in hub_sites if prep_site(site['vaddr']))
        if prepped * 2 < count:
            continue
        symbol = panic_by_address.get(target)
        if symbol:
            kind, confidence = 'panic_symbol', 'HIGH'
        else:
            kind, confidence = 'panic_call', 'HIGH' if prepped == count else 'MED'
        listed = 0
        for site in hub_sites:
            if listed >= MAX_CANDIDATES:
                break
            base = code.offset(site['vaddr'])
            if base is None or not prep_site(site['vaddr']):
                continue
            listed += 1
            candidates.append({'kind': kind, 'confidence': confidence, 'so_path': name,
                               'vaddr': site['vaddr'], 'file_offset': base,
                               'target_vaddr': target, 'callers': count,
                               'sink': depth, 'bytes_hex': blob[base:base + 4].hex()})

    def _rank(item):
        return (item['confidence'] == 'MED',
                item.get('sink') if isinstance(item.get('sink'), int) else 9,
                item.get('vaddr'))

    report['candidates'] = sorted(candidates, key=_rank)[:MAX_CANDIDATES]
    return report


def scan_apks(paths):
    """Scan every arm64-v8a native library inside pulled APK files."""
    binaries = []
    seen = set()
    for path in paths:
        try:
            with zipfile.ZipFile(path) as archive:
                names = [item.filename for item in archive.infolist()
                         if item.filename.startswith('lib/arm64-v8a/')
                         and item.filename.endswith('.so') and not item.is_dir()]
        except (OSError, zipfile.BadZipFile, ValueError):
            continue
        for name in sorted(names)[:MAX_SO_FILES]:
            if name in seen:
                continue
            seen.add(name)
            try:
                with zipfile.ZipFile(path) as archive:
                    blob = archive.read(name)
            except (OSError, zipfile.BadZipFile, KeyError, RuntimeError):
                continue
            binaries.append(analyze_elf(name, blob))
    flagged = [item for item in binaries if item['candidates']]
    summary = (f'{len(flagged)} de {len(binaries)} bibliotecas arm64 com cadeia de encerramento listada em vermelho.'
               if binaries else 'Nenhuma biblioteca arm64 encontrada neste APK.')
    return {'binaries': binaries, 'summary': summary, 'android_abi': 'arm64-v8a'}


def _zip_data_offset(path, entry):
    """File offset of an entry's stored data inside the APK plus compression."""
    with open(path, 'rb') as stream:
        with zipfile.ZipFile(path) as archive:
            info = archive.getinfo(entry)
        stream.seek(info.header_offset)
        header = stream.read(30)
    if len(header) < 30 or struct.unpack_from('<I', header, 0)[0] != 0x04034b50:
        raise ValueError('Cabeçalho local do APK ilegível.')
    name_len, extra_len = struct.unpack_from('<HH', header, 26)
    compression = struct.unpack_from('<H', header, 8)[0]
    return info.header_offset + 30 + name_len + extra_len, compression


def bias_guesses(maps_text, plan):
    """Load-bias candidates: any apk-relative map row holding the entry byte
    offset yields bias = start + (zipoff - row.offset)."""
    zipoff = plan['zipoff']
    wanted = None if zipoff == 0 else {plan['apk_name']}
    guesses = []
    for match in MAP_LINE.finditer(maps_text):
        start, end = int(match.group(1), 16), int(match.group(2), 16)
        offset = int(match.group(4), 16)
        name = os.path.basename(match.group(5).strip())
        if (wanted is None and not name.endswith('.so')) or (wanted and name not in wanted):
            continue
        if offset <= zipoff < offset + (end - start):
            guess = start + (zipoff - offset)
            if guess > 0:
                guesses.append(guess)
    return sorted(set(guesses))


def _plans_with_candidates(apk_files, binaries):
    """Bind mappable plans to the paths whose candidates were detected.
    apk_files entries are (local_path, device_path) pairs — the map rows on
    the device carry the device's file name, not the local pull name."""
    wanted_paths = {binary['path'] for binary in binaries if binary.get('candidates')}
    plans = []
    for local_path, device_path in apk_files:
        try:
            with zipfile.ZipFile(local_path) as archive:
                entries = [item.filename for item in archive.infolist()
                           if item.filename in wanted_paths and not item.is_dir()]
        except (OSError, zipfile.BadZipFile, ValueError):
            continue
        for entry in sorted(entries)[:MAX_SO_FILES]:
            try:
                zipoff, compression = _zip_data_offset(local_path, entry)
            except (OSError, ValueError, zipfile.BadZipFile):
                continue
            plans.append({'apk_name': os.path.basename(device_path), 'so_path': entry,
                          'zipoff': zipoff, 'mapped': compression == 0,
                          'extracted_only': compression != 0})
    return plans


def _flat_units(binaries, plans):
    units = []
    for binary in binaries:
        plan = next((item for item in plans if item['so_path'] == binary['path']), None)
        if plan is None:
            continue
        for candidate in binary.get('candidates', []):
            units.append({**candidate, **plan})
    return units


class RaspController:
    """Per-lab controller: synchronous scan, asynchronous supervised execute."""

    def __init__(self, workspace_id=None, device_id=None):
        self.workspace_id, self.device_id = workspace_id, device_id
        self.lock = threading.RLock()
        self.operation_lock = threading.Lock()
        self.stop_flag = threading.Event()
        self.worker_thread = None
        self.receipt = None
        self.events = []
        self.scan = None
        self._bias_reported = {}
        self._bias_failed = set()

    def _context(self):
        from .dynamic_runtime import target_context
        return target_context(self.workspace_id, self.device_id)

    def _folder(self, lab_id=None):
        return root() / (lab_id or self._context().get('id'))

    def _persist(self, filename, value, lab_id=None):
        from .dynamic_runtime import private_json
        folder = self._folder(lab_id)
        folder.mkdir(parents=True, exist_ok=True, mode=0o700)
        private_json(folder / filename, value)

    def record(self, **payload):
        allowed = {'kind', 'so_path', 'vaddr', 'syscall', 'pid', 'phase', 'code', 'bias', 'callers', 'timeline'}
        cleaned = {key: value for key, value in payload.items()
                   if key in allowed and isinstance(value, (str, bool, int, float))}
        for key, value in list(cleaned.items()):
            if isinstance(value, str):
                cleaned[key] = value[:160]
        with self.lock:
            if not self.receipt:
                return
            event = {'at': datetime.now(timezone.utc).isoformat(), 'job_id': self.receipt['id'], **cleaned}
            self.events.append(event)
            folder = root() / self.receipt['lab_id']
            with os.fdopen(os.open(folder / (self.receipt['id'] + '.jsonl'),
                                   os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600), 'a') as output:
                output.write(json.dumps(event, ensure_ascii=False) + '\n')

    # -- scan ------------------------------------------------------------

    def scan_action(self, payload):
        from .dynamic_runtime import scope
        lab = scope(payload.get('package_id'), self.workspace_id, self.device_id)
        pulled = self._pull_and_scan(lab)
        result = {**pulled['report'], 'ok': True, 'package_id': lab['package_id'],
                  'apk_sha256': lab['apk_sha256'], 'plans_mappable': len(pulled['plans'])}
        with self.lock:
            self.scan = {**pulled['report'], 'ok': True, 'package_id': lab['package_id'],
                         'apk_sha256': lab['apk_sha256'], 'plans': pulled['plans']}
        self._persist('rasp_scan.json', {key: value for key, value in self.scan.items() if key != 'plans'},
                      lab['id'])
        self.record(kind='phase', code='scan_complete', phase='scan')
        return result

    def _pull_and_scan(self, lab):
        """Pull installed APK splits once; scan binaries and build runtime plans."""
        from .dynamic_runtime import target_worker
        worker = target_worker(lab)
        if worker.status().get('state') != 'device':
            raise ValueError('Android autorizado não está online.')
        if not worker.root_status().get('root_available'):
            raise ValueError('Varredura e bypass de cadeias de encerramento exigem root no lab (lab-modify).')
        command = (str(worker.sdk.adb), '-s', worker.serial)
        listing = _run(command + ('shell', 'pm', 'path', lab['package_id']), timeout=15)
        remotes = [line.removeprefix('package:').strip() for line in listing.stdout.splitlines()
                   if line.startswith('package:')]
        if listing.returncode or not remotes:
            raise ValueError('App autorizado não está instalado neste lab.')
        apk_files = []
        with tempfile.TemporaryDirectory(prefix='huntmob-rasp-') as directory:
            for index, remote in enumerate(remotes[:8]):
                archive = Path(directory) / (f'split-{index}.apk')
                got = _run(command + ('pull', remote, str(archive)), timeout=PULL_TIMEOUT)
                if got.returncode or not archive.is_file():
                    continue
                if index == 0 and hashlib.sha256(archive.read_bytes()).hexdigest() != lab.get('apk_sha256'):
                    raise ValueError('O APK instalado mudou; selecione o app novamente.')
                apk_files.append((archive, remote))
            if not apk_files:
                raise ValueError('Nenhum APK foi copiado do device.')
            report = scan_apks([str(local) for local, _remote in apk_files])
            plans = _plans_with_candidates(apk_files, report['binaries'])
        return {'report': report, 'plans': plans}

    # -- execute ---------------------------------------------------------

    def execute_action(self, payload):
        from .dynamic_runtime import scope
        if not self.operation_lock.acquire(blocking=False):
            return {'ok': False, 'reason': 'Já existe uma execução de bypass em andamento.'}
        try:
            lab = scope(payload.get('package_id'), self.workspace_id, self.device_id)
            if lab.get('root_mode', 'root') != 'root':
                return {'ok': False, 'reason': 'Bypass in-memory exige laboratório com root (lab-modify).'}
            watch = payload.get('watch_seconds')
            watch = watch if type(watch) is int and 5 <= watch <= 300 else 30
            with self.lock:
                if self.receipt and self.receipt.get('state') in {'running', 'starting'}:
                    return {'ok': False, 'reason': 'Pare a execução atual antes de iniciar outra.'}
                self.receipt = self._new_receipt(lab, watch)
                self.events = []
                self.stop_flag.clear()
                self.flush()
            thread = threading.Thread(target=self._flow, name='huntmob-rasp', daemon=True)
            self.worker_thread = thread
            thread.start()
            return {'ok': True, 'receipt': self.receipt}
        finally:
            self.operation_lock.release()

    def _new_receipt(self, lab, watch):
        from .dynamic_runtime import target_worker
        worker = target_worker(lab)
        return {'id': 'rasp_' + uuid4().hex, 'lab_id': lab['id'], 'package_id': lab['package_id'],
                'apk_sha256': lab['apk_sha256'], 'engagement': lab.get('engagement'),
                'root_mode': lab.get('root_mode', 'root'), 'watch_seconds': watch,
                'android_api': worker.android_api, 'android_abi': 'arm64-v8a',
                'started_at': datetime.now(timezone.utc).isoformat(), 'started_epoch': time.time(),
                'state': 'starting', 'phase': 'prepare', 'finding_status': 'not_assessed',
                'workspace_id': lab.get('workspace_id', lab['id']), 'device_id': lab['id'],
                'serial': worker.serial, 'pids': [], 'first_patch_at': None, 'passed_at': None,
                'reason_code': '', 'binaries': [], 'candidates_count': 0}

    def flush(self):
        with self.lock:
            receipt = dict(self.receipt or {})
            events = self.events[-400:]
        if receipt:
            self._persist('rasp.json', {**receipt, 'events': events}, receipt.get('lab_id'))

    def stop(self):
        with self.lock:
            receipt = self.receipt
        if not receipt or receipt.get('state') not in {'running', 'starting'}:
            return {'ok': True, 'state': (self.receipt or {}).get('state', 'idle')}
        self.stop_flag.set()
        thread = self.worker_thread
        self.worker_thread = None
        if thread and thread.is_alive():
            thread.join(timeout=10)
        self.flush()
        with self.lock:
            return {'ok': True, 'state': self.receipt.get('state') if self.receipt else 'stopped'}

    def snapshot(self):
        with self.lock:
            receipt = self.receipt
            events = self.events[-250:]
            scan = self.scan
        lab_id = None
        try:
            lab_id = self._context().get('id')
        except (ValueError, OSError):
            pass
        if receipt is not None and lab_id is not None and receipt['lab_id'] != lab_id:
            receipt, events, scan = None, [], None
        if receipt is None and lab_id:
            try:
                saved = json.loads((self._folder(lab_id) / 'rasp.json').read_text())
                if saved.get('state') in {'running', 'starting'}:
                    saved['state'] = 'interrupted'
                if not JOB_RE.fullmatch(str(saved.get('id', ''))):
                    raise ValueError('registro inválido')
                events = saved.pop('events', [])
                receipt = saved
            except (OSError, ValueError):
                receipt = None
        return {'ok': True, 'state': receipt.get('state', 'idle') if receipt else 'idle',
                'receipt': receipt, 'events': events,
                'scan': scan if scan is not None else self._scan_from_disk(lab_id)}

    def _scan_from_disk(self, lab_id):
        if lab_id is None:
            return {'ok': False, 'summary': 'Selecione o lab autorizado.'}
        try:
            return json.loads((self._folder(lab_id) / 'rasp_scan.json').read_text())
        except (OSError, ValueError):
            return {'ok': False, 'summary': 'Nenhuma varredura de binários nesta sessão. Clique em Analisar binários.'}

    # -- runtime ---------------------------------------------------------

    def _flow(self):
        try:
            self._run_flow()
            with self.lock:
                if self.receipt and self.receipt.get('state') in {'running', 'starting'}:
                    self.receipt['state'] = 'passed'
                    self.receipt['passed_at'] = datetime.now(timezone.utc).isoformat()
                    self.record(kind='verdict', code='passed')
        except _Abort as code:
            if self.stop_flag.is_set():
                self._final('stopped', 'aborted')
            else:
                self._final('failed', str(code))
        except (ValueError, OSError, subprocess.TimeoutExpired) as error:
            self.record(kind='error', code=type(error).__name__)
            self._final('failed', 'runtime_error')
        except BaseException as error:
            self._final('failed', 'unexpected_' + type(error).__name__)
        finally:
            self.flush()

    def _final(self, state, code, pending=None):
        with self.lock:
            if self.receipt is None:
                return
            self.receipt['state'] = state
            self.receipt['reason_code'] = code
            self.receipt['ended_at'] = datetime.now(timezone.utc).isoformat()
            self.receipt['ended_epoch'] = time.time()
            if pending:
                self.receipt['pending_items'] = pending
        self.record(kind='verdict', code=code)
        self.flush()

    def _run_flow(self):
        from .dynamic_runtime import target_worker
        with self.lock:
            receipt = self.receipt
            if not receipt:
                return
            receipt['state'] = 'running'
            receipt['reason_code'] = 'passed'
            package, watch = receipt['package_id'], receipt['watch_seconds']
        lab = self._context()
        self.record(kind='phase', code='prepare')
        worker = target_worker(lab)
        command = (str(worker.sdk.adb), '-s', worker.serial)
        if not worker.root_status().get('root_available'):
            raise ValueError('root indisponível no lab')
        self.record(kind='phase', code='pulling_apk')
        pulled = self._pull_and_scan(lab)
        units = _flat_units(pulled['report']['binaries'], pulled['plans'])
        with self.lock:
            if self.receipt is None or self.receipt.get('state') not in {'running', 'starting'}:
                self._abandon('stopped')
                return
            self.receipt['binaries'] = pulled['report']['binaries']
            self.receipt['candidates_count'] = len(units)
        self._persist('rasp_scan.json', {**pulled['report'], 'ok': True, 'package_id': package,
                                         'apk_sha256': lab['apk_sha256']}, lab['id'])
        if not units:
            self.record(kind='verdict', code='no_candidates')
            raise _Abort('no_candidates')
        _run(command + ('shell', 'mkdir', '-p', REMOTE_DIR), timeout=10)
        _run(command + ('shell', 'rm', '-f', REMOTE_DIR + '/nop.bin'), timeout=10)
        with tempfile.TemporaryDirectory(prefix='huntmob-nop-') as directory:
            local = Path(directory) / 'nop.bin'
            local.write_bytes(NOP_BYTES)
            pushed = _run(command + ('push', str(local), REMOTE_DIR + '/nop.bin'), timeout=20)
        if pushed.returncode:
            raise _Abort('nop_push_failed')
        self.record(kind='phase', code='relaunch')
        self._grant_runtime_permissions(command, package)
        started_all = time.time()
        # Attempt plans: the top-ranked window first, then kill-depth hub classes
        # (RASP decisions usually land on dedicated panic machinery: few callers,
        # all-prep, deeper chain), then the direct-abort class and every candidate.
        deep = [unit for unit in units if isinstance(unit.get('sink'), int) and unit['sink'] >= 3]
        direct = [unit for unit in units if isinstance(unit.get('sink'), int) and unit['sink'] in (1, 2)]
        plans = [units[:2], units[:4], deep, direct, units]
        previous = None
        for attempt, active in enumerate(plans, start=1):
            if not active or active is previous or active == previous:
                continue
            previous = active
            self.record(kind='phase', code='attempt', phase=f'attempt{attempt}',
                        timeline=str(len(active)))
            if self.stop_flag.is_set():
                self._abandon('stopped')
                return
            _run(command + ('shell', 'am', 'force-stop', package), timeout=15)
            if not self._launch(command, package):
                raise _Abort('launch_failed')
            if time.time() - started_all > watch * len(plans) + 90:
                raise _Abort('watch_expired')
            outcome, pending = _supervise(self, command, package, active, watch)
            if outcome == 'pass':
                with self.lock:
                    if self.receipt and pending:
                        self.receipt['pending_items'] = pending
                return
            if outcome == 'stuck':
                self._final('stuck', 'ui_stuck', pending)
                return
            if self.stop_flag.is_set():
                self._abandon('stopped')
                return
            if outcome == 'no_patch':
                raise _Abort('no_patch')
            time.sleep(0.5)
        raise _Abort('all_attempts_failed')

    def _grant_runtime_permissions(self, command, package):
        """Pre-grant dangerous permissions with root so the MAD wrapper is not
        parked on runtime-permission dialogs when the supervised window starts."""
        grantable = {'android.permission.POST_NOTIFICATIONS', 'android.permission.ACCESS_FINE_LOCATION',
                     'android.permission.ACCESS_COARSE_LOCATION', 'android.permission.ACCESS_BACKGROUND_LOCATION',
                     'android.permission.CAMERA', 'android.permission.CALL_PHONE', 'android.permission.READ_PHONE_STATE',
                     'android.permission.READ_CALL_LOG', 'android.permission.RECORD_AUDIO',
                     'android.permission.READ_EXTERNAL_STORAGE', 'android.permission.WRITE_EXTERNAL_STORAGE',
                     'android.permission.READ_CONTACTS', 'android.permission.WRITE_CONTACTS',
                     'android.permission.GET_ACCOUNTS', 'android.permission.READ_SMS', 'android.permission.RECEIVE_SMS',
                     'android.permission.SEND_SMS', 'android.permission.ACTIVITY_RECOGNITION',
                     'android.permission.BLUETOOTH_SCAN', 'android.permission.BLUETOOTH_CONNECT',
                     'android.permission.NEARBY_WIFI_DEVICES', 'android.permission.READ_MEDIA_IMAGES',
                     'android.permission.READ_MEDIA_VIDEO', 'android.permission.READ_MEDIA_AUDIO'}
        dump = _run(command + ('shell', 'dumpsys', 'package', package), timeout=15)
        if dump.returncode:
            return
        requested, granted = set(), set()
        in_section = False
        for line in dump.stdout.splitlines():
            stripped = line.strip()
            if stripped.startswith('requested permissions:'):
                in_section = True
                continue
            if in_section:
                if not stripped or stripped.endswith(':'):
                    in_section = False
                    continue
                perm = stripped.split()[-1]
                if perm.startswith('android.permission.'):
                    requested |= {perm}
            elif stripped.startswith('android.permission.') and 'granted=true' in stripped:
                granted |= {stripped.split()[0]}
        for perm in sorted(requested & grantable - granted):
            _run(command + ('shell', 'pm', 'grant', package, perm), timeout=10)
        self.record(kind='phase', code='permissions', timeline=str(len(requested)))

    def _launch(self, command, package):
        """Start the package's launcher activity; monkey is a fallback because
        some AVDs return nonzero exit codes from it."""
        resolved = _run(command + ('shell', 'cmd', 'package', 'resolve-activity', '--brief', package), timeout=15)
        lines = [line.strip() for line in str(resolved.stdout).strip().splitlines() if line.strip()]
        if not resolved.returncode and lines and lines[-1].startswith(package + '/'):
            started = _run(command + ('shell', 'am', 'start', '-n', lines[-1]), timeout=25)
            if started.returncode == 0:
                return True
        monkey = _run(command + ('shell', 'monkey', '-p', package, '1'), timeout=25)
        return monkey.returncode == 0

    def _abandon(self, state):
        with self.lock:
            if self.receipt:
                self.receipt['state'] = state

    def _patch_pid(self, command, pid, units):
        pid_int = int(pid) if re.fullmatch(r'\d+', pid or '') else 0
        maps_text = ''
        maps = _run(command + ('shell', f'su 0 cat /proc/{pid}/maps'), timeout=10)
        if not maps.returncode:
            maps_text = maps.stdout
        confirmed_bias = self._bias_reported.get(str(pid_int))
        applied = False
        for unit in units:
            if unit['bytes_hex'] == NOP_BYTES.hex() or unit.get('extracted_only'):
                continue
            for bias in bias_guesses(maps_text, unit):
                if self._read_mem(command, pid, bias) != b'\x7fELF':
                    continue
                if not confirmed_bias:
                    self._bias_reported[str(pid_int)] = bias
                    confirmed_bias = bias
                    self.record(kind='info', code='bias_confirmed', bias=bias, pid=pid_int)
                address = bias + int(unit['vaddr'])
                current = self._read_mem(command, pid, address)
                if current is None:
                    continue
                if current == NOP_BYTES:
                    applied = True
                    break
                if current != bytes.fromhex(unit['bytes_hex']):
                    self.record(kind='mismatch', so_path=unit['so_path'], vaddr=address,
                                pid=pid_int, bias=bias)
                    continue
                write = _run(command + ('shell',
                                        f'su 0 dd if={REMOTE_DIR}/nop.bin of=/proc/{pid}/mem bs=1 '
                                        f'seek={address} count=4 conv=notrunc 2>/dev/null'), timeout=10)
                confirmed = self._read_mem(command, pid, address)
                if write.returncode == 0 and confirmed == NOP_BYTES:
                    self.record(kind='patch', so_path=unit['so_path'], vaddr=address,
                                pid=pid_int, bias=bias, callers=unit.get('callers'))
                    applied = True
                    break
        if maps_text and not confirmed_bias and str(pid_int) not in self._bias_failed:
            self._bias_failed.add(str(pid_int))
            self.record(kind='phase', code='bias_search_failed', pid=pid_int)
        return applied

    def _read_mem(self, command, pid, address, count=4):
        result = _run(command + ('shell',
                                 f'su 0 dd if=/proc/{pid}/mem bs=1 skip={address} count={count} '
                                 f'2>/dev/null | od -An -tx1'), timeout=10)
        if result.returncode:
            return None
        text = ''.join(str(result.stdout).split())
        return bytes.fromhex(text) if re.fullmatch(r'[0-9a-f]+', text or '') else None


class _Abort(Exception):
    """Internal ctrl-flow so the thread builds a deterministic receipt."""


FOCUS_RE = re.compile(r'mCurrentFocus=Window\{(\S+) ([^}]+)\}')
PENDING_BY_KIND = {
    'permission-dialog': 'Dialog de permissões do Android aguardando ALLOW no device',
    'device-locked': 'Device trancado (Keyguard/NotificationShade): introduza o PIN lab antes de repetir',
    'boot-locked': 'Boot sem desbloqueio de usuário (FallbackHome/Settings): reinicie o lab e repita',
}


def _read_focus(command):
    """mCurrentFocus runtime snapshot: {hash, component} or {}."""
    result = _run(command + ('shell', 'dumpsys', 'window'), timeout=12)
    if result.returncode:
        return {}
    match = FOCUS_RE.search(result.stdout)
    if not match:
        return {'hash': None, 'component': ''}
    return {'hash': match.group(1), 'component': match.group(2).strip()}


def _focus_kind(component):
    low = (component or '').lower()
    if 'grantpermissionsactivity' in low or 'packageinstaller' in low or 'installconfirm' in low:
        return 'permission-dialog'
    if 'fallbackhome' in low or 'notificationshade' in low or 'keyguard' in low or 'settingshomepage' in low:
        return 'device-locked'
    return 'app'


def _supervise(controller, command, package, units, watch):
    """Poll pids, patch new ones and require survival of the watch window with
    UI progress evidence. Returns (outcome, pending) where outcome is
    'pass', 'stuck', 'died' or 'no_patch'."""
    started = time.time()
    first_patch = None
    seen_at = started
    patched = set()
    first_component = None
    last_component = None
    focus_at = 0.0
    last_pending = None
    pending = []
    while not controller.stop_flag.is_set() and time.time() - started < watch + 120:
        alive = _run(command + ('shell', 'pidof', package), timeout=10)
        pids = alive.stdout.split() or []
        now = time.time()
        if pids:
            seen_at = now
            with controller.lock:
                if controller.receipt:
                    controller.receipt['pids'] = pids[:4]
        elif first_patch:
            controller.record(kind='verdict', code='process_died')
            return 'died', pending
        elif now - seen_at > 12:
            controller.record(kind='verdict', code='launch_timeout')
            return 'no_patch', pending
        for pid in pids:
            if pid in patched:
                continue
            if controller._patch_pid(command, pid, units):
                patched.add(pid)
                if first_patch is None:
                    first_patch = now
                    controller.record(kind='phase', code='watch_window_started')
        gone = set(controller._bias_reported) - set(pids)
        for pid in gone:
            controller._bias_reported.pop(pid, None)
        if first_patch:
            with controller.lock:
                if controller.receipt:
                    controller.receipt['phase'] = 'watch'
            if now - focus_at >= 2.0:
                focus_at = now
                focus = _read_focus(command)
                component = focus.get('component', '')
                kind = _focus_kind(component)
                if _focus_kind(last_component) == 'app' and component and component != last_component and package in component:
                    if first_component is None:
                        first_component = component
                        last_component = component
                    else:
                        controller.record(kind='info', code='ui_progress')
                        first_component = first_component or component
                        last_component = component
                elif first_component is None and kind == 'app' and component:
                    first_component = component
                    last_component = component
                if kind in PENDING_BY_KIND and kind != last_pending:
                    last_pending = kind
                    pending.append(PENDING_BY_KIND[kind])
                    controller.record(kind='pending', code=kind)
        if first_patch and pids and now - first_patch >= watch:
            focus = _read_focus(command)
            component = focus.get('component', '')
            kind = _focus_kind(component)
            if kind == 'app' and component and first_component and component != first_component and package in component:
                return 'pass', pending
            pending.append(PENDING_BY_KIND.get(kind, (
                f'App sobreviveu ao bypass mas o foco permaneceu em {component or "nenhuma janela"} sem '
                'progresso de UI: onboarding próprio ou spinner do app ainda aguarda interação no lab')))
            controller.record(kind='verdict', code='ui_stuck')
            return 'stuck', pending
        time.sleep(0.25)
    if controller.stop_flag.is_set():
        return 'died', pending
    controller.record(kind='verdict', code='no_patch')
    return 'no_patch', pending

RASP = RaspController()
CONTROLLERS = {}
CONTROLLERS_LOCK = threading.Lock()


def controller_for(workspace_id=None, device_id=None):
    """Primary workstation uses the module controller; companion labs get one."""
    lab = current()
    if not workspace_id or not device_id or not lab.get('workspace_id'):
        return RASP
    key = (workspace_id, device_id)
    with CONTROLLERS_LOCK:
        if key not in CONTROLLERS:
            CONTROLLERS[key] = RaspController(workspace_id, device_id)
        return CONTROLLERS[key]
