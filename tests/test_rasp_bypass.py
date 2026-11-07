import hashlib
import struct
import tempfile
import time
import unittest
import zipfile
from pathlib import Path
from subprocess import CompletedProcess
from unittest.mock import MagicMock, patch

from huntmob.rasp_bypass import (NOP_BYTES, RaspController, _flat_units, _plans_with_candidates,
                                 _zip_data_offset, analyze_elf, bias_guesses, scan_apks)

TEXT_VADDR = 0x400000
HUB, ABORT_PLT = 0x400010, 0x400200


def _word(value):
    return struct.pack('<I', value)


def _bl(site, target):
    return _word(0x94000000 | (((target - site) // 4) & 0x03ffffff))


PREP = _word(0x91000000 | (0x48 << 10) | (19 << 5))
NOP = _word(0xd503201f)


def _blob():
    region = bytearray(0x400)
    region[HUB - TEXT_VADDR:HUB - TEXT_VADDR + 4] = NOP
    region[HUB + 4 - TEXT_VADDR:HUB + 8 - TEXT_VADDR] = _bl(HUB + 4, ABORT_PLT)
    for site in (0x400030, 0x400040, 0x400050):
        region[site - TEXT_VADDR:site + 4 - TEXT_VADDR] = PREP
        region[site + 4 - TEXT_VADDR:site + 8 - TEXT_VADDR] = _bl(site + 4, HUB)
    region[0x100:0x104] = _word(0xd2801028)      # movz x8, #129 (kill)
    region[0x104:0x108] = _word(0xd4000001)      # svc #0
    header = bytearray(0x1000)
    header[0:4] = b'\x7fELF'
    header[4], header[5], header[6] = 2, 1, 1
    header[0x12:0x14] = b'\xb7\x00'
    header[0x20:0x28] = struct.pack('<Q', 0x1000)
    header[0x36:0x38] = struct.pack('<H', 56)
    header[0x38:0x3a] = struct.pack('<H', 1)
    phdr = struct.pack('<IIQQQQQQ', 1, 5, 0x1038, TEXT_VADDR, TEXT_VADDR, 0x400, 0x400, 0x10)
    return bytes(header) + bytes(phdr) + bytes(region)


def _apk(directory, blob):
    path = Path(directory) / 'base.apk'
    with zipfile.ZipFile(path, 'w', zipfile.ZIP_STORED) as archive:
        info = zipfile.ZipInfo('lib/arm64-v8a/libfake.so')
        info.compress_type = zipfile.ZIP_STORED
        archive.writestr(info, blob)
    return path


class AnalyzeTests(unittest.TestCase):
    def setUp(self):
        self.blob = _blob()

    def test_kill_chain_candidates_are_listed_with_exact_bytes(self):
        report = analyze_elf('lib/arm64-v8a/libfake.so', self.blob)
        self.assertEqual(report['skipped'], '')
        self.assertEqual([sink['syscall'] for sink in report['sinks']], ['kill'])
        self.assertEqual(len(report['candidates']), 3)
        for candidate in report['candidates']:
            self.assertEqual(candidate['kind'], 'panic_call')
            self.assertEqual(candidate['confidence'], 'HIGH')
            self.assertEqual(candidate['callers'], 3)
            expected = self.blob[candidate['file_offset']:candidate['file_offset'] + 4].hex()
            self.assertEqual(candidate['bytes_hex'], expected)
        self.assertEqual(sorted(c['vaddr'] for c in report['candidates']), [0x400034, 0x400044, 0x400054])

    def test_popular_hub_without_kill_evidence_is_not_listed(self):
        # same popularity, but hub body has no abort/kill reachability
        region = bytearray(0x400)
        # hub without kill chain: only NOPs
        region[0x10:0x18] = NOP * 2
        for site in (0x400030, 0x400040):
            region[site - TEXT_VADDR:site + 4 - TEXT_VADDR] = PREP
            region[site + 4 - TEXT_VADDR:site + 8 - TEXT_VADDR] = _bl(site + 4, TEXT_VADDR + 0x10)
        header = bytearray(0x1000)
        header[0:4] = b'\x7fELF'
        header[4], header[5], header[6] = 2, 1, 1
        header[0x12:0x14] = b'\xb7\x00'
        header[0x20:0x28] = struct.pack('<Q', 0x1000)
        header[0x36:0x38] = struct.pack('<H', 56)
        header[0x38:0x3a] = struct.pack('<H', 1)
        phdr = struct.pack('<IIQQQQQQ', 1, 5, 0x1038, TEXT_VADDR, TEXT_VADDR, 0x400, 0x400, 0x10)
        blob = bytes(header) + bytes(phdr) + bytes(region)
        report = analyze_elf('x.so', blob)
        self.assertEqual(report['candidates'], [])
        self.assertNotIn('kill', [sink['syscall'] for sink in report['sinks']])

    def test_non_elf_report_is_skipped(self):
        report = analyze_elf('x.so', b'not-an-elf')
        self.assertEqual(report['candidates'], [])
        self.assertIn('skipped', report)


class PlanTests(unittest.TestCase):
    def test_bias_formula_follows_apk_relative_mapping(self):
        maps = ('7e000000-7e3ff000 r--p 00050000 08:01 123 /data/app/==/base.apk\n'
                '7e400000-7e401000 r--p aabbccdd 08:01 123 /data/app/==/base.apk\n')
        plan = {'apk_name': 'base.apk', 'zipoff': 0x50000}
        self.assertEqual(bias_guesses(maps, plan), [0x7e000000])
        self.assertEqual(bias_guesses(maps, {'apk_name': 'other.apk', 'zipoff': 0}), [])

    def test_zero_zipoff_maps_directly_to_the_extracted_library(self):
        maps = '7f00000-7f10000 r-xp 00000000 fe:02 9 /data/app/.../libmad.so\n'
        self.assertEqual(bias_guesses(maps, {'apk_name': 'base.apk', 'zipoff': 0}), [0x7f00000])

    def test_zip_data_offset_points_at_stored_entry_data(self):
        blob = _blob()
        with tempfile.TemporaryDirectory() as directory:
            path = _apk(directory, blob)
            offset, compression = _zip_data_offset(path, 'lib/arm64-v8a/libfake.so')
            self.assertEqual(compression, 0)
            self.assertEqual(Path(path).read_bytes()[offset:offset + 4], b'\x7fELF')
            plans = _plans_with_candidates([(path, '/data/app/base.apk')],
                                           [{'path': 'lib/arm64-v8a/libfake.so', 'candidates': [{}]}])
            self.assertEqual(len(plans), 1)
            self.assertEqual(plans[0]['zipoff'], offset)
            units = _flat_units([], [])
            self.assertEqual(units, [])


class ControllerTests(unittest.TestCase):
    LAB = {'id': 'lab', 'package_id': 'br.com.huntmob.demo', 'apk_sha256': None,
           'root_mode': 'root', 'engagement': 'lab-v1'}

    def setUp(self):
        self.blob = _blob()
        self.tmp = tempfile.TemporaryDirectory()
        self.apk = _apk(self.tmp.name, self.blob)
        self.LAB['apk_sha256'] = hashlib.sha256(self.apk.read_bytes()).hexdigest()

    def tearDown(self):
        self.tmp.cleanup()

    def _worker(self):
        worker = MagicMock()
        worker.android_api = 35
        worker.serial = 'emulator-5556'
        worker.status.return_value = {'state': 'device', 'ownership_verified': True}
        worker.root_status.return_value = {'root_available': True}
        worker.sdk.adb = '/fake/adb'
        return worker

    def _run_flow_to_pass(self, watch=5, processes=b'4242', fixate_focus=False):
        bias = 0x7e000000
        zipoff, _compression = _zip_data_offset(self.apk, 'lib/arm64-v8a/libfake.so')
        blob = self.blob
        report = scan_apks([self.apk])
        units = _flat_units(report['binaries'],
                            _plans_with_candidates([(self.apk, '/data/app/==/base.apk')], report['binaries']))
        mem = {bias: b'\x7fELF'}
        for unit in units:
            mem[bias + unit['vaddr']] = self.blob[unit['file_offset']:unit['file_offset'] + 4]
        counters = {'focus': 0}
        def run(command, timeout=None, input_text=None):
            argv = ' '.join(str(item) for item in command)
            if 'pm path' in argv:
                return CompletedProcess(command, 0, 'package:/data/app/==/base.apk\n', '')
            if ' pull ' in argv:
                archive = Path(command[5])
                archive.write_bytes(self.apk.read_bytes())
                return CompletedProcess(command, 0, '', '')
            if 'pidof' in argv:
                return CompletedProcess(command, 0 if processes else 1, processes.decode() if isinstance(processes, bytes) else processes, '')
            if 'su 0 cat /proc/' in argv and '/maps' in argv:
                maps = f'{bias:x}-{bias + 0x200000:x} r--p {zipoff:x} ff:ff 0 /data/app/==/base.apk\n'
                return CompletedProcess(command, 0, maps, '')
            if 'dumpsys' in argv and 'window' in argv:
                counters['focus'] += 1
                stage = 'MainActivity' if (fixate_focus or counters['focus'] == 1) else f'Hub{counters["focus"]}'
                return CompletedProcess(command, 0, f'mCurrentFocus=Window{{dead u0 {self.LAB["package_id"]}/com.{stage}}}\n', '')
            if 'skip=' in argv:
                skip = int(argv.split('skip=', 1)[1].split()[0])
                data = mem.get(skip, b'\0' * 4)[:4]
                return CompletedProcess(command, 0, ' '.join(f'{b:02x}' for b in data) + '\n', '')
            if ' conv=notrunc' in argv:
                seek = int(argv.split('seek=', 1)[1].split()[0])
                mem[seek] = NOP_BYTES
                return CompletedProcess(command, 0, '', '')
            return CompletedProcess(command, 0, '', '')
        controller = RaspController()
        with patch('huntmob.rasp_bypass.root', return_value=Path(self.tmp.name)), \
             patch('huntmob.dynamic_runtime.current', return_value=self.LAB), \
             patch('huntmob.dynamic_runtime.scope', return_value=self.LAB), \
             patch('huntmob.dynamic_runtime.target_context', return_value=self.LAB), \
             patch('huntmob.dynamic_runtime.target_worker', return_value=self._worker()), \
             patch('huntmob.rasp_bypass._run', side_effect=run):
            controller.execute_action({'package_id': self.LAB['package_id'], 'watch_seconds': watch})
            deadline = time.time() + 20
            while time.time() < deadline:
                with controller.lock:
                    state = (controller.receipt or {}).get('state')
                if state not in {'running', 'starting'}:
                    break
                time.sleep(0.1)
        return controller

    def test_execute_passes_after_survival_window(self):
        controller = self._run_flow_to_pass()
        receipt = controller.receipt
        self.assertEqual(receipt['state'], 'passed')
        self.assertTrue(any(event['kind'] == 'patch' for event in controller.events))
        self.assertTrue(any(event.get('kind') == 'info' and event.get('code') == 'ui_progress'
                            for event in controller.events))
        self.assertTrue(receipt['candidates_count'] >= 1)
        self.assertIn('4242', receipt['pids'])

    def test_survivor_without_ui_progress_is_flagged_stuck(self):
        controller = self._run_flow_to_pass(fixate_focus=True)
        receipt = controller.receipt
        self.assertEqual(receipt['state'], 'stuck')
        self.assertEqual(receipt['reason_code'], 'ui_stuck')
        pending = receipt.get('pending_items') or []
        self.assertTrue(any('foco permaneceu' in item or 'onboarding' in item for item in pending))
        self.assertTrue(any(event['kind'] == 'patch' for event in controller.events))

    def test_execute_marks_death_when_device_never_comes_back(self):
        with patch('huntmob.dynamic_runtime.target_worker', return_value=self._worker()), \
             patch('huntmob.rasp_bypass.root', return_value=Path(self.tmp.name)), \
             patch('huntmob.dynamic_runtime.current', return_value=self.LAB), \
             patch('huntmob.dynamic_runtime.scope', return_value=self.LAB), \
             patch('huntmob.rasp_bypass._run') as none_run:
            none_run.side_effect = lambda command, timeout=None, input_text=None: (
                CompletedProcess(command, 0, 'package:/data/app/==/base.apk\n', '')
                if 'pm path' in ' '.join(map(str, command)) else CompletedProcess(command, 1, '', ''))
            controller = RaspController()
            controller.execute_action({'package_id': self.LAB['package_id'], 'watch_seconds': 5})
            deadline = time.time() + 20
            while time.time() < deadline:
                state = (controller.receipt or {}).get('state', '')
                if state not in {'running', 'starting'}:
                    break
                time.sleep(0.1)
        self.assertEqual(controller.receipt['state'], 'failed')
        self.assertTrue(controller.events)

    def test_stock_labs_cannot_execute(self):
        lab = {**self.LAB, 'root_mode': 'stock'}
        controller = RaspController()
        with patch('huntmob.dynamic_runtime.scope', return_value=lab):
            result = controller.execute_action({'package_id': lab['package_id']})
        self.assertFalse(result['ok'])
        self.assertIn('lab-modify', result['reason'])

    def test_wrong_package_is_rejected_before_any_device_action(self):
        controller = RaspController()
        with patch('huntmob.dynamic_runtime.scope', side_effect=ValueError('Selecione o app vinculado ao laboratório autorizado.')):
            with self.assertRaises(ValueError):
                controller.execute_action({'package_id': 'com.other.app'})


class ContractTests(unittest.TestCase):
    def test_ui_route_allowlist_and_frontend_wiring_exist(self):
        ui = (Path('/Users/mftheux/HuntMob/src/huntmob/ui.py')).read_text()
        self.assertIn('"/api/rasp"', ui.split('def do_POST', 1)[1][:2000])
        html = (Path('/Users/mftheux/HuntMob/web/index.html')).read_text()
        self.assertIn('id="raspGo"', html)
        self.assertIn('id="raspScan"', html)
        self.assertIn('id="raspBinaries"', html)
        self.assertIn('id="raspPackageSelect"', html)
        app = (Path('/Users/mftheux/HuntMob/web/app.js')).read_text()
        self.assertIn('raspAutoRun', app)
        self.assertIn("raspPost('scan')", app)
        self.assertIn("raspPost('execute'", app)
        self.assertIn('/api/rasp/status', app)


if __name__ == '__main__':
    unittest.main()
