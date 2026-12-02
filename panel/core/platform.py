"""平台开关。

单独成模块，避免 tools / fetch 各自复制一份 os.name 判断。
"""
from __future__ import annotations

import os

IS_WIN = os.name == "nt"   # Linux 分支用 bash / chromium
