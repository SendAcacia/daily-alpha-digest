"""验收 9：job 异常必须 exit(1) 且触发告警（告警发送用 mock，不真发）。"""

from __future__ import annotations

import pytest

from jobs import _base


def test_run_job_exits_nonzero_and_notifies(monkeypatch):
    calls = []

    def fake_notify(job_name, exc):
        calls.append((job_name, exc.__class__.__name__))

    monkeypatch.setattr(_base, "notify_failure", fake_notify)

    def boom():
        raise ValueError("模拟主题解析失败")

    with pytest.raises(SystemExit) as excinfo:
        _base.run_job("premarket", boom)

    assert excinfo.value.code == 1
    assert calls == [("premarket", "ValueError")]


def test_run_job_success_no_exit(monkeypatch):
    monkeypatch.setattr(_base, "notify_failure", lambda *a: (_ for _ in ()).throw(AssertionError("不应告警")))
    _base.run_job("premarket", lambda: None)


def test_notify_failure_swallows_send_errors(monkeypatch):
    """告警发送本身失败时不能抛异常（避免告警风暴）。"""
    from src import feishu_sender

    def boom(*args, **kwargs):
        raise RuntimeError("webhook 挂了")

    monkeypatch.setattr(feishu_sender, "send_webhook", boom)
    monkeypatch.setattr(_base, "webhook_url", lambda: "https://example.invalid/hook")

    _base.notify_failure("premarket", ValueError("x"))  # 不应抛出


def test_in_windows():
    from datetime import datetime

    from jobs._base import TZ

    windows = ["09:35-11:25", "13:05-14:55"]
    assert _base.in_windows(datetime(2026, 12, 14, 10, 0, tzinfo=TZ), windows) is True
    assert _base.in_windows(datetime(2026, 12, 14, 12, 0, tzinfo=TZ), windows) is False
    assert _base.in_windows(datetime(2026, 12, 14, 14, 0, tzinfo=TZ), windows) is True
    assert _base.in_windows(datetime(2026, 12, 14, 15, 0, tzinfo=TZ), windows) is False
