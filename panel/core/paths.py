"""工具路径解析与越界校验（纯函数，便于单元测试）。"""
from __future__ import annotations

from pathlib import Path


def inside(root: Path, target: Path, *, resolve: bool = True) -> bool:
    """target 是否在 root 内。

    resolve=True（默认）：两边都按真实路径比较，符号链接连到外面会被识破。
    resolve=False：只做纯词法比较，调用方保证传入的已经是 resolve 过的路径。

    resolve=False 专门留给"受保护系统目录"这类检查：那里的基准目录来自环境变量，
    本身没有 resolve，词法比较才是原本的语义；强行 resolve 会改变安全边界。
    """
    try:
        if resolve:
            target.resolve().relative_to(root.resolve())
        else:
            target.relative_to(root)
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
