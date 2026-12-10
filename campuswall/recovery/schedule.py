"""When a collection run is due, and how soon one that did not finish is tried again."""
from datetime import datetime, timedelta

# Gaps before a failed or interrupted run is tried again; the last one repeats.
BACKOFF = (60, 180, 600, 1800, 3600)
# Attempts per day before the daemon stops and asks a person to look.
MAX_ATTEMPTS = 8


def is_due(now, daily_at, schedule):
    """Whether a run is due now.

    Due means: at or past the configured time of day, not already finished today, and past the
    gap left by the last attempt. A run that only waited for somebody to sign WeChat in leaves
    the attempt count at zero, and zero means the shortest gap, not the longest.
    """
    at = datetime.strptime(daily_at, "%H:%M").time()
    if now.time() < at:
        return False
    done = schedule.get("last_ok")
    if done and datetime.fromisoformat(done).astimezone(now.tzinfo).date() == now.date():
        return False
    attempts, last = schedule.get("attempts", 0), schedule.get("last_attempt")
    if last:
        if attempts >= MAX_ATTEMPTS:
            return False
        gap = timedelta(seconds=BACKOFF[min(max(attempts - 1, 0), len(BACKOFF) - 1)])
        if now - datetime.fromisoformat(last) < gap:
            return False
    return True
