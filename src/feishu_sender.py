"""飞书 Webhook 发送：字节校验、限流退避、签名。

注：规格 6.1 只列 FEISHU_WEBHOOK_URL，但群机器人若开启了「签名校验」，
飞书会返回 19021。此处从环境变量 FEISHU_WEBHOOK_SECRET 读取密钥自动加签，
未配置时不加签（向后兼容）。
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import time
from datetime import datetime

import requests

from src.card_builder import estimate_bytes

HARD_LIMIT = 20000
RATE_LIMIT_CODE = 11232
SIGN_ERROR_CODE = 19021
_BACKOFF = [1, 2, 4]


def _sign(secret: str, timestamp: str) -> str:
    string_to_sign = f"{timestamp}\n{secret}"
    digest = hmac.new(string_to_sign.encode("utf-8"), digestmod=hashlib.sha256).digest()
    return base64.b64encode(digest).decode("utf-8")


def send_webhook(
    webhook_url: str,
    payload: dict,
    max_retries: int = 3,
    secret: str | None = None,
) -> bool:
    """POST 到飞书 webhook，返回 True 表示发送成功。"""
    if not webhook_url:
        raise ValueError("FEISHU_WEBHOOK_URL 未配置")

    body = dict(payload)
    secret = secret if secret is not None else os.getenv("FEISHU_WEBHOOK_SECRET", "")
    if secret:
        ts = str(int(time.time()))
        body["timestamp"] = ts
        body["sign"] = _sign(secret, ts)

    size = estimate_bytes(body)
    if size > HARD_LIMIT:
        raise ValueError(f"飞书消息体 {size} 字节超过硬上限 {HARD_LIMIT}")
    print(f"[feishu_sender] payload_bytes={size}")

    last_error = ""
    for attempt in range(max_retries):
        resp = requests.post(
            webhook_url,
            data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
            headers={"Content-Type": "application/json; charset=utf-8"},
            timeout=15,
        )
        try:
            result = resp.json()
        except Exception:  # noqa: BLE001 - 非 JSON 响应按失败处理
            result = {}

        code = result.get("code", result.get("StatusCode"))
        msg = result.get("msg", result.get("StatusMessage", ""))
        print(f"[feishu_sender] http={resp.status_code} code={code} msg={msg}")

        if code == 0 or (code is None and resp.status_code == 200):
            return True

        if code == SIGN_ERROR_CODE:
            raise RuntimeError(f"飞书签名校验失败（{SIGN_ERROR_CODE}）：{msg}")

        if code == RATE_LIMIT_CODE:
            last_error = f"限流 {code}: {msg}"
            if attempt < max_retries - 1:
                sleep_s = _BACKOFF[min(attempt, len(_BACKOFF) - 1)]
                print(f"[feishu_sender] 触发限流，{sleep_s}s 后重试")
                time.sleep(sleep_s)
                continue

        last_error = f"code={code} msg={msg} http={resp.status_code}"
        break

    raise RuntimeError(f"飞书推送失败：{last_error}")


def should_suppress_send(dt: datetime) -> bool:
    """避开整点/半点：minute 在 [0,30] 且 second < 30 时返回 True。"""
    return dt.minute in (0, 30) and dt.second < 30
