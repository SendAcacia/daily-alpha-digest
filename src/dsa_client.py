"""盘前资讯获取 + 影响分级。

规格要求走 DSA 的资讯管线，但 DSA 是「LLM 驱动的个股/大盘分析系统」，
没有可直接 import 的资讯 API。实现采用三级降级，每级都打日志：

  1. 尝试 import daily_stock_analysis 的资讯入口（上游若提供则用）
  2. 降级到 akshare 财联社 / 东财快讯
  3. 影响分级：有 OPENAI_API_KEY 时调 LLM，否则用规则关键词分级

返回：[{title, summary, impact_level, related_themes}]
"""

from __future__ import annotations

import os

from src import config_loader

LEVEL_HIGH = "高"
LEVEL_MID = "中"
LEVEL_LOW = "低"

_HIGH_KEYWORDS = (
    "降准", "降息", "加息", "国常会", "政治局", "重大", "暴涨", "暴跌",
    "停牌", "退市", "重组", "收购", "并购", "政策", "规划", "监管", "处罚",
    "关税", "制裁", "突发",
)
_MID_KEYWORDS = (
    "增持", "减持", "中标", "签约", "获批", "投产", "扩产", "订单", "业绩",
    "预增", "提价", "合作",
)


def fetch_overnight_news(limit: int = 30) -> list[dict]:
    """拉取隔夜资讯并分级，返回按影响等级降序的列表。"""
    items = _from_dsa() or _from_akshare()
    if not items:
        print("[dsa_client] 资讯源全部不可用，返回空列表")
        return []

    keyword_map = _theme_keywords()
    enriched = []
    for raw in items[:limit]:
        title = str(raw.get("title") or "").strip()
        if not title:
            continue
        summary = str(raw.get("summary") or title).strip()
        level = raw.get("impact_level") or _classify(title + summary)
        themes = raw.get("related_themes") or _match_themes(title + summary, keyword_map)
        enriched.append(
            {
                "title": title,
                "summary": summary,
                "impact_level": level,
                "related_themes": themes,
            }
        )

    enriched = _llm_reclassify(enriched)
    order = {LEVEL_HIGH: 0, LEVEL_MID: 1, LEVEL_LOW: 2}
    enriched.sort(key=lambda x: order.get(x["impact_level"], 3))
    print(f"[dsa_client] 获取资讯 {len(enriched)} 条，高影响 {sum(1 for x in enriched if x['impact_level'] == LEVEL_HIGH)} 条")
    return enriched


def _from_dsa() -> list[dict]:
    """尝试使用 DSA 提供的资讯入口（上游若有则优先）。"""
    try:
        import daily_stock_analysis as dsa  # type: ignore
    except Exception as exc:  # noqa: BLE001
        print(f"[dsa_client] daily_stock_analysis 不可导入（{exc.__class__.__name__}），降级 akshare")
        return []

    for name in ("fetch_news", "get_news", "fetch_overnight_news", "collect_news"):
        fn = getattr(dsa, name, None)
        if callable(fn):
            try:
                print(f"[dsa_client] 使用 DSA 入口 {name}()")
                data = fn()
                if isinstance(data, list) and data:
                    return [_normalize_dsa_item(x) for x in data]
            except Exception as exc:  # noqa: BLE001
                print(f"[dsa_client] DSA {name}() 失败：{exc}")
    print("[dsa_client] DSA 未提供可用资讯入口，降级 akshare")
    return []


def _normalize_dsa_item(item) -> dict:
    if isinstance(item, dict):
        return {
            "title": item.get("title") or item.get("headline") or "",
            "summary": item.get("summary") or item.get("content") or "",
            "impact_level": item.get("impact_level") or item.get("level"),
            "related_themes": item.get("related_themes") or [],
        }
    return {"title": str(item), "summary": str(item), "impact_level": None, "related_themes": []}


def _from_akshare() -> list[dict]:
    try:
        import akshare as ak
    except Exception as exc:  # noqa: BLE001
        print(f"[dsa_client] akshare 不可用：{exc}")
        return []

    items: list[dict] = []
    try:
        df = ak.stock_info_global_cls(symbol="全部")
        for _, row in df.head(40).iterrows():
            title = str(row.get("标题") or "").strip()
            content = str(row.get("内容") or "").strip()
            if not title and not content:
                continue
            items.append(
                {
                    "title": title or content[:60],
                    "summary": content or title,
                    "impact_level": None,
                    "related_themes": [],
                }
            )
        print(f"[dsa_client] 财联社快讯 {len(items)} 条")
    except Exception as exc:  # noqa: BLE001
        print(f"[dsa_client] 财联社快讯拉取失败：{exc}")

    if items:
        return items

    try:
        df = ak.stock_info_global_em()
        for _, row in df.head(40).iterrows():
            title = str(row.get("标题") or "").strip()
            summary = str(row.get("摘要") or "").strip()
            if title:
                items.append(
                    {"title": title, "summary": summary or title, "impact_level": None, "related_themes": []}
                )
        print(f"[dsa_client] 东财快讯 {len(items)} 条")
    except Exception as exc:  # noqa: BLE001
        print(f"[dsa_client] 东财快讯拉取失败：{exc}")

    return items


def _classify(text: str) -> str:
    if any(k in text for k in _HIGH_KEYWORDS):
        return LEVEL_HIGH
    if any(k in text for k in _MID_KEYWORDS):
        return LEVEL_MID
    return LEVEL_LOW


def _theme_keywords() -> dict[str, list[str]]:
    mapping = config_loader.theme_mapping() or {}
    return {
        theme: list((conf or {}).get("keywords") or [])
        for theme, conf in mapping.items()
    }


def _match_themes(text: str, keyword_map: dict[str, list[str]]) -> list[str]:
    hits = []
    for theme, keywords in keyword_map.items():
        if any(k in text for k in keywords):
            hits.append(theme)
    return hits


def _llm_reclassify(items: list[dict]) -> list[dict]:
    """有 OPENAI_API_KEY 时用 LLM 复核影响等级；失败静默保留规则结果。"""
    if not os.getenv("OPENAI_API_KEY"):
        return items

    try:
        import json
        import requests
    except Exception:  # noqa: BLE001
        return items

    base = os.getenv("OPENAI_BASE_URL", "https://api.openai.com/v1").rstrip("/")
    model = os.getenv("DSA_LLM_MODEL", "gpt-4o-mini")
    headlines = [f"{i}. {x['title']}" for i, x in enumerate(items[:15])]
    prompt = (
        "以下是A股盘前资讯标题。请为每条判断影响等级，只输出 JSON 数组，"
        '每项 {"index": 序号, "level": "高"|"中"|"低"}，不要任何解释。\n' + "\n".join(headlines)
    )
    try:
        resp = requests.post(
            f"{base}/chat/completions",
            headers={
                "Authorization": f"Bearer {os.environ['OPENAI_API_KEY']}",
                "Content-Type": "application/json",
            },
            json={"model": model, "messages": [{"role": "user", "content": prompt}], "temperature": 0},
            timeout=60,
        )
        resp.raise_for_status()
        content = resp.json()["choices"][0]["message"]["content"]
        start, end = content.find("["), content.rfind("]")
        parsed = json.loads(content[start : end + 1])
        for entry in parsed:
            idx = int(entry.get("index", -1))
            level = str(entry.get("level") or "")
            if 0 <= idx < len(items) and level in (LEVEL_HIGH, LEVEL_MID, LEVEL_LOW):
                items[idx]["impact_level"] = level
        print(f"[dsa_client] LLM 复核 {len(parsed)} 条影响等级")
    except Exception as exc:  # noqa: BLE001
        print(f"[dsa_client] LLM 复核失败，保留规则分级：{exc}")

    return items
