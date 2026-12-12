"""验收 1：主题解析。只改配置不改代码即可新增主题。"""

from __future__ import annotations

import pytest

from src import theme_resolver


def test_keyword_in_mapping_resolves_with_score(monkeypatch):
    """配置里的关键词（低空经济）能解析到板块代码并给出匹配得分。"""
    monkeypatch.setattr(
        theme_resolver,
        "_fetch_concept_boards",
        lambda: [
            {"code": "BK1234", "name": "低空经济"},
            {"code": "BK0437", "name": "食品饮料"},
            {"code": "BK0477", "name": "白酒"},
            {"code": "BK1024", "name": "宠物经济"},
            {"code": "BK0555", "name": "半导体"},
        ],
    )

    mapping = {
        "科技": {"keywords": ["低空经济", "半导体"], "priority": "high"},
    }
    result = theme_resolver.resolve_themes(mapping)

    assert "科技" in result
    conf = result["科技"]
    assert "BK1234" in conf["codes"]
    assert conf["matched_keywords"]["低空经济"] == "BK1234"
    assert conf["match_scores"]["低空经济"] >= 0.6
    assert conf["resolved_at"]
    assert conf["warnings"] == []


def test_new_theme_needs_config_only(monkeypatch):
    """新增主题只写配置（传 dict），不需要改任何 Python 代码。"""
    monkeypatch.setattr(
        theme_resolver,
        "_fetch_concept_boards",
        lambda: [{"code": "BK9999", "name": "商业航天"}],
    )

    mapping = {"新主题": {"keywords": ["商业航天"], "priority": "medium"}}
    result = theme_resolver.resolve_themes(mapping)

    assert result["新主题"]["codes"] == ["BK9999"]
    assert result["新主题"]["match_scores"]["商业航天"] == 1.0


def test_unmatched_keyword_goes_to_warnings(monkeypatch):
    monkeypatch.setattr(
        theme_resolver,
        "_fetch_concept_boards",
        lambda: [{"code": "BK0437", "name": "食品饮料"}],
    )

    result = theme_resolver.resolve_themes(
        {"消费": {"keywords": ["食品饮料", "完全不存在的东西"], "priority": "high"}}
    )

    assert result["消费"]["codes"] == ["BK0437"]
    assert any("完全不存在的东西" in w for w in result["消费"]["warnings"])


def test_real_config_mapping_is_loadable():
    """仓库里的 config/theme_mapping.yaml 能被解析（不依赖网络）。"""
    from src import config_loader

    mapping = config_loader.theme_mapping()
    assert "消费" in mapping
    assert "低空经济" in mapping["科技"]["keywords"]
