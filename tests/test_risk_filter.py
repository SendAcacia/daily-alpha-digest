"""验收 2/3/7：退市风险硬排除、软降权、次新股排除。"""

from __future__ import annotations

import pytest

from src import risk_filter


@pytest.fixture()
def filters():
    return {
        "hard_exclude": {
            "st_status": True,
            "delisting_financial": {
                "main_board_revenue_threshold": 3.0e8,
                "star_chinext_revenue_threshold": 1.0e8,
                "audit_opinion_blacklist": ["无法表示意见", "否定意见"],
            },
            "regulatory": {"csrc_investigation_months": 6, "public_censure_active": True},
            "new_stock": {"min_listed_trading_days": 60},
        },
        "soft_penalty": {
            "negative_deducted_profit_but_revenue_ok": -15,
            "inquiry_letter_unresolved_12m": -10,
            "major_shareholder_reduction_3m_over_2pct": -8,
            "earnings_forecast_continue_loss_and_q3_revenue_below_2e8": "hard_exclude",
        },
        "liquidity": {"min_avg_turnover_20d": 5.0e7, "min_price": 2.0, "max_price": 300.0},
    }


def test_stock_is_hard_excluded(filters):
    excluded, reason = risk_filter.hard_exclude("000001", {"is_st": True}, filters)
    assert excluded is True
    assert "ST" in reason


def test_financial_combo_is_hard_excluded(filters):
    """主板：扣非为负 + 扣除后营收 2.5 亿 < 3 亿 -> 硬排除。"""
    info = {
        "board": "main",
        "net_profit": -1.0e8,
        "deducted_net_profit": -1.2e8,
        "deducted_revenue": 2.5e8,
    }
    excluded, reason = risk_filter.hard_exclude("600001", info, filters)
    assert excluded is True, reason
    assert "财务退市组合指标" in reason


def test_soft_penalty_keeps_stock_but_deducts(filters):
    """扣非为负但营收 5 亿 -> 保留且扣 15 分。"""
    info = {
        "board": "main",
        "name": "测试股",
        "net_profit": 0.5e8,
        "deducted_net_profit": -0.3e8,
        "deducted_revenue": 5.0e8,
    }
    excluded, _ = risk_filter.hard_exclude("600002", info, filters)
    assert excluded is False

    penalty, reasons = risk_filter.soft_penalty("600002", info, filters)
    assert penalty == -15
    assert reasons

    result = risk_filter.apply_filters(
        [{"symbol": "600002", "name": "测试股", "score": 80.0, "info": info}], filters
    )
    assert len(result) == 1
    assert result[0]["score"] == 65.0
    assert result[0]["raw_score"] == 80.0
    assert result[0]["penalty"] == -15
    assert result[0]["flags"]


def test_new_stock_is_hard_excluded(filters):
    """上市 30 个交易日 < 60 -> 硬排除。"""
    info = {"listed_trading_days": 30}
    excluded, reason = risk_filter.hard_exclude("301001", info, filters)
    assert excluded is True
    assert "次新" in reason


def test_audit_opinion_blacklist(filters):
    info = {"audit_opinion": "无法表示意见"}
    excluded, reason = risk_filter.hard_exclude("600003", info, filters)
    assert excluded is True
    assert "审计意见" in reason


def test_apply_filters_sorts_by_adjusted_score(filters):
    candidates = [
        {"symbol": "A", "score": 70.0, "info": {"deducted_net_profit": -1.0}},
        {"symbol": "B", "score": 75.0, "info": {}},
    ]
    result = risk_filter.apply_filters(candidates, filters)
    # A 扣 15 分 -> 55，B 保持 75
    assert [c["symbol"] for c in result] == ["B", "A"]
