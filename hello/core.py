"""核心逻辑：只依赖标准库，便于在任何环境运行。"""

from __future__ import annotations


def greet(name: str = "world") -> str:
    """返回一句问候语。

    >>> greet("DSH")
    'Hello, DSH!'
    """
    name = (name or "").strip() or "world"
    return f"Hello, {name}!"
