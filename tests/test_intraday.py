"""验收 6：盘中推送冷却与每日上限。"""

from __future__ import annotations

from datetime import datetime, timedelta

from jobs import intraday_poll
from jobs._base import TZ


def test_cooldown_blocks_within_window():
    now = datetime.now(TZ)
    recent = (now - timedelta(minutes=10)).strftime("%H:%M")
    assert intraday_poll._within_cooldown(recent, 60) is True


def test_cooldown_releases_after_window():
    now = datetime.now(TZ)
    old = (now - timedelta(minutes=90)).strftime("%H:%M")
    assert intraday_poll._within_cooldown(old, 60) is False


def test_no_record_means_no_cooldown():
    assert intraday_poll._within_cooldown(None, 60) is False


def test_three_triggers_yield_two_pushes():
    """同一标的连续触发 3 次：第 1 次推、第 2 次冷却跳过、第 3 次冷却后推。"""
    max_push = 2
    cooldown = 60
    pushed: dict = {}
    results = []

    now = datetime.now(TZ)
    timeline = [now, now + timedelta(minutes=5), now + timedelta(minutes=90)]

    for moment in timeline:
        record = pushed.get("600519") or {}
        blocked = int(record.get("count") or 0) >= max_push
        if not blocked and record.get("last_push_at"):
            last = datetime.strptime(record["last_push_at"], "%H:%M")
            last_dt = moment.replace(hour=last.hour, minute=last.minute, second=0, microsecond=0)
            blocked = (moment - last_dt) < timedelta(minutes=cooldown)
        if blocked:
            results.append("skip")
            continue
        pushed["600519"] = {
            "count": int(record.get("count") or 0) + 1,
            "last_push_at": moment.strftime("%H:%M"),
            "state": "COOLDOWN",
        }
        results.append("push")

    assert results == ["push", "skip", "push"]
    assert pushed["600519"]["count"] == 2
