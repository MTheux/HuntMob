import unittest
from datetime import datetime, timedelta, timezone

from huntmob import lab_reaper as reaper

NOW = datetime(2026, 1, 2, 12, 0, 0, tzinfo=timezone.utc)
OLD = (NOW - timedelta(days=3)).isoformat()
FRESH = (NOW - timedelta(minutes=1)).isoformat()


def view(labs, *, disk_free=None):
    return {
        "labs": labs,
        "now": NOW,
        "disk_free_bytes": disk_free,
        "config": {},
    }


def lab(id, **kw):
    base = {"id": id, "current": False, "protected": False, "saved": False,
            "running": False, "created_at": OLD}
    base.update(kw)
    return base


class SafetyInvariantTests(unittest.TestCase):
    def test_current_lab_is_never_reaped(self):
        out = reaper.evaluate(view([lab("huntmob_lab_a", current=True, running=True)]))
        self.assertEqual(out, [])

    def test_protected_lab_is_never_reaped(self):
        out = reaper.evaluate(view([lab("huntmob_lab_a", protected=True, running=True)]))
        self.assertEqual(out, [])

    def test_saved_lab_is_never_destroyed(self):
        out = reaper.evaluate(view([lab("huntmob_lab_a", saved=True, running=False)]))
        self.assertEqual(out, [])


class IdleShutdownTests(unittest.TestCase):
    def test_idle_running_lab_is_shut_down(self):
        out = reaper.evaluate(view([lab("huntmob_lab_a", running=True)]))
        self.assertEqual(len(out), 1)
        self.assertEqual(out[0]["action"], "shutdown")

    def test_freshly_started_running_lab_is_left_alone(self):
        out = reaper.evaluate(view([lab("huntmob_lab_a", running=True, created_at=FRESH)]))
        self.assertEqual(out, [])


class IdleDestroyTests(unittest.TestCase):
    def test_abandoned_unsaved_offline_lab_is_destroyed(self):
        out = reaper.evaluate(view([lab("huntmob_lab_a", running=False, saved=False)]))
        self.assertEqual(len(out), 1)
        self.assertEqual(out[0]["action"], "destroy")

    def test_running_lab_is_not_destroyed_only_shut_down(self):
        out = reaper.evaluate(view([lab("huntmob_lab_a", running=True, saved=False)]))
        self.assertEqual([p["action"] for p in out], ["shutdown"])


class DiskPressureTests(unittest.TestCase):
    def test_pressure_destroys_fresh_abandoned_lab(self):
        v = view([lab("huntmob_lab_a", running=False, saved=False, created_at=FRESH)],
                 disk_free=1 * 1024 ** 3)
        out = reaper.evaluate(v)
        self.assertEqual([p["action"] for p in out], ["destroy"])

    def test_no_pressure_leaves_fresh_abandoned_lab(self):
        v = view([lab("huntmob_lab_a", running=False, saved=False, created_at=FRESH)],
                 disk_free=500 * 1024 ** 3)
        self.assertEqual(reaper.evaluate(v), [])


class DedupeTests(unittest.TestCase):
    def test_destroy_supersedes_shutdown_for_same_lab(self):
        # An offline unsaved lab cannot both shut down and be destroyed; destroy wins,
        # and shutdown is filtered because the lab is not running anyway.
        out = reaper.evaluate(view([lab("huntmob_lab_a", running=False, saved=False)]))
        self.assertEqual([p["action"] for p in out], ["destroy"])


if __name__ == "__main__":
    unittest.main()


import tempfile
import json
from pathlib import Path
from unittest.mock import patch, MagicMock
from huntmob import lab_reaper


class BuildViewTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.labs_dir = Path(self.temp.name) / 'labs'
        self.labs_dir.mkdir(parents=True)

    def _write(self, record):
        (self.labs_dir / (record['id'] + '.json')).write_text(json.dumps(record))

    def test_current_and_offline_labs_are_classified(self):
        current = {'id': 'huntmob_lab_' + 'a' * 32, 'created_at': OLD, 'saved_at': OLD}
        idle = {'id': 'huntmob_lab_' + 'b' * 32, 'created_at': OLD, 'saved_at': None}
        self._write(current)
        self._write(idle)
        offline = MagicMock()
        offline.status.return_value = {'state': 'offline'}
        with patch('huntmob.lab_sessions.root', return_value=self.labs_dir), \
             patch('huntmob.lab_sessions.current', return_value=current), \
             patch('huntmob.workspace_devices.records', return_value=[]), \
             patch('huntmob.android_worker.AndroidWorker', return_value=offline), \
             patch('huntmob.lab_reaper.AndroidWorker', return_value=offline):
            view = lab_reaper.build_view(now=NOW)
        by_id = {lab['id']: lab for lab in view['labs']}
        self.assertTrue(by_id[current['id']]['current'])
        self.assertTrue(by_id[current['id']]['saved'])
        self.assertFalse(by_id[idle['id']]['running'])
        # Only the abandoned, unsaved, offline lab is proposed for destroy.
        self.assertEqual([p['lab_id'] for p in lab_reaper.evaluate(view)], [idle['id']])

    def test_unreadable_status_protects_lab_from_reaping(self):
        idle = {'id': 'huntmob_lab_' + 'c' * 32, 'created_at': OLD, 'saved_at': None}
        self._write(idle)
        broken = MagicMock()
        broken.status.side_effect = OSError('adb down')
        with patch('huntmob.lab_sessions.root', return_value=self.labs_dir), \
             patch('huntmob.lab_sessions.current', return_value={}), \
             patch('huntmob.workspace_devices.records', return_value=[]), \
             patch('huntmob.lab_reaper.AndroidWorker', return_value=broken):
            view = lab_reaper.build_view(now=NOW)
        self.assertTrue(view['labs'][0]['protected'])
        self.assertEqual(lab_reaper.evaluate(view), [])


class RunTests(unittest.TestCase):
    def test_run_executes_each_proposal(self):
        v = view([lab('huntmob_lab_' + 'd' * 32, running=False, saved=False)])
        with patch('huntmob.lab_reaper.build_view', return_value=v), \
             patch('huntmob.lab_reaper.execute', return_value={'ok': True}) as ex:
            result = lab_reaper.run(now=NOW)
        ex.assert_called_once()
        self.assertEqual(result['executed'][0]['action'], 'destroy')
        self.assertTrue(result['executed'][0]['ok'])

    def test_dry_run_executes_nothing(self):
        v = view([lab('huntmob_lab_' + 'e' * 32, running=False, saved=False)])
        with patch('huntmob.lab_reaper.build_view', return_value=v), \
             patch('huntmob.lab_reaper.execute') as ex:
            result = lab_reaper.run(dry_run=True, now=NOW)
        ex.assert_not_called()
        self.assertTrue(result['dry_run'])
        self.assertEqual(len(result['proposals']), 1)
