"""Lab health gate: quarantine a failing lab surface instead of re-running the
same broken boot (inspired by simlock's QuarantineCoordinator).

HuntMob is request-driven, not daemon-polled, so there is no retry thread: the
retry clock is a timestamp stored on the lab record and checked lazily the next
time the surface is used -- exactly as simlock refuses a lease for a device that
is still in quarantine. After `max_retries` consecutive failures the surface is
stranded (the frida-sigchain-on-API-30 case): recreating the lab is the only way
out, so it stops wasting a boot cycle every attempt.

The quarantine state is a plain dict so it serialises straight into the lab
record JSON; a cleared surface simply has no entry.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

INITIAL_BACKOFF_S = 30
BACKOFF_MULTIPLIER = 3
MAX_BACKOFF_S = 1800  # 30 minutes
MAX_RETRIES = 3  # stranded on the 4th consecutive failure


def _parse(value):
    try:
        return datetime.fromisoformat(value)
    except (TypeError, ValueError):
        return None


def blocked_reason(quarantine, now=None):
    """None when the surface may be used; otherwise why it is being withheld."""
    if not isinstance(quarantine, dict) or not quarantine:
        return None
    reason = quarantine.get("reason") or "falha anterior"
    if quarantine.get("stranded"):
        return (
            "Laboratório em quarentena permanente após falhas repetidas "
            f"({reason}). Recrie o laboratório para tentar de novo."
        )
    retry_at = _parse(quarantine.get("retry_at"))
    now = now or datetime.now(timezone.utc)
    if retry_at is not None and now < retry_at:
        wait = max(0, int((retry_at - now).total_seconds()))
        return (
            f"Laboratório em quarentena após falha ({reason}). "
            f"Nova tentativa liberada em ~{wait}s."
        )
    return None


def record_failure(
    quarantine,
    *,
    reason,
    now=None,
    initial=INITIAL_BACKOFF_S,
    multiplier=BACKOFF_MULTIPLIER,
    max_backoff=MAX_BACKOFF_S,
    max_retries=MAX_RETRIES,
):
    """Next quarantine state after a failure: one more attempt, a longer backoff,
    or stranded once the attempts pass `max_retries`."""
    now = now or datetime.now(timezone.utc)
    previous = quarantine.get("attempts", 0) if isinstance(quarantine, dict) else 0
    attempts = previous + 1
    if attempts > max_retries:
        return {
            "attempts": attempts,
            "reason": reason,
            "stranded": True,
            "failed_at": now.isoformat(),
        }
    backoff = min(initial * (multiplier ** (attempts - 1)), max_backoff)
    return {
        "attempts": attempts,
        "reason": reason,
        "stranded": False,
        "retry_at": (now + timedelta(seconds=backoff)).isoformat(),
        "failed_at": now.isoformat(),
    }


def record_success():
    """Health restored: the surface clears its quarantine (no entry kept)."""
    return None
