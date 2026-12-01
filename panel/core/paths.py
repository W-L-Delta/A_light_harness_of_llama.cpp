"""工具路径解析与越界校验（纯函数，便于单元测试）。"""
from __future__ import annotations

from pathlib import Path


def inside(root: Path, target: Path) -> bool:
    """target 解析后是否在 root 内（符号链接按真实路径判断）。"""
    try:
        target.resolve().relative_to(root.resolve())
        return True
    except ValueError:
        return False


def resolve_path(workspace: str, rel: str, *, allow_outside: bool = False) -> Path:
    """把工具参数里的路径解析成绝对路径；非 full 权限时禁止越界。

    - 相对路径相对于 workspace
    - 绝对路径原样使用，但非 full 权限必须仍在 workspace 内
    """
    root = Path(workspace or ".").expanduser()
    raw = (rel or ".").strip().strip('"')
    p = Path(raw)
    target = p if p.is_absolute() else (root / raw)
    if not allow_outside and not inside(root, target):
        raise PermissionError(f"路径越界：{raw} 不在工作区 {root} 内")
    return target
