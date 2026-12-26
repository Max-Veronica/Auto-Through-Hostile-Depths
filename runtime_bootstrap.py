"""把项目自带的 Python/Maa/OCR 依赖接入 ``sys.path``。

只依赖标准库，必须在导入 numpy、maa、OCR 之前调用。开发机若已直接运行
系统测试解释器也没有关系：存在 runtime 时才加入，不修改外部 SSAH 目录。
"""
from __future__ import annotations

from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parent


def activate() -> list[str]:
    added: list[str] = []
    candidates = (
        ROOT / "runtime" / "pydeps",
        ROOT / "runtime" / "python" / "Lib" / "site-packages",
    )
    for path in candidates:
        if path.is_dir() and str(path) not in sys.path:
            sys.path.insert(0, str(path))
            added.append(str(path))
    return added

