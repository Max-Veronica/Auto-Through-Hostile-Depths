#!/usr/bin/env python
"""项目根目录的一键启动垫片。

把项目根、项目自带 ``runtime/pydeps`` 和 ``runtime/python/Lib/site-packages``
显式接入 sys.path 后再转交 StellaSoraMaa.__main__。不需要外部 SSAH。
用法：runtime\\python\\python.exe stella_sora_maa.py            # 实跑
      runtime\\python\\python.exe stella_sora_maa.py --dry-run  # 只读预览
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from runtime_bootstrap import activate  # noqa: E402
activate()

from StellaSoraMaa.__main__ import main  # noqa: E402

if __name__ == "__main__":
    raise SystemExit(main())
