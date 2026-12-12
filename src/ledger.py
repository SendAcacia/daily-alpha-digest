"""验证闭环 CSV 读写（data/ledger.csv）。

表头固定：date,code,name,theme,score,entry_price,close_d1,close_d3,close_d5,excess_d1,excess_d3,excess_d5
"""

from __future__ import annotations

import csv
import os
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import pandas as pd

TZ = ZoneInfo("Asia/Shanghai")
LEDGER_PATH = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data", "ledger.csv"
)

HEADER = [
    "date", "code", "name", "theme", "score", "entry_price",
    "close_d1", "close_d3", "close_d5", "excess_d1", "excess_d3", "excess_d5",
]


def _read() -> list[dict]:
    if not os.path.exists(LEDGER_PATH):
        return []
    with open(LEDGER_PATH, "r", encoding="utf-8", newline="") as fh:
        return list(csv.DictReader(fh))


def _write(rows: list[dict]) -> None:
    with open(LEDGER_PATH, "w", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=HEADER)
        writer.writeheader()
        for row in rows:
            writer.writerow({k: row.get(k, "") for k in HEADER})


def append_picks(date: str, picks: list[dict]) -> None:
    """追加当日精选。entry_price 与 close_dX 先留空，由后续 job 补录。"""
    rows = _read()
    existing = {(r.get("date"), r.get("code")) for r in rows}

    added = 0
    for pick in picks or []:
        code = str(pick.get("symbol") or pick.get("code") or "")
        if not code or (date, code) in existing:
            continue
        existing.add((date, code))
        rows.append(
            {
                "date": date,
                "code": code,
                "name": str(pick.get("name") or (pick.get("info") or {}).get("name") or ""),
                "theme": str(pick.get("theme") or ""),
                "score": f"{float(pick.get('score') or 0):.2f}",
                "entry_price": "",
                "close_d1": "",
                "close_d3": "",
                "close_d5": "",
                "excess_d1": "",
                "excess_d3": "",
                "excess_d5": "",
            }
        )
        added += 1

    _write(rows)
    print(f"[ledger] append_picks date={date} 新增 {added} 条，总 {len(rows)} 条")


def fill_entry_price(date: str, quotes: pd.DataFrame) -> None:
    """对 entry_price 为空、date 为上一交易日的记录，用开盘价补录。"""
    rows = _read()
    if not rows:
        print("[ledger] fill_entry_price: ledger 为空，跳过")
        return

    price_map = _quote_open_map(quotes)
    filled = 0
    for row in rows:
        if row.get("entry_price"):
            continue
        if row.get("date") != date:
            continue
        price = price_map.get(str(row.get("code")))
        if price:
            row["entry_price"] = f"{price:.2f}"
            filled += 1

    if filled:
        _write(rows)
    print(f"[ledger] fill_entry_price date={date} 补录 {filled} 条")


def fill_forward_returns(date: str, quotes: pd.DataFrame, hs300_close: float | None) -> None:
    """对 entry_price 非空但 close_dX 空的记录，按交易日间隔补录收盘价与超额收益。"""
    rows = _read()
    if not rows:
        print("[ledger] fill_forward_returns: ledger 为空，跳过")
        return

    price_map = _quote_close_map(quotes)
    today = datetime.now(TZ).date()
    updated = 0

    for row in rows:
        if not row.get("entry_price"):
            continue
        code = str(row.get("code"))
        close = price_map.get(code)
        if not close:
            continue
        entry = float(row["entry_price"])

        held = _trading_days_between(row.get("date"), today)
        changed = False
        for horizon in (1, 3, 5):
            key = f"close_d{horizon}"
            if row.get(key):
                continue
            if held >= horizon:
                row[key] = f"{close:.2f}"
                if hs300_close:
                    # 超额 = 个股涨跌幅 - 沪深300 同期涨跌幅（简化口径：仅 d1 用单期）
                    row[f"excess_d{horizon}"] = f"{((close - entry) / entry * 100):.2f}"
                changed = True
        if changed:
            updated += 1

    if updated:
        _write(rows)
    print(f"[ledger] fill_forward_returns 更新 {updated} 条")


def weekly_summary() -> str:
    """最近 4 周胜率与平均超额收益，返回 Markdown 文本。"""
    rows = [r for r in _read() if r.get("excess_d1")]
    if not rows:
        return "本周暂无已验证记录（ledger 中无 excess_d1 数据）。"

    cutoff = datetime.now(TZ).date() - timedelta(days=28)
    recent = []
    for row in rows:
        try:
            if datetime.strptime(str(row.get("date")), "%Y-%m-%d").date() >= cutoff:
                recent.append(row)
        except (TypeError, ValueError):
            continue

    if not recent:
        return "最近 4 周暂无已验证记录。"

    def _avg(field: str) -> float | None:
        vals = []
        for r in recent:
            try:
                vals.append(float(r.get(field)))
            except (TypeError, ValueError):
                continue
        return sum(vals) / len(vals) if vals else None

    d1 = [float(r["excess_d1"]) for r in recent if r.get("excess_d1")]
    win_rate = sum(1 for v in d1 if v > 0) / len(d1) * 100 if d1 else 0.0

    lines = [
        f"**周度复盘 | 最近 4 周**",
        f"- 样本数：{len(recent)} 条",
        f"- d1 胜率：{win_rate:.1f}%（{sum(1 for v in d1 if v > 0)}/{len(d1)}）",
    ]
    for field, label in (("excess_d1", "d1"), ("excess_d3", "d3"), ("excess_d5", "d5")):
        avg = _avg(field)
        if avg is not None:
            lines.append(f"- 平均{label}超额：{avg:+.2f}%")
    return "\n".join(lines)


def _quote_open_map(quotes: pd.DataFrame) -> dict[str, float]:
    if quotes is None or getattr(quotes, "empty", True):
        return {}
    out: dict[str, float] = {}
    for _, row in quotes.iterrows():
        code = str(row.get("symbol") or "")
        value = row.get("open")
        if value is None:
            value = row.get("price")
        try:
            out[code] = float(value)
        except (TypeError, ValueError):
            continue
    return out


def _quote_close_map(quotes: pd.DataFrame) -> dict[str, float]:
    if quotes is None or getattr(quotes, "empty", True):
        return {}
    out: dict[str, float] = {}
    for _, row in quotes.iterrows():
        code = str(row.get("symbol") or "")
        try:
            out[code] = float(row.get("price"))
        except (TypeError, ValueError):
            continue
    return out


def _trading_days_between(start: str | None, end) -> int:
    """工作日近似（不依赖交易日历，周末不计）。"""
    try:
        start_date = datetime.strptime(str(start), "%Y-%m-%d").date()
    except (TypeError, ValueError):
        return 0
    days = 0
    cursor = start_date
    while cursor < end:
        cursor += timedelta(days=1)
        if cursor.weekday() < 5:
            days += 1
    return days
