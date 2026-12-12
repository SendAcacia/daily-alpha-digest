"""验收 8：周报统计。"""

from __future__ import annotations

import csv
from datetime import datetime, timedelta

import pytest

from src import ledger
from src.ledger import HEADER


@pytest.fixture()
def temp_ledger(tmp_path, monkeypatch):
    path = tmp_path / "ledger.csv"
    with open(path, "w", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=HEADER)
        writer.writeheader()

    monkeypatch.setattr(ledger, "LEDGER_PATH", str(path))
    return path


def test_weekly_summary_reports_win_rate_and_average(temp_ledger):
    today = datetime.now().date()
    rows = []
    for idx, excess in enumerate([3.2, -1.5, 4.8, 2.1, -0.7]):
        rows.append(
            {
                "date": (today - timedelta(days=idx)).strftime("%Y-%m-%d"),
                "code": f"60000{idx}",
                "name": f"股{idx}",
                "theme": "消费",
                "score": "80.00",
                "entry_price": "10.00",
                "close_d1": "10.32",
                "close_d3": "",
                "close_d5": "",
                "excess_d1": str(excess),
                "excess_d3": "",
                "excess_d5": "",
            }
        )
    ledger._write(rows)  # noqa: SLF001

    text = ledger.weekly_summary()

    assert "胜率" in text
    assert "样本数：5" in text
    assert "60.0%" in text, "5 条中 3 条为正 -> 60%"
    assert "平均d1超额" in text


def test_weekly_summary_empty_ledger(temp_ledger):
    text = ledger.weekly_summary()
    assert "暂无" in text


def test_append_picks_dedups_same_date_and_code(temp_ledger):
    picks = [
        {"symbol": "600519", "name": "贵州茅台", "theme": "消费", "score": 82.5},
        {"symbol": "600519", "name": "贵州茅台", "theme": "消费", "score": 82.5},
    ]
    ledger.append_picks("2026-12-12", picks)

    rows = ledger._read()  # noqa: SLF001
    assert len(rows) == 1
    assert rows[0]["code"] == "600519"
    assert rows[0]["entry_price"] == ""
