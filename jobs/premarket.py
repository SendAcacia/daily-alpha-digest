"""盘前 job：主题解析 -> 隔夜资讯 -> 归档补录 -> 推送 -> 回写状态。

严格按规格 5.1 的六步顺序。
"""

from __future__ import annotations

import json
import os

from jobs import _base
from src import card_builder, config_loader, dsa_client, feishu_sender, ledger, market_data
from src import state_store, theme_resolver

OUTPUT_DIR = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data"
)


def main() -> None:
    repo = _base.repo_name()
    token = _base.gh_token()
    hook = _base.webhook_url()
    max_bytes = int((config_loader.schedule().get("feishu") or {}).get("max_payload_bytes") or 18000)

    # 1. 载入状态 + 跨日重置
    state, sha = state_store.load_state(repo, token)
    state = state_store.reset_daily_if_needed(state)
    print(f"[premarket] state.date={state.get('date')}")

    # 2. 主题解析（写 state + data/theme_resolution.json）
    resolution = theme_resolver.resolve_themes(config_loader.theme_mapping())
    state["theme_resolution"] = resolution
    _dump_resolution(resolution, repo, token)
    active_themes = [t for t, v in resolution.items() if (v or {}).get("codes")]
    print(f"[premarket] 活跃主题：{active_themes or '无'}")

    # 3. 隔夜资讯，只保留与已解析主题有交集的条目
    news = dsa_client.fetch_overnight_news()
    active_set = set(active_themes)
    filtered = [n for n in news if active_set & set(n.get("related_themes") or [])]
    if not filtered:
        print("[premarket] 无与活跃主题相关的资讯，卡片将显示空态")
    print(f"[premarket] 资讯 {len(news)} 条，主题相关 {len(filtered)} 条")

    # 4. 补录上一交易日候选池开盘价
    prev_day = _base.prev_trading_day()
    prev_codes = [str(r.get("code")) for r in ledger._read() if r.get("date") == prev_day]  # noqa: SLF001
    if prev_codes:
        quotes = market_data.get_realtime_quotes(prev_codes)
        ledger.fill_entry_price(prev_day, quotes)
    else:
        print(f"[premarket] 上一交易日 {prev_day} 无 ledger 记录，跳过开盘价补录")

    # 5. 构建并推送卡片
    card = card_builder.build_premarket_card(resolution, filtered, max_bytes)
    if feishu_sender.should_suppress_send(_base.now()):
        print("[premarket] 命中整点/半点静默窗口，仍按定时任务推送（dispatch 为精确定时）")
    feishu_sender.send_webhook(hook, card)

    # 6. 回写状态
    new_sha = state_store.save_state(repo, token, state, sha, "chore(premarket): update state")
    print(f"[premarket] state saved, sha={new_sha[:8]}")


def _dump_resolution(resolution: dict, repo: str, token: str) -> None:
    """写本地文件并提交到仓库（Actions 结束后本地文件会丢，必须落库）。"""
    os.makedirs(OUTPUT_DIR, exist_ok=True)
    path = os.path.join(OUTPUT_DIR, "theme_resolution.json")
    payload = json.dumps(resolution, ensure_ascii=False, indent=2)
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(payload)
    print(f"[premarket] theme_resolution 写入本地 {path}")
    _commit_file(repo, token, "data/theme_resolution.json", payload,
                 "chore(premarket): update theme_resolution.json")

    # 板块列表缓存同样要落库，否则下次所有实时源失败时无兜底可用
    cache_path = theme_resolver.CACHE_PATH
    if os.path.exists(cache_path):
        with open(cache_path, "r", encoding="utf-8") as fh:
            cache_payload = fh.read()
        _commit_file(repo, token, "data/theme_boards_cache.json", cache_payload,
                     "chore(premarket): update theme_boards_cache.json")


def _commit_file(repo: str, token: str, path: str, payload: str, message: str) -> None:
    import base64

    import requests

    api = f"https://api.github.com/repos/{repo}/contents/{path}"
    headers = {
        "Authorization": f"Bearer {token}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
    }
    body = {
        "message": message,
        "content": base64.b64encode(payload.encode("utf-8")).decode("ascii"),
    }
    try:
        cur = requests.get(api, headers=headers, timeout=20)
        if cur.status_code == 200:
            body["sha"] = cur.json()["sha"]
        resp = requests.put(api, headers=headers, json=body, timeout=30)
        if resp.status_code in (200, 201):
            print(f"[premarket] {path} 已提交")
        else:
            print(f"[premarket] WARN {path} 提交失败 http={resp.status_code}")
    except Exception as exc:  # noqa: BLE001 - 非关键路径，不阻塞主流程
        print(f"[premarket] WARN {path} 提交异常：{exc}")


if __name__ == "__main__":
    _base.run_job("premarket", main)
