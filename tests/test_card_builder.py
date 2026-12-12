"""验收 4：飞书卡片字节预算与溢出列表。"""

from __future__ import annotations

from src import card_builder


def _make_picks(n: int) -> list[dict]:
    reason = "板块3日涨幅排名第2，主力资金连续三日净流入，量能持续放大且突破前高" * 3  # 约 100+ 字
    return [
        {
            "symbol": f"60000{i}",
            "name": f"测试股{i}",
            "theme": "消费",
            "industry": "白酒",
            "score": 90.0 - i,
            "reason": reason,
            "info": {},
        }
        for i in range(n)
    ]


def test_postmarket_card_within_budget_and_overflow_not_empty():
    picks = _make_picks(10)
    hot_themes = [{"theme": "消费", "score": 88.0, "boards": ["BK0437"], "reason": "x"}]

    card, overflow = card_builder.build_postmarket_card("2026-12-12", hot_themes, picks, 18000)

    size = card_builder.estimate_bytes(card)
    assert size <= 18000, f"主卡片 {size} 字节超出预算"
    assert overflow, "10 只输入、top_n_card=5 时溢出列表不应为空"
    assert len(overflow) == 5


def test_estimate_bytes_counts_chinese_as_3_bytes():
    assert card_builder.estimate_bytes("中") == 3
    assert card_builder.estimate_bytes("a") == 1


def test_budget_trim_puts_extra_into_overflow():
    """预算被压到很小的时候，正文放不下 5 只，剩下的也必须进溢出。"""
    picks = _make_picks(10)
    card, overflow = card_builder.build_postmarket_card("2026-12-12", [], picks, 1200)

    assert card_builder.estimate_bytes(card) <= 1200
    assert len(overflow) >= 5


def test_premarket_card_puts_only_high_impact():
    news = [
        {"title": "央行宣布降准0.5个百分点", "summary": "释放长期资金约1万亿", "impact_level": "高", "related_themes": ["消费"]},
        {"title": "某公司中标大单", "summary": "金额 3 亿", "impact_level": "中", "related_themes": ["科技"]},
        {"title": "国常会部署稳增长", "summary": "强调扩大内需", "impact_level": "高", "related_themes": ["消费"]},
    ]
    resolution = {"消费": {"codes": ["BK0437"], "matched_keywords": {}, "resolved_at": "", "warnings": []}}

    card = card_builder.build_premarket_card(resolution, news, 18000)
    text = str(card)

    assert "降准" in text
    assert "国常会" in text
    assert "中标大单" not in text, "中等影响不应进盘前正文"
    assert card_builder.estimate_bytes(card) <= 18000


def test_intraday_card_contains_single_signal():
    signal = {
        "type": "stock",
        "theme": "消费",
        "symbol": "600519",
        "name": "贵州茅台",
        "trigger": "放量突破昨收，涨 5.20%",
        "price": 1680.0,
        "pct_change": 5.2,
    }
    card = card_builder.build_intraday_card(signal, 18000)
    text = str(card)

    assert "贵州茅台" in text
    assert "600519" in text
    assert card_builder.estimate_bytes(card) <= 18000
