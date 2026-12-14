"""When a collection run is due, which boards run on that day, and retry backoff."""
from datetime import datetime, timedelta

# Gaps before a failed or interrupted run is tried again; the last one repeats.
BACKOFF = (60, 180, 600, 1800, 3600)
# Attempts per day before the daemon stops and asks a person to look.
MAX_ATTEMPTS = 8
WEEKDAYS = {
    "mon": 0, "monday": 0, "0": 0, "一": 0, "周一": 0,
    "tue": 1, "tuesday": 1, "1": 1, "二": 1, "周二": 1,
    "wed": 2, "wednesday": 2, "2": 2, "三": 2, "周三": 2,
    "thu": 3, "thursday": 3, "3": 3, "四": 3, "周四": 3,
    "fri": 4, "friday": 4, "4": 4, "五": 4, "周五": 4,
    "sat": 5, "saturday": 5, "5": 5, "六": 5, "周六": 5,
    "sun": 6, "sunday": 6, "6": 6, "日": 6, "周日": 6,
}
WEEKDAY_LABELS = ("一", "二", "三", "四", "五", "六", "日")


def parse_weekday(value):
    """Parse a weekday name/index into Python weekday (0=Mon..6=Sun), or None when empty."""
    text = str(value or "").strip().casefold()
    if not text:
        return None
    if text not in WEEKDAYS:
        raise ValueError(f"无效的周榜星期设置：{value!r}（可选 mon..sun 或 0..6）")
    return WEEKDAYS[text]


def scheduled_boards(now, boards, weekly_day="mon"):
    """Return the boards due on ``now``'s calendar day: ``today`` daily, ``week`` on ``weekly_day``."""
    target_day = parse_weekday(weekly_day)
    result = []
    for board in boards:
        if board == "week" and target_day is not None and now.weekday() != target_day:
            continue
        result.append(board)
    return tuple(result)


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


def due_boards(now, daily_at, boards, schedule, weekly_day="mon"):
    """Boards that should be collected right now, or empty tuple when nothing is due."""
    targets = scheduled_boards(now, boards, weekly_day=weekly_day)
    if not targets or not is_due(now, daily_at, schedule):
        return ()
    return targets
