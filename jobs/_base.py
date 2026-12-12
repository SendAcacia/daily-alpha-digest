"""job 公共层：环境读取、失败告警、交易日推算。

规格第 7 节要求：所有 job 顶层 try/except，异常发飞书纯文本告警，
告警失败不再重试，最后 sys.exit(1) 让 Actions 标红。
"""

from __future__ import annotations

import os
import sys
import traceback
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

TZ = ZoneInfo("Asia/Shanghai")


def env(name: str, default: str = "", required: bool = False) -> str:
    value = os.getenv(name, default)
    if required and not value:
        raise RuntimeError(f"缺少必需环境变量：{name}")
    return value


def repo_name() -> str:
    return env("GH_REPO", required=True)


def gh_token() -> str:
    return env("GH_PAT", required=True)


def webhook_url() -> str:
    return env("FEISHU_WEBHOOK_URL", required=True)


def now() -> datetime:
    return datetime.now(TZ)


def today_str() -> str:
    return now().strftime("%Y-%m-%d")


def prev_trading_day(ref: date | None = None) -> str:
    """上一个工作日（不含节假日日历，周末跳过）。"""
    cursor = ref or now().date()
    cursor -= timedelta(days=1)
    while cursor.weekday() >= 5:
        cursor -= timedelta(days=1)
    return cursor.strftime("%Y-%m-%d")


def notify_failure(job_name: str, exc: Exception) -> None:
    """发送失败告警；告警本身失败不再重试，直接打印。"""
    try:
        from src import card_builder, feishu_sender

        tb = "".join(traceback.format_exception(type(exc), exc, exc.__traceback__))
        head = "\n".join(tb.strip().splitlines()[:5])
        text = f"[daily-alpha-digest] {job_name} 失败：{exc.__class__.__name__}: {exc}\n{head}"
        feishu_sender.send_webhook(
            webhook_url(), card_builder.build_text_payload(text[:1800]), max_retries=1
        )
    except Exception as notify_exc:  # noqa: BLE001
        print(f"[{job_name}] 告警发送失败（不重试）：{notify_exc}", file=sys.stderr)


def run_job(job_name: str, fn) -> None:
    """统一入口：异常 -> 告警 -> exit(1)。"""
    print(f"=== [{job_name}] start at {now().isoformat(timespec='seconds')} ===")
    try:
        fn()
    except SystemExit:
        raise
    except Exception as exc:  # noqa: BLE001
        traceback.print_exc()
        notify_failure(job_name, exc)
        sys.exit(1)
    print(f"=== [{job_name}] done ===")


def in_windows(now_dt: datetime, windows: list[str]) -> bool:
    """判断当前时间是否落在 "HH:MM-HH:MM" 窗口内。"""
    current = now_dt.strftime("%H:%M")
    for window in windows or []:
        try:
            start, end = window.split("-")
        except ValueError:
            continue
        if start.strip() <= current <= end.strip():
            return True
    return False
