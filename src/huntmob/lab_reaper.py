"""Idle-lab reaper: reclaim RAM and disk from labs nobody is using, inspired by
simlock's CleanupReaper. Pure rules over a snapshot, then a guarded executor.

HuntMob is request-driven, so `run()` is invoked on demand (or from a periodic
hook), not from a background thread.

Invariants (simlock's isSafeProposal, mapped onto HuntMob's lease proxy):
  - never touch the current lab or a protected one (live DAST session / companion);
  - shut an emulator down (reclaim RAM) only while it is running;
  - destroy a lab (AVD + data, reclaim disk) only while it is offline AND unsaved;
  - a destroy supersedes a shutdown proposed for the same lab.
"""
from __future__ import annotations

import shutil
from datetime import datetime, timezone
from pathlib import Path

from .android_worker import AndroidWorker

IDLE_SHUTDOWN_AFTER_S = 3600  # running and untouched for an hour -> stop the emulator
IDLE_DESTROY_AFTER_S = 86400  # offline and unsaved for a day -> reclaim the leak
DISK_THRESHOLD_BYTES = 8 * 1024 ** 3  # the low-disk mark HuntMob uses elsewhere


def _age_seconds(created_at, now):
    try:
        return (now - datetime.fromisoformat(created_at)).total_seconds()
    except (TypeError, ValueError):
        return 0.0  # unknown age -> treat as fresh; never reap on age alone


def _under_pressure(view):
    free = view.get("disk_free_bytes")
    if free is None:
        return False
    threshold = view.get("config", {}).get("disk_threshold_bytes", DISK_THRESHOLD_BYTES)
    return free < threshold


def _idle_shutdown(view):
    after = view.get("config", {}).get("idle_shutdown_after_s", IDLE_SHUTDOWN_AFTER_S)
    pressure = _under_pressure(view)
    proposals = []
    for lab in view["labs"]:
        if lab.get("current") or lab.get("protected") or not lab.get("running"):
            continue
        if pressure or _age_seconds(lab.get("created_at"), view["now"]) >= after:
            proposals.append({"action": "shutdown", "lab_id": lab["id"], "rule": "idle-shutdown",
                              "reason": "Emulador ocioso desligado para liberar memória."})
    return proposals


def _idle_destroy(view):
    after = view.get("config", {}).get("idle_destroy_after_s", IDLE_DESTROY_AFTER_S)
    pressure = _under_pressure(view)
    proposals = []
    for lab in view["labs"]:
        if lab.get("current") or lab.get("protected") or lab.get("saved") or lab.get("running"):
            continue
        if pressure or _age_seconds(lab.get("created_at"), view["now"]) >= after:
            proposals.append({"action": "destroy", "lab_id": lab["id"], "rule": "idle-destroy",
                              "reason": "Laboratório temporário abandonado removido para liberar disco."})
    return proposals


def _is_safe(proposal, lab):
    if lab is None or lab.get("current") or lab.get("protected"):
        return False
    if proposal["action"] == "shutdown":
        return bool(lab.get("running"))
    if proposal["action"] == "destroy":
        return not lab.get("running") and not lab.get("saved")
    return False


def evaluate(view):
    """Ordered, deduplicated, safety-filtered proposals for one pass."""
    labs = {lab["id"]: lab for lab in view["labs"]}
    selected = {}
    for rule in (_idle_shutdown, _idle_destroy):
        for proposal in rule(view):
            selected.setdefault((proposal["lab_id"], proposal["action"]), proposal)
    for proposal in list(selected.values()):
        if proposal["action"] == "destroy":
            selected.pop((proposal["lab_id"], "shutdown"), None)
    return [p for p in selected.values() if _is_safe(p, labs.get(p["lab_id"]))]


def build_view(now=None):
    """Snapshot every lab's reap-relevant state. Guarded: a lab whose status cannot
    be read is treated as running (protected), never reaped on a failed probe."""
    from . import lab_sessions, workspace_devices

    now = now or datetime.now(timezone.utc)
    active = lab_sessions.current()
    current_id = active.get("id")

    protected = set()
    if current_id:
        protected.add(current_id)
    try:
        companions = workspace_devices.records()
    except (OSError, ValueError, TypeError):
        companions = []
    for record in companions:
        if record.get("workspace_id") == current_id:
            protected.add(record.get("id"))
        if _has_live_session(lab_sessions.root(), record.get("id")):
            protected.add(record.get("id"))

    labs = []
    for path in sorted(lab_sessions.root().glob("huntmob_lab_*.json")):
        try:
            record = _load(path)
        except (OSError, ValueError):
            continue
        lab_id = record.get("id")
        if not lab_sessions.LAB_NAME.fullmatch(lab_id or ""):
            continue
        if _has_live_session(lab_sessions.root(), lab_id):
            protected.add(lab_id)
        try:
            running = AndroidWorker(avd_name=lab_id).status(include_properties=False).get("state") in {"device", "unauthorized"}
        except (OSError, ValueError, TypeError):
            running = False
            protected.add(lab_id)  # cannot confirm its state -> never reap on a failed probe
        labs.append({
            "id": lab_id,
            "current": lab_id == current_id,
            "protected": lab_id in protected,
            "saved": lab_sessions.is_saved(record),
            "running": running,
            "created_at": record.get("created_at"),
        })
    try:
        disk_free = shutil.disk_usage(Path.home()).free
    except OSError:
        disk_free = None
    return {"labs": labs, "now": now, "disk_free_bytes": disk_free, "config": {}}


def _has_live_session(root, lab_id):
    if not lab_id:
        return False
    try:
        import json
        receipt = json.loads((root / lab_id / "dynamic.json").read_text())
    except (OSError, ValueError):
        return False
    return receipt.get("state") in {"running", "starting"}


def _load(path):
    import json
    return json.loads(path.read_text())


def execute(proposal):
    """Apply one safety-filtered proposal with HuntMob's own primitives."""
    from . import lab_sessions
    from .runtime_cleanup import cleanup_primary_session

    lab_id = proposal["lab_id"]
    worker = AndroidWorker(avd_name=lab_id)
    if proposal["action"] == "shutdown":
        cleanup_primary_session(lab_id)
        return worker.stop()
    # destroy: stop the emulator, delete the AVD, then remove the lab's data folder.
    worker.destroy()
    cleanup_primary_session(lab_id)
    folder = lab_sessions.root() / lab_id
    if folder.is_dir() and not folder.is_symlink():
        shutil.rmtree(folder, ignore_errors=True)
    return {"ok": True, "destroyed": lab_id}


def run(dry_run=False, now=None):
    """One reaper pass. Holds LAB_LOCK so it never races a lab operation; if a lab
    op is in progress it simply skips this pass (the next tick retries)."""
    from .lab_sessions import LAB_LOCK

    view = build_view(now=now)
    proposals = evaluate(view)
    if dry_run:
        return {"ok": True, "dry_run": True, "proposals": proposals}
    if not proposals:
        return {"ok": True, "proposals": [], "executed": []}
    if not LAB_LOCK.acquire(blocking=False):
        return {"ok": False, "reason": "lab operation in progress", "proposals": proposals, "executed": []}
    executed = []
    try:
        # Re-evaluate under the lock: the world may have changed since build_view.
        for proposal in evaluate(build_view(now=now)):
            try:
                result = execute(proposal)
            except Exception:
                result = {"ok": False}
            executed.append({**proposal, "ok": bool(result.get("ok"))})
    finally:
        LAB_LOCK.release()
    return {"ok": True, "executed": executed}
