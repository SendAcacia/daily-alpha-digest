"""周报 job：读 ledger 计算胜率与平均超额，用纯文本推送（不走卡片）。"""

from __future__ import annotations

from jobs import _base
from src import card_builder, feishu_sender, ledger


def main() -> None:
    hook = _base.webhook_url()
    text = ledger.weekly_summary()
    print("[weekly_review] 摘要：\n" + text)
    feishu_sender.send_webhook(hook, card_builder.build_text_payload(text))
    print("[weekly_review] 推送完成")


if __name__ == "__main__":
    _base.run_job("weekly_review", main)
