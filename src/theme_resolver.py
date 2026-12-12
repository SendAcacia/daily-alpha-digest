"""三层主题解析。

第 1 层：config/theme_mapping.yaml 的 keywords
第 2 层：东财概念板块全量表 + difflib 模糊匹配（阈值 0.6）
第 3 层：不在这里做，由 market_data.get_board_constituents(code) 实时拉
"""

from __future__ import annotations

import difflib
import json
import os
import time
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

TZ = ZoneInfo("Asia/Shanghai")
MATCH_THRESHOLD = 0.6
CACHE_PATH = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    "data",
    "theme_boards_cache.json",
)


def _now_iso() -> str:
    return datetime.now(TZ).isoformat(timespec="seconds")


def _fetch_from_eastmoney() -> list[dict[str, str]]:
    import akshare as ak

    df = ak.stock_board_concept_name_em()
    out: list[dict[str, str]] = []
    for _, row in df.iterrows():
        code = str(row.get("板块代码") or "").strip()
        name = str(row.get("板块名称") or "").strip()
        if code and name:
            out.append({"code": code, "name": name})
    return out


def _fetch_from_ths() -> list[dict[str, str]]:
    """备源：同花顺概念板块。东财 push2 在海外 IP 常 502。"""
    import akshare as ak

    df = ak.stock_board_concept_name_ths()
    out: list[dict[str, str]] = []
    for _, row in df.iterrows():
        code = str(row.get("code") or row.get("板块代码") or "").strip()
        name = str(row.get("name") or row.get("板块名称") or "").strip()
        if code and name:
            out.append({"code": code, "name": name})
    return out


def _load_board_cache() -> list[dict[str, str]]:
    try:
        with open(CACHE_PATH, "r", encoding="utf-8") as fh:
            data = json.load(fh)
        boards = data.get("boards") or []
        return [b for b in boards if b.get("code") and b.get("name")]
    except Exception:  # noqa: BLE001
        return []


def _save_board_cache(boards: list[dict[str, str]]) -> None:
    try:
        os.makedirs(os.path.dirname(CACHE_PATH), exist_ok=True)
        with open(CACHE_PATH, "w", encoding="utf-8") as fh:
            json.dump(
                {"updated_at": _now_iso(), "boards": boards}, fh, ensure_ascii=False, indent=2
            )
        print(f"[theme_resolver] 板块列表缓存已更新（{len(boards)} 个）")
    except Exception as exc:  # noqa: BLE001
        print(f"[theme_resolver] 板块列表缓存写入失败：{exc}")


def _fetch_concept_boards() -> list[dict[str, str]]:
    """拉东财概念板块全量列表，失败时多源重试并回退缓存。

    顺序：东财(3 次退避) -> 同花顺(2 次) -> data/theme_boards_cache.json
    全部失败才抛异常。
    """
    errors: list[str] = []

    for attempt in range(3):
        try:
            boards = _fetch_from_eastmoney()
            if boards:
                _save_board_cache(boards)
                return boards
            errors.append(f"东财返回空列表（第 {attempt + 1} 次）")
        except Exception as exc:  # noqa: BLE001
            errors.append(f"东财失败：{exc.__class__.__name__}: {exc}")
            print(f"[theme_resolver] 东财第 {attempt + 1} 次失败：{exc.__class__.__name__}")
            time.sleep(2 ** attempt)

    for attempt in range(2):
        try:
            boards = _fetch_from_ths()
            if boards:
                _save_board_cache(boards)
                return boards
            errors.append(f"同花顺返回空列表（第 {attempt + 1} 次）")
        except Exception as exc:  # noqa: BLE001
            errors.append(f"同花顺失败：{exc.__class__.__name__}: {exc}")
            print(f"[theme_resolver] 同花顺第 {attempt + 1} 次失败：{exc.__class__.__name__}")
            time.sleep(2)

    cached = _load_board_cache()
    if cached:
        print(f"[theme_resolver] WARN 实时源全部失败，回退本地缓存（{len(cached)} 个板块）")
        return cached

    raise RuntimeError("板块列表拉取失败且无缓存兜底：" + " | ".join(errors[-4:]))


def _match_score(keyword: str, board_name: str) -> float:
    """关键词与板块名的匹配分。包含关系直接满分，否则 difflib 比率。"""
    if not keyword or not board_name:
        return 0.0
    if keyword in board_name or board_name in keyword:
        return 1.0
    return difflib.SequenceMatcher(None, keyword, board_name).ratio()


def resolve_themes(theme_mapping: dict) -> dict:
    """三层解析的第 1、2 层，返回结构同 state['theme_resolution']。

    返回：
    {
      "消费": {
        "codes": ["BK0437"],
        "matched_keywords": {"食品饮料": "BK0437"},
        "match_scores": {"食品饮料": 1.0},
        "resolved_at": "2026-12-12T08:25:00+08:00",
        "warnings": ["医美 未匹配到板块"]
      }
    }
    """
    boards = _fetch_concept_boards()
    resolved_at = _now_iso()
    resolution: dict[str, Any] = {}

    for theme, conf in (theme_mapping or {}).items():
        keywords = list((conf or {}).get("keywords") or [])
        codes: list[str] = []
        matched: dict[str, str] = {}
        scores: dict[str, float] = {}
        board_names: dict[str, str] = {}
        warnings: list[str] = []

        for keyword in keywords:
            best_board = None
            best_score = 0.0
            for board in boards:
                score = _match_score(keyword, board["name"])
                if score > best_score:
                    best_score, best_board = score, board

            if best_board is not None and best_score >= MATCH_THRESHOLD:
                matched[keyword] = best_board["code"]
                scores[keyword] = round(best_score, 4)
                board_names[best_board["code"]] = best_board["name"]
                if best_board["code"] not in codes:
                    codes.append(best_board["code"])
                print(
                    f"[theme_resolver] theme={theme} keyword='{keyword}' "
                    f"-> {best_board['code']}({best_board['name']}) score={best_score:.3f}"
                )
            else:
                warnings.append(f"{keyword} 未匹配到板块")
                print(f"WARN: keyword '{keyword}' 未匹配到任何板块 (best={best_score:.3f})")

        resolution[theme] = {
            "codes": codes,
            "matched_keywords": matched,
            "match_scores": scores,
            "board_names": board_names,
            "resolved_at": resolved_at,
            "warnings": warnings,
        }

    return resolution


def _fetch_board_heat_rows(days: int) -> list[dict]:
    """近 N 日板块热度原始行。

    单独抽成函数便于测试替换。真实实现见 market_data.get_theme_heat_3d 的等价逻辑：
    概念板块历史行情 + 涨停池统计。
    """
    from src import market_data  # 延迟导入避免循环依赖

    df = market_data.get_theme_heat_3d(days=days)
    if df is None:
        return []
    return df.to_dict("records") if hasattr(df, "to_dict") else list(df)


def get_hot_themes(days: int = 3, top_k: int = 5) -> list[dict]:
    """近 N 日热门主题识别。

    三信号加权：
      1. 板块近 N 日累计涨幅排名（权重 0.4）
      2. 板块内每日涨停家数连续不为零的天数（权重 0.3）
      3. 板块内首板/二板/三板梯队完整性（权重 0.3）

    只返回同时满足「连续涨停天数 >= 2」和「有梯队」的板块，按 score 降序。
    """
    rows = _fetch_board_heat_rows(days)
    if not rows:
        print("[theme_resolver] 无板块热度数据，返回空列表")
        return []

    valid = []
    for row in rows:
        limit_up_days = int(row.get("limit_up_days") or 0)
        has_ladder = bool(row.get("has_ladder"))
        if limit_up_days < 2 or not has_ladder:
            continue
        valid.append(row)

    if not valid:
        print("[theme_resolver] 无同时满足『连续涨停>=2』且『有梯队』的板块")
        return []

    cum_pcts = [float(r.get("cum_pct_3d") or 0.0) for r in valid]
    max_cum = max(cum_pcts) or 1.0
    min_cum = min(cum_pcts)
    span = (max_cum - min_cum) or 1.0
    max_days = max(int(r.get("limit_up_days") or 0) for r in valid) or 1

    scored = []
    for row in valid:
        cum = float(row.get("cum_pct_3d") or 0.0)
        days_hot = int(row.get("limit_up_days") or 0)
        ladder = row.get("ladder") or {}

        growth_score = (cum - min_cum) / span                     # 0..1
        continuity_score = days_hot / max_days                     # 0..1
        tiers = sum(1 for k in ("1", "2", "3+") if int(ladder.get(k) or 0) > 0)
        ladder_score = tiers / 3.0                                 # 0..1

        score = round(
            (growth_score * 0.4 + continuity_score * 0.3 + ladder_score * 0.3) * 100,
            2,
        )
        reason = (
            f"近{days}日累计涨幅{cum:+.2f}% · 连续涨停{days_hot}天 · "
            f"梯队{'/'.join(f'{k}板{int(ladder.get(k) or 0)}家' for k in ('1','2','3+') if int(ladder.get(k) or 0) > 0)}"
        )
        scored.append(
            {
                "theme": row.get("board_name") or row.get("theme") or "",
                "score": score,
                "boards": [row.get("board_code")] if row.get("board_code") else [],
                "reason": reason,
            }
        )

    scored.sort(key=lambda x: x["score"], reverse=True)
    return scored[:top_k]
