"""配置加载工具（config/*.yaml 的统一入口）。"""

from __future__ import annotations

import functools
import os
from typing import Any

import yaml

CONFIG_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "config")


def _load(name: str) -> dict[str, Any]:
    path = os.path.join(CONFIG_DIR, name)
    with open(path, "r", encoding="utf-8") as fh:
        return yaml.safe_load(fh) or {}


@functools.lru_cache(maxsize=None)
def theme_mapping() -> dict[str, Any]:
    return _load("theme_mapping.yaml")


@functools.lru_cache(maxsize=None)
def filters() -> dict[str, Any]:
    return _load("filters.yaml")


@functools.lru_cache(maxsize=None)
def schedule() -> dict[str, Any]:
    return _load("schedule.yaml")
