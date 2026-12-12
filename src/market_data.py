"""行情 / 板块 / 财务数据获取封装。

优先 easy-stock 本地 HTTP API（127.0.0.1:20081），无实例时降级 akshare。
所有网络调用都有 try/except，失败返回空结构并打日志，不让上游 job 崩在数据源上。
"""

from __future__ import annotations

import os
import time
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import pandas as pd

TZ = ZoneInfo("Asia/Shanghai")
EASY_STOCK_BASE = os.getenv("EASY_STOCK_BASE", "http://127.0.0.1:20081")
EASY_STOCK_TIMEOUT = 5

QUOTE_COLUMNS = [
    "symbol", "name", "price", "pct_change", "volume", "turnover",
    "open", "high", "low", "prev_close",
]


def _ak():
    import akshare as ak  # 延迟导入

    return ak


def _retry(fn, *, attempts: int = 3, label: str = ""):
    """东财 push2 在海外 IP 常返回 502，统一做退避重试。"""
    last: Exception | None = None
    for attempt in range(attempts):
        try:
            return fn()
        except Exception as exc:  # noqa: BLE001
            last = exc
            print(f"[market_data] {label} 第 {attempt + 1} 次失败：{exc.__class__.__name__}")
            if attempt < attempts - 1:
                time.sleep(2 ** attempt)
    raise last  # type: ignore[misc]


def _try_easy_stock(path: str):
    """读 easy-stock 本地 API，不可达返回 None。"""
    import requests

    try:
        resp = requests.get(f"{EASY_STOCK_BASE}{path}", timeout=EASY_STOCK_TIMEOUT)
        if resp.status_code == 200:
            return resp.json()
        print(f"[market_data] easy-stock {path} http={resp.status_code}")
    except Exception as exc:  # noqa: BLE001 - 本地无实例属正常情况
        print(f"[market_data] easy-stock {path} 不可用：{exc.__class__.__name__}")
    return None


def get_board_constituents(board_code: str, board_name: str | None = None) -> list[str]:
    """板块成分股代码列表。

    东财接口吃 BK 开头的板块代码；同花顺降级后 code 是 6 位数字，
    必须走同花顺接口（按板块名称查）。故此处按 code 形态自动选源。
    """
    if not board_code and not board_name:
        return []

    ak = _ak()
    is_eastmoney = str(board_code).upper().startswith("BK")

    if is_eastmoney:
        try:
            df = _retry(
                lambda: ak.stock_board_concept_cons_em(symbol=board_code),
                label=f"板块{board_code}成分股",
            )
            codes = _codes_from(df)
            if codes:
                return codes
        except Exception as exc:  # noqa: BLE001
            print(f"[market_data] 东财板块 {board_code} 成分股失败：{exc}")

    if board_name:
        try:
            df = _retry(
                lambda: ak.stock_board_concept_cons_ths(symbol=board_name),
                attempts=2,
                label=f"同花顺板块{board_name}成分股",
            )
            return _codes_from(df)
        except Exception as exc:  # noqa: BLE001
            print(f"[market_data] 同花顺板块 {board_name} 成分股失败：{exc}")

    return []


def _codes_from(df) -> list[str]:
    if df is None or getattr(df, "empty", True):
        return []
    codes: list[str] = []
    for _, row in df.iterrows():
        code = str(row.get("代码") or row.get("code") or row.get("symbol") or "").strip()
        if code:
            codes.append(code)
    return codes


def get_market_snapshot() -> pd.DataFrame:
    """全市场 A 股快照（单次请求）。板块成分股拉不到时用它降级为全市场候选。"""
    try:
        df = _retry(lambda: _ak().stock_zh_a_spot_em(), label="全市场快照")
    except Exception as exc:  # noqa: BLE001
        print(f"[market_data] 全市场快照拉取失败：{exc}")
        return pd.DataFrame(columns=QUOTE_COLUMNS)

    rows = []
    for _, row in df.iterrows():
        code = str(row.get("代码") or "").strip()
        if not code:
            continue
        rows.append(
            {
                "symbol": code,
                "name": str(row.get("名称") or ""),
                "price": _f(row.get("最新价")),
                "pct_change": _f(row.get("涨跌幅")),
                "volume": _f(row.get("成交量")),
                "turnover": _f(row.get("成交额")),
                "open": _f(row.get("今开")),
                "high": _f(row.get("最高")),
                "low": _f(row.get("最低")),
                "prev_close": _f(row.get("昨收")),
            }
        )
    return pd.DataFrame(rows, columns=QUOTE_COLUMNS)


def get_realtime_quotes(symbols: list[str]) -> pd.DataFrame:
    """只对给定 symbols 拉实时行情（禁止全市场逐股轮询）。"""
    symbols = [str(s).strip() for s in (symbols or []) if str(s).strip()]
    if not symbols:
        return pd.DataFrame(columns=QUOTE_COLUMNS)

    try:
        df = _retry(lambda: _ak().stock_zh_a_spot_em(), label="实时行情快照")
    except Exception as exc:  # noqa: BLE001
        print(f"[market_data] 实时行情拉取失败：{exc}")
        return pd.DataFrame(columns=QUOTE_COLUMNS)

    wanted = set(symbols)
    rows = []
    for _, row in df.iterrows():
        code = str(row.get("代码") or "").strip()
        if code not in wanted:
            continue
        rows.append(
            {
                "symbol": code,
                "name": str(row.get("名称") or ""),
                "price": _f(row.get("最新价")),
                "pct_change": _f(row.get("涨跌幅")),
                "volume": _f(row.get("成交量")),
                "turnover": _f(row.get("成交额")),
                "open": _f(row.get("今开")),
                "high": _f(row.get("最高")),
                "low": _f(row.get("最低")),
                "prev_close": _f(row.get("昨收")),
            }
        )
    return pd.DataFrame(rows, columns=QUOTE_COLUMNS)


def get_limit_up_ladder() -> dict:
    """涨停梯队。优先 easy-stock /api/v1/short-term/limit-up-ladder，否则 akshare 涨停池。"""
    data = _try_easy_stock("/api/v1/short-term/limit-up-ladder")
    if isinstance(data, dict) and data.get("boards"):
        return data

    today = datetime.now(TZ).strftime("%Y%m%d")
    try:
        df = _retry(lambda: _ak().stock_zt_pool_em(date=today), label="涨停池")
    except Exception as exc:  # noqa: BLE001
        print(f"[market_data] 涨停池拉取失败：{exc}")
        return {"boards": {}}

    boards: dict[str, dict] = {}
    for _, row in df.iterrows():
        industry = str(row.get("所属行业") or "未分类")
        streak = int(_f(row.get("连板数")) or 1)
        entry = boards.setdefault(
            industry,
            {"limit_up_count": 0, "first_board_count": 0, "ladder": {"1": 0, "2": 0, "3+": 0}},
        )
        entry["limit_up_count"] += 1
        if streak <= 1:
            entry["first_board_count"] += 1
            entry["ladder"]["1"] += 1
        elif streak == 2:
            entry["ladder"]["2"] += 1
        else:
            entry["ladder"]["3+"] += 1
    return {"boards": boards}


def get_theme_heat_3d(days: int = 3) -> pd.DataFrame:
    """近 N 日板块热度。优先 easy-stock /api/v1/themes/overview，否则 akshare 计算。"""
    data = _try_easy_stock("/api/v1/themes/overview")
    if isinstance(data, list) and data:
        return pd.DataFrame(data)

    ak = _ak()
    end = datetime.now(TZ)
    start = end - timedelta(days=days * 3 + 10)
    try:
        names = _retry(lambda: ak.stock_board_concept_name_em(), label="概念板块列表")
    except Exception as exc:  # noqa: BLE001
        print(f"[market_data] 概念板块列表拉取失败：{exc}")
        return pd.DataFrame(
            columns=["board_code", "board_name", "cum_pct_3d", "limit_up_days", "has_ladder", "ladder"]
        )

    ladder_map = get_limit_up_ladder().get("boards") or {}
    rows = []
    for _, row in names.head(30).iterrows():  # 限流：只算前 30 个概念，避免 80 次串行请求被踢
        code = str(row.get("板块代码") or "").strip()
        name = str(row.get("板块名称") or "").strip()
        if not code or not name:
            continue
        try:
            hist = ak.stock_board_concept_hist_em(
                symbol=name,
                period="daily",
                start_date=start.strftime("%Y%m%d"),
                end_date=end.strftime("%Y%m%d"),
                adjust="",
            )
        except Exception:  # noqa: BLE001 - 单个板块失败不影响整体
            continue
        if hist is None or hist.empty:
            continue

        tail = hist.tail(days)
        cum_pct = float(tail["涨跌幅"].astype(float).sum())
        limit_up_days = int((tail["涨跌幅"].astype(float) > 5.0).sum())

        info = ladder_map.get(name) or {}
        ladder = info.get("ladder") or {}
        has_ladder = sum(1 for k in ("1", "2", "3+") if int(ladder.get(k) or 0) > 0) >= 2

        rows.append(
            {
                "board_code": code,
                "board_name": name,
                "cum_pct_3d": round(cum_pct, 2),
                "limit_up_days": limit_up_days,
                "has_ladder": has_ladder,
                "ladder": ladder,
            }
        )
    return pd.DataFrame(rows)


def get_listing_date(symbol: str) -> str | None:
    """个股上市日期（YYYY-MM-DD）。"""
    try:
        df = _retry(lambda: _ak().stock_individual_info_em(symbol=symbol), attempts=2, label=f"{symbol}上市信息")
    except Exception as exc:  # noqa: BLE001
        print(f"[market_data] {symbol} 上市信息拉取失败：{exc}")
        return None

    for _, row in df.iterrows():
        if str(row.get("item") or "").strip() in {"上市时间", "上市日期"}:
            raw = str(row.get("value") or "").strip()
            if len(raw) == 8 and raw.isdigit():
                return f"{raw[:4]}-{raw[4:6]}-{raw[6:]}"
            return raw or None
    return None


def get_financial_snapshot(symbol: str) -> dict:
    """最近年报 + 最新业绩预告，字段见 risk_filter 模块 docstring。"""
    ak = _ak()
    snap: dict = {}

    try:
        df = _retry(lambda: ak.stock_financial_abstract(symbol=symbol), attempts=2, label=f"{symbol}财务摘要")
        if df is not None and not df.empty:
            snap.update(_extract_financial(df))
    except Exception as exc:  # noqa: BLE001
        print(f"[market_data] {symbol} 财务摘要拉取失败：{exc}")

    return snap


def _extract_financial(df: pd.DataFrame) -> dict:
    """从 stock_financial_abstract 宽表里取净利润/扣非/营收/扣非营收。"""
    out: dict = {}
    mapping = {
        "归母净利润": "net_profit",
        "扣非净利润": "deducted_net_profit",
        "营业总收入": "revenue",
        "营业收入": "revenue",
    }
    try:
        latest_col = df.columns[-1]
    except Exception:  # noqa: BLE001
        return out

    for _, row in df.iterrows():
        indicator = str(row.get("指标") or "").strip()
        for key, field in mapping.items():
            if indicator == key or indicator.endswith(key):
                value = _f(row.get(latest_col))
                if value is not None and field not in out:
                    out[field] = value
    return out


def get_hs300_close() -> float | None:
    """沪深 300 最新收盘，用于超额收益计算。"""
    try:
        df = _ak().stock_zh_index_daily(symbol="sh000300")
        if df is None or df.empty:
            return None
        return float(df.iloc[-1]["close"])
    except Exception as exc:  # noqa: BLE001
        print(f"[market_data] 沪深300 收盘拉取失败：{exc}")
        return None


def _f(value) -> float | None:
    try:
        if value is None or (isinstance(value, str) and not value.strip()):
            return None
        return float(value)
    except (TypeError, ValueError):
        return None
