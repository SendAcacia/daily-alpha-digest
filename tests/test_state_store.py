"""验收 5/10：状态冲突合并与跨日重置。"""

from __future__ import annotations

from src import state_store


def test_merge_same_date_keeps_max_count_and_latest_time():
    local = {
        "date": "2026-12-12",
        "pushed_today": {"600519": {"count": 2, "last_push_at": "10:30", "state": "COOLDOWN"}},
        "candidate_pool": ["600519"],
    }
    remote = {
        "date": "2026-12-12",
        "pushed_today": {"600519": {"count": 1, "last_push_at": "11:00", "state": "COOLDOWN"},
                          "000858": {"count": 1, "last_push_at": "11:05", "state": "COOLDOWN"}},
        "candidate_pool": ["600519", "000858"],
    }

    merged = state_store.merge_state(local, remote)

    assert merged["pushed_today"]["600519"]["count"] == 2, "count 应取较大者"
    assert merged["pushed_today"]["600519"]["last_push_at"] == "11:00", "时间应取较晚者"
    assert "000858" in merged["pushed_today"], "任一 job 的推送记录都不能丢"
    assert merged["candidate_pool"] == ["600519", "000858"], "candidate_pool 以 remote 为准"


def test_merge_different_date_resets_daily_fields():
    local = {"date": "2026-12-11", "pushed_today": {"A": {"count": 2}}, "candidate_pool": ["A"]}
    remote = {"date": "2026-12-12", "pushed_today": {}, "candidate_pool": []}

    merged = state_store.merge_state(local, remote)

    assert merged["date"] == "2026-12-12"
    assert merged["pushed_today"] == {}
    assert merged["candidate_pool"] == []


def test_merge_theme_resolution_takes_later_timestamp():
    local = {
        "date": "2026-12-12",
        "theme_resolution": {"消费": {"codes": ["BK1"], "resolved_at": "2026-12-12T09:00:00+08:00"}},
    }
    remote = {
        "date": "2026-12-12",
        "theme_resolution": {"消费": {"codes": ["BK2"], "resolved_at": "2026-12-12T08:00:00+08:00"}},
    }

    merged = state_store.merge_state(local, remote)
    assert merged["theme_resolution"]["消费"]["codes"] == ["BK1"]


def test_reset_daily_if_needed_clears_today_only():
    state = {
        "date": "2020-01-01",
        "pushed_today": {"600519": {"count": 1}},
        "candidate_pool": ["600519"],
        "theme_resolution": {"消费": {"codes": ["BK0437"], "resolved_at": "x"}},
    }
    result = state_store.reset_daily_if_needed(state)

    assert result["date"] != "2020-01-01"
    assert result["pushed_today"] == {}
    assert result["candidate_pool"] == []
    assert result["theme_resolution"], "theme_resolution 应保留"
