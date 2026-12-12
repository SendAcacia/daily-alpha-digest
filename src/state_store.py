"""跨 job 状态读写：GitHub Contents API + SHA 冲突重试。

state.json 的字段名由规格第 4.1 节固定，不要更改。
"""

from __future__ import annotations

import base64
import json
import time
from datetime import datetime
from typing import Callable
from zoneinfo import ZoneInfo

import requests

API = "https://api.github.com"
STATE_PATH = "data/state.json"
TZ = ZoneInfo("Asia/Shanghai")

_RETRY_STATUS = {409, 422}
_BACKOFF = [1, 2, 4]


def _headers(token: str) -> dict[str, str]:
    return {
        "Authorization": f"Bearer {token}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
    }


def _today() -> str:
    return datetime.now(TZ).strftime("%Y-%m-%d")


def load_state(repo: str, token: str, path: str = STATE_PATH) -> tuple[dict, str | None]:
    """GET /repos/{repo}/contents/data/state.json，返回 (state_dict, sha)。

    文件不存在时返回 ({}, None)。
    """
    url = f"{API}/repos/{repo}/contents/{path}"
    resp = requests.get(url, headers=_headers(token), timeout=30)
    if resp.status_code == 404:
        return {}, None
    resp.raise_for_status()
    payload = resp.json()
    raw = base64.b64decode(payload["content"]).decode("utf-8")
    state = json.loads(raw) if raw.strip() else {}
    return state, payload["sha"]


def merge_state(local: dict, remote: dict) -> dict:
    """冲突合并策略（规格 4.1）。

    - date 不同：以较新的 date 为准，重置 pushed_today 和 candidate_pool
    - date 相同：pushed_today 按 symbol 取 count 较大者、last_push_at 较晚者
    - candidate_pool 以 remote 为准（盘后写入后盘中只读）
    - theme_resolution 以 resolved_at 较晚者为准
    """
    local_date = str(local.get("date") or "")
    remote_date = str(remote.get("date") or "")

    if local_date != remote_date:
        newer, _older = (local, remote) if local_date > remote_date else (remote, local)
        merged = dict(newer)
        # 新的一天：推送计数与候选池归零
        merged["pushed_today"] = {}
        merged["candidate_pool"] = []
        return merged

    merged = dict(remote)

    # pushed_today：逐 symbol 取 count 大、时间晚
    pushed = dict(remote.get("pushed_today") or {})
    for symbol, entry in (local.get("pushed_today") or {}).items():
        cur = pushed.get(symbol)
        if cur is None:
            pushed[symbol] = entry
            continue
        merged_entry = dict(cur)
        if int(entry.get("count", 0)) > int(cur.get("count", 0)):
            merged_entry["count"] = entry.get("count")
            merged_entry["state"] = entry.get("state", merged_entry.get("state"))
        if str(entry.get("last_push_at") or "") > str(cur.get("last_push_at") or ""):
            merged_entry["last_push_at"] = entry.get("last_push_at")
        pushed[symbol] = merged_entry
    merged["pushed_today"] = pushed

    # candidate_pool 以 remote 为准
    merged["candidate_pool"] = list(remote.get("candidate_pool") or [])

    # theme_resolution 取 resolved_at 较晚者
    local_res = local.get("theme_resolution") or {}
    remote_res = remote.get("theme_resolution") or {}
    if local_res and _latest_resolved_at(local_res) > _latest_resolved_at(remote_res):
        merged["theme_resolution"] = local_res
    else:
        merged["theme_resolution"] = remote_res

    return merged


def _latest_resolved_at(resolution: dict) -> str:
    stamps = [
        str(v.get("resolved_at") or "")
        for v in resolution.values()
        if isinstance(v, dict)
    ]
    return max(stamps) if stamps else ""


def save_state(
    repo: str,
    token: str,
    state: dict,
    sha: str | None,
    message: str,
    path: str = STATE_PATH,
    merge_fn: Callable[[dict, dict], dict] | None = None,
) -> str:
    """PUT 更新 state.json，带 sha。冲突时重新 GET、合并、重试（最多 3 次）。

    返回新的 sha。
    """
    merge_fn = merge_fn or merge_state
    url = f"{API}/repos/{repo}/contents/{path}"
    body_base = {
        "message": message,
        "content": base64.b64encode(
            json.dumps(state, ensure_ascii=False, indent=2).encode("utf-8")
        ).decode("ascii"),
    }

    last_resp = None
    current = dict(state)
    current_sha = sha

    for attempt in range(len(_BACKOFF) + 1):
        body = dict(body_base)
        if current_sha:
            body["sha"] = current_sha
        body["content"] = base64.b64encode(
            json.dumps(current, ensure_ascii=False, indent=2).encode("utf-8")
        ).decode("ascii")

        resp = requests.put(url, headers=_headers(token), json=body, timeout=30)
        last_resp = resp
        if resp.status_code in (200, 201):
            return resp.json()["content"]["sha"]

        if resp.status_code not in _RETRY_STATUS:
            resp.raise_for_status()

        # 冲突：拉最新、合并、退避重试
        if attempt < len(_BACKOFF):
            time.sleep(_BACKOFF[attempt])
            try:
                remote, remote_sha = load_state(repo, token, path)
            except Exception:  # noqa: BLE001 - 拿不到最新内容时保留本地重试
                continue
            current = merge_fn(current, remote)
            current_sha = remote_sha

    if last_resp is not None:
        last_resp.raise_for_status()
    raise RuntimeError("save_state: 重试耗尽仍无法写入 state.json")


def reset_daily_if_needed(state: dict) -> dict:
    """跨日重置：date 变了就清空当日推送与候选池，theme_resolution 保留。"""
    today = _today()
    if state.get("date") != today:
        state["date"] = today
        state["pushed_today"] = {}
        state["candidate_pool"] = []
    return state
