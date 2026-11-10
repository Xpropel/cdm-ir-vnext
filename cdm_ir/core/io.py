"""JSONL / JSON 读写的唯一实现。

全项目的 `_read_jsonl` / `_write_json*` 都收敛到这里。读侧三种纪律：

- ``iter_jsonl`` / ``read_jsonl``：文件缺失视为空，坏行报错（默认，适合可选输入）。
- ``iter_jsonl_strict``：文件缺失立即报错（适合必需输入，诚实失败）。
- ``iter_jsonl_lenient`` / ``read_jsonl_lenient``：容缺，跳过坏行，只留 dict
  （适合读外部或历史产物）。

写侧两种字节格式，选择即约定，不得混用同一文件：

- ``write_jsonl``：默认分隔符（``", "``/``": "``），提取器产物沿用。
- ``write_jsonl_compact``：紧凑分隔符（``","``/``":"``），L3+ builder 产物沿用。
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Iterable, Iterator, Mapping, Sequence


def resolved_stays_under(target: str | Path, root: str | Path) -> bool:
    """True when ``Path.resolve()`` of *target* is *root* or a descendant.

    Writers that persist into a project's ``components/`` must refuse when the
    resolved real path escapes the project output root (a symlink pointing
    outside). Compare resolved paths; a logical path under ``components/`` is
    not enough.
    """

    resolved_target = Path(target).expanduser().resolve()
    resolved_root = Path(root).expanduser().resolve()
    return resolved_target == resolved_root or resolved_target.is_relative_to(
        resolved_root
    )


def component_write_escape(
    target: str | Path,
    project_root: str | Path | None = None,
) -> dict[str, Any] | None:
    """Skip record when the resolved component dir leaves the project output root.

    Infer *project_root* from an unresolved ``*/components/<name>`` parent when
    the caller does not pass one. Return None when the write is allowed or the
    root cannot be determined.
    """

    path = Path(target).expanduser()
    root = Path(project_root).expanduser() if project_root else None
    if root is None and path.parent.name == "components":
        root = path.parent.parent
    if root is None:
        return None
    if resolved_stays_under(path, root):
        return None
    return {
        "status": "skipped",
        "reason": "component_path_escapes_project_root",
        "target_dir": str(path),
        "resolved_target_dir": str(path.resolve()),
        "project_root": str(root.resolve()),
    }


def read_jsonl(path: str | Path) -> list[dict[str, Any]]:
    return list(iter_jsonl(path))


def iter_jsonl(path: str | Path) -> Iterator[dict[str, Any]]:
    path = Path(path)
    if not path.is_file():
        return
    with path.open(encoding="utf-8") as stream:
        for line in stream:
            if line.strip():
                yield json.loads(line)


def iter_jsonl_strict(path: str | Path) -> Iterator[dict[str, Any]]:
    with Path(path).open(encoding="utf-8") as stream:
        for line in stream:
            if line.strip():
                yield json.loads(line)


def read_jsonl_lenient(path: str | Path) -> list[dict[str, Any]]:
    return list(iter_jsonl_lenient(path))


def iter_jsonl_lenient(path: str | Path) -> Iterator[dict[str, Any]]:
    path = Path(path)
    if not path.is_file():
        return
    with path.open(encoding="utf-8") as stream:
        for line in stream:
            if not line.strip():
                continue
            try:
                item = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(item, dict):
                yield item


def write_jsonl(path: str | Path, records: Sequence[Mapping[str, Any]]) -> None:
    Path(path).write_text(
        "".join(json.dumps(record, ensure_ascii=False) + "\n" for record in records),
        encoding="utf-8",
    )


def write_jsonl_compact(
    path: str | Path, records: Iterable[Mapping[str, Any]]
) -> None:
    with Path(path).open("w", encoding="utf-8") as stream:
        for record in records:
            stream.write(json.dumps(record, ensure_ascii=False, separators=(",", ":")))
            stream.write("\n")


def write_json(path: str | Path, value: Mapping[str, Any]) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(value, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
