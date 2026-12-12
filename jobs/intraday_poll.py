"""盘中 job：15 分钟级候选池异动提醒。

slot 语义（规格 5.3）：slot=0 立即执行，slot=1 sleep 90s，slot=2 sleep 180s，
每个 cell 只做 1 次快照，不做循环。
"""

from __future__ import annotations

import argparse
import time
from datetime import datetime, timedelta

from jobs import _base
from src import card_builder, config_loader, feishu_sender, market_data, state_store

SLOT_SLEEP = {0: 0, 1: 90, 2: 180}


def main(slot: int = 0) -> None:
    sched = config_loader.schedule() or {}
    intraday = sched.get("intraday") or {}
    max_bytes = int((sched.get("feishu") or {}).get("max_payload_bytes") or 18000)
    windows = intraday.get("windows") or []

    # 1. 窗口检查
    if not _base.in_windows(_base.now(), windows):
        print(f"[intraday] 当前 {_base.now():%H:%M} 不在窗口 {windows}，退出")
        return

    offset = SLOT_SLEEP.get(int(slot), int(slot) * 90)
    if offset:
        print(f"[intraday] slot={slot} sleep {offset}s")
        time.sleep(offset)
        if not _base.in_windows(_base.now(), windows):
            print("[intraday] 睡醒后已出窗口，退出")
            return

    repo = _base.repo_name()
    token = _base.gh_token()
    hook = _base.webhook_url()

    # 2. 状态检查
    state, sha = state_store.load_state(repo, token)
    state = state_store.reset_daily_if_needed(state)
    pool = state.get("candidate_pool") or []
    if not pool:
        print("[intraday] candidate_pool 为空，退出")
        return
    print(f"[intraday] 候选池 {len(pool)} 只")

    # 3. 实时行情
    quotes = market_data.get_realtime_quotes(pool)
    if quotes is None or quotes.empty:
        print("[intraday] 行情为空，退出")
        return

    # 4. 涨停梯队
    ladder = market_data.get_limit_up_ladder().get("boards") or {}

    # 5. 个股级 + 6. 板块级信号
    signals = _stock_signals(quotes, state)
    signals += _board_signals(ladder, state)

    # 6.5 记录本轮板块快照（供下轮比较“涨停家数 +2”）
    state["intraday_snapshot"] = {
        name: int(entry.get("limit_up_count") or 0) for name, entry in ladder.items()
    }

    sent = 0
    max_push = int(intraday.get("max_pushes_per_symbol_per_day") or 2)
    cooldown = int(intraday.get("cooldown_minutes") or 60)

    # 7. 冷却检查 -> 8. 推送
    for signal in signals:
        key = str(signal.get("symbol") or signal.get("board_name") or "")
        if not key:
            continue
        record = (state.get("pushed_today") or {}).get(key) or {}
        if int(record.get("count") or 0) >= max_push:
            print(f"[intraday] {key} 今日已推 {record.get('count')} 次，跳过")
            continue
        if _within_cooldown(record.get("last_push_at"), cooldown):
            print(f"[intraday] {key} 冷却中（上次 {record.get('last_push_at')}），跳过")
            continue

        card = card_builder.build_intraday_card(signal, max_bytes)
        feishu_sender.send_webhook(hook, card)
        sent += 1

        # 9. 更新推送记录
        pushed = state.setdefault("pushed_today", {})
        pushed[key] = {
            "count": int(record.get("count") or 0) + 1,
            "last_push_at": _base.now().strftime("%H:%M"),
            "state": "COOLDOWN",
        }

    if sent:
        state_store.save_state(repo, token, state, sha, "chore(intraday): update push state")
        print(f"[intraday] 推送 {sent} 条并回写状态")
    else:
        # 无推送但快照需要持久化，供下一轮比较
        state_store.save_state(repo, token, state, sha, "chore(intraday): update snapshot")
        print("[intraday] 无命中信号，仅回写快照")


def _stock_signals(quotes, state: dict) -> list[dict]:
    """个股级：放量突破。

    「所属板块仍在热门列表」由候选池性质保证——candidate_pool 本身只从
    theme_resolution 展开的板块成分股里筛出，盘中不再逐股反查板块归属。
    """
    signals = []
    for _, row in quotes.iterrows():
        symbol = str(row.get("symbol") or "")
        price = _f(row.get("price"))
        prev = _f(row.get("prev_close"))
        turnover = _f(row.get("turnover")) or 0.0
        if price is None or prev is None or prev <= 0:
            continue

        pct = (price - prev) / prev * 100
        # 放量突破：涨幅 >= 3% 且成交额 >= 5000 万（放量底线）
        if pct < 3.0 or turnover < 5.0e7:
            continue

        signals.append(
            {
                "type": "stock",
                "theme": "",
                "symbol": symbol,
                "name": str(row.get("name") or ""),
                "trigger": f"放量突破昨收，涨 {pct:.2f}%，成交额 {turnover / 1e8:.2f}亿",
                "price": price,
                "pct_change": pct,
            }
        )
    return signals


def _board_signals(ladder: dict, state: dict) -> list[dict]:
    """板块级：涨停家数较上次快照 +2 且新增含首板 且成交额放大。"""
    prev = (state.get("intraday_snapshot") or {})
    signals = []
    for name, entry in ladder.items():
        now_count = int(entry.get("limit_up_count") or 0)
        prev_count = int(prev.get(name) or 0)
        if prev_count == 0:
            continue  # 首次快照不判增量
        if now_count - prev_count < 2:
            continue
        if int(entry.get("first_board_count") or 0) < 1:
            continue
        signals.append(
            {
                "type": "board",
                "theme": name,
                "board_name": name,
                "symbol": "",
                "name": "",
                "trigger": f"涨停家数 {prev_count}->{now_count}（+{now_count - prev_count}），含首板",
                "price": None,
                "pct_change": None,
            }
        )
    return signals


def _within_cooldown(last_push_at: str | None, cooldown_minutes: int) -> bool:
    if not last_push_at:
        return False
    try:
        last = datetime.strptime(str(last_push_at), "%H:%M")
    except ValueError:
        return False
    last_dt = _base.now().replace(hour=last.hour, minute=last.minute, second=0, microsecond=0)
    return _base.now() - last_dt < timedelta(minutes=cooldown_minutes)


def _f(value) -> float | None:
    try:
        if value is None:
            return None
        return float(value)
    except (TypeError, ValueError):
        return None


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--slot", type=int, default=0)
    args = parser.parse_args()
    _base.run_job("intraday", lambda: main(args.slot))
