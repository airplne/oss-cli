from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import Mapping


SRC_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = SRC_ROOT.parent


def ensure_src_on_sys_path() -> Path:
    src_root = str(SRC_ROOT)
    if src_root not in sys.path:
        sys.path.insert(0, src_root)
    return SRC_ROOT


def build_checkout_env(
    base_env: Mapping[str, str] | None = None,
    *,
    extra_env: Mapping[str, str] | None = None,
) -> dict[str, str]:
    env = dict(os.environ if base_env is None else base_env)
    src_root = str(ensure_src_on_sys_path())
    existing = [value for value in env.get("PYTHONPATH", "").split(os.pathsep) if value]
    if src_root not in existing:
        env["PYTHONPATH"] = os.pathsep.join([src_root, *existing]) if existing else src_root
    if extra_env:
        env.update(extra_env)
    return env


def module_argv(module_name: str, *args: str) -> list[str]:
    ensure_src_on_sys_path()
    return [sys.executable, "-m", module_name, *args]
