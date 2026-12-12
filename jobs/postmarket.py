"""盘后 job：热门主题 -> 候选全集 -> alphasift 初筛 -> 风险过滤 -> 推送 -> 归档。

严格按规格 5.2 的十二步顺序。
"""

from __future__ import annotations

import os

import pandas as pd

from jobs import _base
from src import (
    alphasift_runner,
    card_builder,
    config_loader,
    feishu_sender,
    ledger,
    market_data,
    risk_filter,
    state_store,
    theme_resolver,
)

DATA_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data")


def main() -> None:
    repo = _base.repo_name()
    token = _base.gh_token()
    hook = _base.webhook_url()
    sched = config_loader.schedule() or {}
    post_conf = sched.get("postmarket") or {}
    max_bytes = int((sched.get("feishu") or {}).get("max_payload_bytes") or 18000)
    top_pool = int(post_conf.get("top_n_candidate_pool") or 30)
    filters = config_loader.filters() or {}

    # 1. 载入状态
    state, sha = state_store.load_state(repo, token)
    state = state_store.reset_daily_if_needed(state)
    today = state.get("date") or _base.today_str()

    # 2. 热门主题
    hot_themes = theme_resolver.get_hot_themes(days=3, top_k=5)
    print(f"[postmarket] 热门主题 {len(hot_themes)} 个：{[t['theme'] for t in hot_themes]}")

    # 3. 展开板块成分股，形成候选全集
    resolution = state.get("theme_resolution") or {}
    board_pairs: list[tuple[str, str | None]] = []
    for conf in resolution.values():
        board_names = conf.get("board_names") or {}
        for code in conf.get("codes") or []:
            board_pairs.append((code, board_names.get(code)))
    for theme in hot_themes:
        for code in theme.get("boards") or []:
            board_pairs.append((code, theme.get("theme")))

    seen: set[str] = set()
    universe: list[str] = []
    for code, name in board_pairs:
        if not code or code in seen:
            continue
        seen.add(code)
        codes = market_data.get_board_constituents(code, name)
        print(f"[postmarket] 板块 {code}({name or '-'}) -> {len(codes)} 只成分股")
        universe.extend(codes)
    universe = list(dict.fromkeys(universe))
    print(f"[postmarket] 候选全集 {len(universe)} 只（板块 {len(seen)} 个）")

    if not universe:
        print("[postmarket] WARN 板块成分股全部失败，降级为全市场候选")
        snapshot = market_data.get_market_snapshot()
        if snapshot is not None and not snapshot.empty:
            universe = snapshot["symbol"].tolist()
        print(f"[postmarket] 降级后候选全集 {len(universe)} 只")

    if not universe:
        print("[postmarket] 候选全集仍为空，终止（不推送空卡片）")
        raise RuntimeError("候选全集为空：板块成分股与全市场快照均拉取失败")

    # 4. 生成 industry_map.csv
    industry_map_file = _write_industry_map(universe, hot_themes)

    # 5. 调 alphasift（把 st_status 映射为 exclude_st）；不可用时降级内置因子打分
    override = {}
    if (filters.get("hard_exclude") or {}).get("st_status"):
        override["exclude_st"] = True
    output_json = os.path.join(DATA_DIR, "alphasift_output.json")
    try:
        candidates = alphasift_runner.run_alphasift(industry_map_file, output_json, override)
        print(f"[postmarket] alphasift 返回 {len(candidates)} 只")
    except Exception as exc:  # noqa: BLE001
        print(f"[postmarket] WARN alphasift 不可用：{exc}")
        print("[postmarket] 降级内置因子打分（纯规则，保证股票池链路可用）")
        quotes = market_data.get_realtime_quotes(universe)
        candidates = alphasift_runner.fallback_screen(quotes)
        print(f"[postmarket] 内置打分产出 {len(candidates)} 只")

    # 6. 风险过滤
    candidates = _attach_info(candidates)
    filtered = risk_filter.apply_filters(candidates, filters)

    # 7. 写候选池
    pool = filtered[:top_pool]
    state["candidate_pool"] = [c["symbol"] for c in pool]
    state["candidate_meta"] = {
        c["symbol"]: {
            "name": c.get("name") or (c.get("info") or {}).get("name") or "",
            "theme": c.get("theme") or "",
            "score": c.get("score"),
            "entry_price": None,
        }
        for c in pool
    }
    print(f"[postmarket] 候选池写入 {len(pool)} 只")

    # 8. 卡片 + 溢出二次推送
    card, overflow = card_builder.build_postmarket_card(today, hot_themes, filtered, max_bytes)
    feishu_sender.send_webhook(hook, card)
    if overflow:
        lines = [f"【溢出候选 {len(overflow)} 只】"]
        for item in overflow[:40]:
            lines.append(f"{item.get('symbol')} {item.get('name') or (item.get('info') or {}).get('name','')}")
        feishu_sender.send_webhook(hook, card_builder.build_text_payload("\n".join(lines)))

    # 9. 归档前 5 只
    ledger.append_picks(today, filtered[: int(post_conf.get("top_n_card") or 5)])

    # 10. 补录历史 d1/d3/d5
    codes = [str(r.get("code")) for r in ledger._read() if r.get("entry_price")]  # noqa: SLF001
    if codes:
        quotes = market_data.get_realtime_quotes(codes)
        ledger.fill_forward_returns(today, quotes, market_data.get_hs300_close())

    # 11. 回写状态
    new_sha = state_store.save_state(repo, token, state, sha, "chore(postmarket): update state")
    print(f"[postmarket] state saved, sha={new_sha[:8]}")

    # 12. 周五追加周报
    if _base.now().weekday() == 4:
        print("[postmarket] 今天是周五，触发周报")
        from jobs import weekly_review

        weekly_review.main()


def _write_industry_map(universe: list[str], hot_themes: list[dict]) -> str:
    """data/industry_map.csv：code,name,industry,concepts,board_heat。"""
    os.makedirs(DATA_DIR, exist_ok=True)
    heat_by_board = {}
    for theme in hot_themes:
        for board in theme.get("boards") or []:
            heat_by_board[board] = theme.get("score")

    quotes = market_data.get_realtime_quotes(universe)
    name_map = {}
    if quotes is not None and not quotes.empty:
        name_map = dict(zip(quotes["symbol"], quotes["name"]))

    rows = [
        {
            "code": code,
            "name": name_map.get(code, ""),
            "industry": "",
            "concepts": "",
            "board_heat": max(heat_by_board.values()) if heat_by_board else "",
        }
        for code in universe
    ]
    path = os.path.join(DATA_DIR, "industry_map.csv")
    pd.DataFrame(rows).to_csv(path, index=False, encoding="utf-8")
    print(f"[postmarket] industry_map 写入 {path}（{len(rows)} 行）")
    return path


def _attach_info(candidates: list[dict], max_enrich: int = 60) -> list[dict]:
    """补充财务/上市/流动性快照，供 risk_filter 使用。

    财务接口是逐股请求，只对前 max_enrich 只补充（按 score 已降序），
    避免几百只候选把 Actions 跑成串行请求地狱。
    """
    out = []
    for idx, cand in enumerate(candidates):
        info = dict(cand.get("info") or {})
        symbol = str(cand.get("symbol") or "")

        if not info and idx < max_enrich:
            snap = market_data.get_financial_snapshot(symbol)
            info.update(snap)
            listed = market_data.get_listing_date(symbol)
            if listed:
                info["listed_date"] = listed
                info["listed_trading_days"] = _trading_days_since(listed)

        info.setdefault("name", cand.get("name") or "")
        cand = dict(cand)
        cand["info"] = info
        out.append(cand)
    print(f"[postmarket] 补充财务快照 {min(len(candidates), max_enrich)} 只")
    return out


def _trading_days_since(date_str: str) -> int | None:
    from datetime import datetime

    try:
        start = datetime.strptime(date_str, "%Y-%m-%d").date()
    except (TypeError, ValueError):
        return None
    from jobs._base import now

    days = 0
    cursor = start
    end = now().date()
    while cursor < end:
        cursor = cursor.fromordinal(cursor.toordinal() + 1)
        if cursor.weekday() < 5:
            days += 1
    return days


if __name__ == "__main__":
    _base.run_job("postmarket", main)
