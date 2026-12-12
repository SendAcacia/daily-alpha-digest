"""以子进程 / Python API 方式调用 alphasift（只调用不修改上游）。

兼容策略（上游 CLI 参数与规格存在出入，按优先级探测）：
1. `alphasift screen --industry-map-file X --output Y`（规格约定）
2. `alphasift screen dual_low --market cn --no-llm --output Y`（上游 README 实际写法）
3. `import alphasift` 找 screen / run_screen 可调用对象
4. 全部失败 -> RuntimeError，附探测过程，方便定位
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from typing import Any

TIMEOUT_SECONDS = 600


def run_alphasift(
    industry_map_file: str,
    output_json: str,
    hard_filters_override: dict | None = None,
) -> list[dict]:
    """调用 alphasift，归一化为 list[dict]，至少含 symbol/name/score/factors/industry。"""
    exe = shutil.which("alphasift")
    attempts: list[str] = []

    if exe:
        # 尝试 1：规格约定参数
        cmd = [exe, "screen", "--industry-map-file", industry_map_file, "--output", output_json]
        if _run(cmd, attempts) and _valid_json(output_json):
            return _normalize(_load_json(output_json))

        # 尝试 2：上游 README 实际写法
        cmd = [
            exe, "screen", "dual_low",
            "--market", "cn",
            "--no-llm",
            "--output", output_json,
        ]
        if _run(cmd, attempts) and _valid_json(output_json):
            return _normalize(_load_json(output_json))
    else:
        attempts.append("alphasift 可执行文件未找到")

    # 尝试 3：Python API
    result = _try_python_api(industry_map_file, hard_filters_override, attempts)
    if result is not None:
        return _normalize(result)

    raise RuntimeError(
        "alphasift 调用失败，已尝试：\n  - " + "\n  - ".join(attempts)
    )


def _run(cmd: list[str], attempts: list[str]) -> bool:
    printable = " ".join(cmd)
    print(f"[alphasift_runner] exec: {printable}")
    try:
        proc = subprocess.run(
            cmd, capture_output=True, text=True, timeout=TIMEOUT_SECONDS, check=False
        )
    except subprocess.TimeoutExpired:
        attempts.append(f"{printable} -> 超时 {TIMEOUT_SECONDS}s")
        return False
    except Exception as exc:  # noqa: BLE001
        attempts.append(f"{printable} -> {exc.__class__.__name__}: {exc}")
        return False

    if proc.returncode != 0:
        stderr_tail = (proc.stderr or "").strip().splitlines()[-3:]
        attempts.append(f"{printable} -> exit {proc.returncode}: {' / '.join(stderr_tail)}")
        return False
    return True


def _try_python_api(
    industry_map_file: str, hard_filters_override: dict | None, attempts: list[str]
) -> list[dict] | None:
    try:
        import alphasift  # type: ignore
    except Exception as exc:  # noqa: BLE001
        attempts.append(f"import alphasift -> {exc.__class__.__name__}: {exc}")
        return None

    for name in ("screen", "run_screen", "screen_stocks"):
        fn = getattr(alphasift, name, None)
        if callable(fn):
            try:
                print(f"[alphasift_runner] 使用 Python API alphasift.{name}")
                out = fn(industry_map_file=industry_map_file, filters=hard_filters_override)
                if isinstance(out, list):
                    return out
            except Exception as exc:  # noqa: BLE001
                attempts.append(f"alphasift.{name}() -> {exc.__class__.__name__}: {exc}")

    attempts.append("alphasift 无可用的 Python 入口（screen/run_screen/screen_stocks）")
    return None


def _valid_json(path: str) -> bool:
    return os.path.exists(path) and os.path.getsize(path) > 2


def _load_json(path: str) -> Any:
    with open(path, "r", encoding="utf-8") as fh:
        return json.load(fh)


def _normalize(raw: Any) -> list[dict]:
    """把 ScreenResult 的多种可能形态归一化为 list[dict]。"""
    items = raw
    if isinstance(raw, dict):
        for key in ("picks", "results", "candidates", "items", "data"):
            if isinstance(raw.get(key), list):
                items = raw[key]
                break
        else:
            items = []

    out: list[dict] = []
    for item in items or []:
        if not isinstance(item, dict):
            continue
        symbol = str(item.get("symbol") or item.get("code") or "").strip()
        if not symbol:
            continue
        out.append(
            {
                "symbol": symbol,
                "name": str(item.get("name") or ""),
                "score": float(item.get("score") or item.get("total_score") or 0.0),
                "factors": item.get("factors") or {},
                "industry": str(item.get("industry") or item.get("board") or ""),
                "theme": str(item.get("theme") or ""),
                "reason": str(item.get("reason") or item.get("summary") or ""),
                "info": item.get("info") or {},
            }
        )
    print(f"[alphasift_runner] 归一化候选 {len(out)} 只")
    return out
