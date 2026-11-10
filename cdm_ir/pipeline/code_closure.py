"""把单元的 code_paths 展开成 cdm_ir 内部 import 闭包。

手列清单是「精确但不完整」的最危险形态：annotation_extractor 列了
frames.py，frames 又引 cells.py，改 cells 不会触发重跑但行为变了。
这里对每个列出的 .py 文件用 ast 解析全部 import（含函数内懒加载与
相对导入），传递展开到 cdm_ir 内部的真实文件集，指纹永远覆盖
实际依赖到的代码。目录条目仍整目录计入（.md/.json 提示词资产不解析）。
"""

from __future__ import annotations

import ast
from pathlib import Path
from typing import Iterable

_PARSE_MEMO: dict[tuple[str, int, int], tuple[str, ...]] = {}


def expand_code_paths(
    code_root: Path, paths: Iterable[Path]
) -> tuple[Path, ...]:
    """列出的路径 ∪ 其 .py 文件的 cdm_ir import 传递闭包（有序去重）。"""

    code_root = code_root.resolve()
    ordered: list[Path] = []
    seen: set[Path] = set()
    stack: list[Path] = []

    def _remember(path: Path) -> None:
        if path not in seen:
            seen.add(path)
            ordered.append(path)

    for path in paths:
        path = Path(path).resolve()
        _remember(path)
        if path.is_dir():
            stack.extend(sorted(path.rglob("*.py")))
        elif path.suffix == ".py":
            stack.append(path)

    while stack:
        current = stack.pop()
        for module in _imported_modules(code_root, current):
            for dep in _module_files(code_root, module):
                if dep in seen:
                    continue
                _remember(dep)
                stack.append(dep)
    return tuple(ordered)


def _imported_modules(code_root: Path, path: Path) -> tuple[str, ...]:
    """一个 .py 文件 import 到的 cdm_ir 内部 dotted module 名。"""

    try:
        stat = path.stat()
    except OSError:
        return ()
    key = (str(path), stat.st_size, stat.st_mtime_ns)
    memo = _PARSE_MEMO.get(key)
    if memo is not None:
        return memo

    try:
        tree = ast.parse(path.read_text(encoding="utf-8"))
    except (OSError, SyntaxError):
        _PARSE_MEMO[key] = ()
        return ()

    package_parts = _package_parts(code_root, path)
    modules: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name == "cdm_ir" or alias.name.startswith("cdm_ir."):
                    modules.append(alias.name)
        elif isinstance(node, ast.ImportFrom):
            base = _import_from_base(node, package_parts)
            if base is None:
                continue
            modules.append(base)
            for alias in node.names:
                if alias.name != "*":
                    modules.append(f"{base}.{alias.name}")
    result = tuple(dict.fromkeys(modules))
    _PARSE_MEMO[key] = result
    return result


def _package_parts(code_root: Path, path: Path) -> tuple[str, ...]:
    """该文件所在包的 dotted 前缀，如 ('cdm_ir', 'spatial', 'sheet_regions')。"""

    try:
        relative = path.resolve().relative_to(code_root)
    except ValueError:
        return ()
    return ("cdm_ir", *relative.parent.parts)


def _import_from_base(
    node: ast.ImportFrom, package_parts: tuple[str, ...]
) -> str | None:
    if node.level == 0:
        module = node.module or ""
        if module == "cdm_ir" or module.startswith("cdm_ir."):
            return module
        return None
    if not package_parts:
        return None
    # level=1 是当前包，level=2 是上一级包，依此类推。
    anchor = package_parts[: len(package_parts) - (node.level - 1)]
    if not anchor:
        return None
    if node.module:
        return ".".join((*anchor, node.module))
    return ".".join(anchor)


def _module_files(code_root: Path, dotted: str) -> tuple[Path, ...]:
    parts = dotted.split(".")[1:]  # 去掉前缀 cdm_ir
    files: list[Path] = []
    root_init = code_root / "__init__.py"
    if root_init.is_file():
        files.append(root_init)
    if not parts:
        return tuple(files)
    # Python 导入子模块前会执行沿途每一级包的 __init__.py；
    # 这些初始化文件同样属于行为代码。
    for index in range(1, len(parts)):
        package_init = code_root.joinpath(*parts[:index]) / "__init__.py"
        if package_init.is_file():
            files.append(package_init)
    as_file = code_root.joinpath(*parts).with_suffix(".py")
    if as_file.is_file():
        files.append(as_file)
        return tuple(dict.fromkeys(files))
    as_package = code_root.joinpath(*parts) / "__init__.py"
    if as_package.is_file():
        files.append(as_package)
    return tuple(dict.fromkeys(files))
