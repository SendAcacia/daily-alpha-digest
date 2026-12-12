"""飞书卡片构建 + 20KB 预算裁剪。

构造顺序：先按条数切（top_n_card），再用 estimate_bytes 逐条累加控制字节数。
"""

from __future__ import annotations

import json
from typing import Any

from src import config_loader

DEFAULT_MAX_BYTES = 18000


def estimate_bytes(obj: dict | str) -> int:
    """中文字符按 3 字节、ASCII 按 1 字节；等价于 UTF-8 编码长度。"""
    if isinstance(obj, str):
        return len(obj.encode("utf-8"))
    return len(json.dumps(obj, ensure_ascii=False).encode("utf-8"))


def _shell(title: str, elements: list[dict]) -> dict:
    return {
        "msg_type": "interactive",
        "card": {
            "header": {"title": {"tag": "plain_text", "content": title}},
            "elements": elements,
        },
    }


def _div(content: str) -> dict:
    return {"tag": "div", "text": {"tag": "lark_md", "content": content}}


def _note(content: str) -> dict:
    return {"tag": "note", "elements": [{"tag": "plain_text", "content": content}]}


def build_premarket_card(
    theme_resolution: dict, news_items: list[dict], max_bytes: int = DEFAULT_MAX_BYTES
) -> dict:
    """盘前卡片：正文只放影响等级为「高」的前 3 条，每条 <= 80 字。"""
    active_themes = [t for t, v in (theme_resolution or {}).items() if (v or {}).get("codes")]
    date_str = _today_mmdd()
    title = f"盘前简报 | {date_str} | 活跃主题：{'、'.join(active_themes) or '无'}"

    highs = [n for n in (news_items or []) if str(n.get("impact_level") or "") == "高"][:3]

    elements: list[dict] = []
    if not highs:
        elements.append(_div("今日暂无高影响资讯。"))

    for idx, item in enumerate(highs, start=1):
        headline = str(item.get("title") or "").strip()
        summary = str(item.get("summary") or "").strip()
        themes = item.get("related_themes") or []
        theme_text = f"（相关：{'/'.join(themes)}）" if themes else ""
        body = f"{summary}{theme_text}"
        if len(body) > 80:
            body = body[:79] + "…"
        content = f"**{idx}. [高] {headline}**\n{body}"

        candidate = _shell(title, elements + [_div(content), _note("更多资讯见群内 DSA 推送")])
        if estimate_bytes(candidate) > max_bytes:
            print(f"[card_builder] 盘前卡片预算触顶，已加入 {idx - 1} 条资讯")
            break
        elements.append(_div(content))

    elements.append(_note("更多资讯见群内 DSA 推送"))

    card = _shell(title, elements)
    print(f"[card_builder] premarket estimate_bytes={estimate_bytes(card)} (max={max_bytes})")
    return card


def build_postmarket_card(
    date: str, hot_themes: list[dict], picks: list[dict], max_bytes: int = DEFAULT_MAX_BYTES
) -> tuple[dict, list[dict]]:
    """盘后卡片：正文只放前 top_n_card 只，其余进溢出列表。

    返回 (主卡片, 溢出列表)。
    """
    top_n = int((config_loader.schedule().get("postmarket") or {}).get("top_n_card") or 5)

    theme_names = [str(t.get("theme") or "") for t in (hot_themes or []) if t.get("theme")]
    title = f"盘后选股 | {date} | 热门：{'、'.join(theme_names[:5]) or '无'}"

    head = picks[:top_n]
    overflow = picks[top_n:]

    elements: list[dict] = []
    if not head:
        elements.append(_div("今日无符合过滤条件的候选标的。"))

    placed: list[dict] = []
    for cand in head:
        content = _pick_line(cand)
        candidate = _shell(title, elements + [_div(content), _note("详见 data/ledger.csv 与明日盘前简报")])
        if estimate_bytes(candidate) > max_bytes:
            print(f"[card_builder] 盘后卡片预算触顶，正文只放 {len(placed)} 只")
            break
        elements.append(_div(content))
        placed.append(cand)

    # 预算裁掉的也归入溢出
    placed_symbols = {str(c.get("symbol")) for c in placed}
    overflow = [c for c in picks if str(c.get("symbol")) not in placed_symbols]

    elements.append(_note("详见 data/ledger.csv 与明日盘前简报"))

    card = _shell(title, elements)
    print(
        f"[card_builder] postmarket estimate_bytes={estimate_bytes(card)} (max={max_bytes}), "
        f"正文 {len(placed)} 只, 溢出 {len(overflow)} 只"
    )
    return card, overflow


def _pick_line(cand: dict) -> str:
    symbol = str(cand.get("symbol") or "")
    info = cand.get("info") or {}
    name = str(cand.get("name") or info.get("name") or "")
    theme = str(cand.get("theme") or info.get("theme") or "-")
    industry = str(cand.get("industry") or "")
    score = float(cand.get("score") or 0.0)
    reason = str(cand.get("reason") or "")
    if len(reason) > 100:
        reason = reason[:99] + "…"
    tail = f" · {reason}" if reason else ""
    tag = f"{theme}/{industry}" if industry and industry != theme else theme
    return f"**{name}（{symbol}）** · {tag} · {score:.1f}{tail}"


def build_intraday_card(signal: dict, max_bytes: int = DEFAULT_MAX_BYTES) -> dict:
    """盘中卡片：只包含这一条信号，标题体现类型和时间。"""
    signal = signal or {}
    kind = str(signal.get("type") or "stock")
    kind_label = "板块异动" if kind == "board" else "个股异动"
    date_str = _today_mmdd()
    title = f"{kind_label} | {date_str} | {signal.get('theme') or ''}".strip(" |")

    lines: list[str] = []
    if kind == "board":
        lines.append(f"**{signal.get('board_name') or ''}**")
    else:
        lines.append(f"**{signal.get('name') or ''}（{signal.get('symbol') or ''}）**")
    if signal.get("trigger"):
        lines.append(f"触发：{signal['trigger']}")
    price = signal.get("price")
    pct = signal.get("pct_change")
    if price is not None:
        pct_text = f"（{float(pct):+.2f}%）" if pct is not None else ""
        lines.append(f"现价：{float(price):.2f}{pct_text}")

    elements = [_div("\n".join(lines))]
    card = _shell(title, elements)

    if estimate_bytes(card) > max_bytes:
        print(f"[card_builder] 盘中卡片超预算({estimate_bytes(card)}>{max_bytes})，压缩触发说明")
        card = _shell(title, [_div(f"**{signal.get('name') or signal.get('board_name') or ''}** 触发异动")])

    print(f"[card_builder] intraday estimate_bytes={estimate_bytes(card)} (max={max_bytes})")
    return card


def build_text_payload(text: str) -> dict:
    """纯文本消息（溢出列表 / 周报 / 告警）。"""
    return {"msg_type": "text", "content": {"text": text}}


def _today_mmdd() -> str:
    from datetime import datetime
    from zoneinfo import ZoneInfo

    return datetime.now(ZoneInfo("Asia/Shanghai")).strftime("%m-%d")
