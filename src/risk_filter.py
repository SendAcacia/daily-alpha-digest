"""退市风险硬排除 + 软降权。

info 字典的键名（由 market_data.get_financial_snapshot 组装，规格未固定、此处约定）：
  name, board('main'|'star'|'chinext'), is_st,
  listed_trading_days, net_profit, deducted_net_profit, revenue, deducted_revenue,
  audit_opinion, forecast_type, q3_revenue,
  csrc_investigation_days_ago, public_censure_active,
  inquiry_letter_unresolved_12m, major_shareholder_reduction_3m_pct,
  avg_turnover_20d, price
"""

from __future__ import annotations

from datetime import datetime
from zoneinfo import ZoneInfo

TZ = ZoneInfo("Asia/Shanghai")
PENALTY_FLOOR = -50.0


def _is_main_board(board: str | None) -> bool:
    return (board or "").lower() in {"main", "sh", "sz", "主板"}


def hard_exclude(symbol: str, info: dict, filters: dict) -> tuple[bool, str]:
    """返回 (是否排除, 原因)。检查顺序严格按规格 4.3。"""
    hard = (filters or {}).get("hard_exclude") or {}
    info = info or {}

    # 1. ST / *ST
    if hard.get("st_status") and info.get("is_st"):
        return True, "ST/*ST 状态"

    # 2. 财务退市组合指标：净利润与扣非孰低为负 + 扣除后营收低于阈值
    delist_conf = hard.get("delisting_financial") or {}
    main_threshold = float(delist_conf.get("main_board_revenue_threshold") or 3.0e8)
    growth_threshold = float(delist_conf.get("star_chinext_revenue_threshold") or 1.0e8)
    threshold = main_threshold if _is_main_board(info.get("board")) else growth_threshold

    profits = [
        info.get("net_profit"),
        info.get("deducted_net_profit"),
    ]
    numeric_profits = [float(p) for p in profits if p is not None]
    deducted_revenue = info.get("deducted_revenue")
    if numeric_profits and min(numeric_profits) < 0 and deducted_revenue is not None:
        if float(deducted_revenue) < threshold:
            return True, (
                f"财务退市组合指标：孰低净利润 {min(numeric_profits):.2f} < 0 且 "
                f"扣除后营收 {float(deducted_revenue):.2f} < 阈值 {threshold:.2e}"
            )

    # 3. 审计意见黑名单
    blacklist = delist_conf.get("audit_opinion_blacklist") or []
    opinion = (info.get("audit_opinion") or "").strip()
    if opinion and any(bad in opinion for bad in blacklist):
        return True, f"审计意见黑名单：{opinion}"

    # 4. 证监会立案 N 个月内
    reg = hard.get("regulatory") or {}
    months = int(reg.get("csrc_investigation_months") or 6)
    days_ago = info.get("csrc_investigation_days_ago")
    if days_ago is not None and int(days_ago) <= months * 30:
        return True, f"证监会立案 {int(days_ago)} 天前（{months} 个月内）"

    # 5. 交易所公开谴责未整改
    if reg.get("public_censure_active") and info.get("public_censure_active"):
        return True, "交易所公开谴责未整改"

    # 6. 上市不满 N 个交易日
    min_days = int((hard.get("new_stock") or {}).get("min_listed_trading_days") or 60)
    listed_days = info.get("listed_trading_days")
    if listed_days is not None and int(listed_days) < min_days:
        return True, f"次新股：上市仅 {int(listed_days)} 个交易日（要求 >= {min_days}）"

    # 7. 年报季（1-4 月）：业绩预告续亏 + 前三季度营收 < 2 亿 → 升级为硬排除
    penalty_conf = (filters or {}).get("soft_penalty") or {}
    upgrade = penalty_conf.get("earnings_forecast_continue_loss_and_q3_revenue_below_2e8")
    if upgrade == "hard_exclude" and 1 <= datetime.now(TZ).month <= 4:
        forecast = (info.get("forecast_type") or "").strip()
        q3_revenue = info.get("q3_revenue")
        if any(k in forecast for k in ("续亏", "预亏")) and q3_revenue is not None:
            if float(q3_revenue) < 2.0e8:
                return True, (
                    f"年报季规则：业绩预告{forecast} 且前三季度营收 "
                    f"{float(q3_revenue):.2e} < 2e8"
                )

    # 8. 流动性下限（filters.liquidity，超出规格 7 步的补充项，保证配置项生效）
    liq = (filters or {}).get("liquidity") or {}
    turnover = info.get("avg_turnover_20d")
    min_turnover = liq.get("min_avg_turnover_20d")
    if turnover is not None and min_turnover is not None:
        if float(turnover) < float(min_turnover):
            return True, f"流动性不足：20日均成交额 {float(turnover):.2e} < {float(min_turnover):.2e}"

    price = info.get("price")
    if price is not None:
        low = liq.get("min_price")
        high = liq.get("max_price")
        if low is not None and float(price) < float(low):
            return True, f"股价 {float(price):.2f} 低于下限 {low}"
        if high is not None and float(price) > float(high):
            return True, f"股价 {float(price):.2f} 高于上限 {high}"

    return False, ""


def soft_penalty(symbol: str, info: dict, filters: dict) -> tuple[float, list[str]]:
    """返回 (扣分, 原因列表)。扣分叠加，最低 -50。"""
    conf = (filters or {}).get("soft_penalty") or {}
    info = info or {}
    penalty = 0.0
    reasons: list[str] = []

    # 扣非为负但营收达标（营收达标说明没触发硬排除）
    if info.get("deducted_net_profit") is not None and float(info["deducted_net_profit"]) < 0:
        value = conf.get("negative_deducted_profit_but_revenue_ok")
        if value not in (None, "hard_exclude"):
            penalty += float(value)
            reasons.append(f"扣非为负（{float(value):+.0f}）")

    if info.get("inquiry_letter_unresolved_12m"):
        value = conf.get("inquiry_letter_unresolved_12m")
        if value not in (None, "hard_exclude"):
            penalty += float(value)
            reasons.append(f"问询函12个月未回复（{float(value):+.0f}）")

    reduction = info.get("major_shareholder_reduction_3m_pct")
    if reduction is not None and float(reduction) > 2.0:
        value = conf.get("major_shareholder_reduction_3m_over_2pct")
        if value not in (None, "hard_exclude"):
            penalty += float(value)
            reasons.append(f"大股东3个月减持{float(reduction):.1f}%（{float(value):+.0f}）")

    penalty = max(PENALTY_FLOOR, penalty)
    return penalty, reasons


def apply_filters(candidates: list[dict], filters: dict) -> list[dict]:
    """对 alphasift 输出逐个执行 hard_exclude + soft_penalty。

    硬排除的丢弃；软降权的在 score 上扣减并写入 flags。
    返回按调整后 score 降序的列表。
    """
    kept: list[dict] = []

    for cand in candidates or []:
        symbol = str(cand.get("symbol") or "")
        info = cand.get("info") or {}

        excluded, reason = hard_exclude(symbol, info, filters)
        if excluded:
            print(f"[risk_filter] EXCLUDE {symbol} {info.get('name','')} -> {reason}")
            continue

        penalty, reasons = soft_penalty(symbol, info, filters)
        base_score = float(cand.get("score") or 0.0)
        adjusted = round(base_score + penalty, 2)

        item = dict(cand)
        item["score"] = adjusted
        item["raw_score"] = base_score
        item["penalty"] = penalty
        item["flags"] = reasons
        if reasons:
            print(
                f"[risk_filter] PENALTY {symbol} {info.get('name','')} "
                f"{base_score:.2f} -> {adjusted:.2f} ({'; '.join(reasons)})"
            )
        kept.append(item)

    kept.sort(key=lambda x: float(x.get("score") or 0.0), reverse=True)
    print(f"[risk_filter] 输入 {len(candidates or [])} 只，保留 {len(kept)} 只")
    return kept
