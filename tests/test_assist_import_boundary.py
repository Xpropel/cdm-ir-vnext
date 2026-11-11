"""Static import boundary of the LLM assist layer (docs/llm-assisted-tools-architecture.md
§6.3: deterministic tools never reach a model). Sources are read with ``ast``; nothing
checked is imported.

- Deterministic modules, ``cdm_ir/capabilities/**`` (``assist_*.py`` and
  ``plan_image_tools.py`` aside) and ``cdm_ir/vnext/desktop_bridge/**``, import nothing of
  ``cdm_ir.llm``: not at module
  level, not inside a function or under ``TYPE_CHECKING``, not relatively
  (``from ..llm import``), not as ``from cdm_ir import llm``, not through
  ``importlib.import_module`` / ``__import__`` with a literal name. They read assist
  results through the read-only overlay protocol only.
- The model side (``MODEL_SIDE``: the assist services, background and tool,
  ``plan.read_images``, and ``cdm_ir.llm.assist.runner`` / ``jobs``, also by a name the ``cdm_ir.llm.assist``
  package re-exports from those two) is imported only from ``MODEL_SIDE_IMPORTERS``.

The compiler modules that use the older ``cdm_ir.llm`` provider are under neither rule.
"""

from __future__ import annotations

import ast
import fnmatch
import tempfile
import unittest
from collections.abc import Sequence
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
LLM = "cdm_ir.llm"
ASSIST = "cdm_ir.llm.assist"
DETERMINISTIC_DIRS = ("cdm_ir/capabilities", "cdm_ir/vnext/desktop_bridge")
DETERMINISTIC_EXCEPT = (
    "cdm_ir/capabilities/assist_*.py",
    # plan.read_images is a model-side tool like assist.resolve: it submits plan.image_transcribe
    # jobs and runs them on the assist runner. Being in MODEL_SIDE, it is imported only from
    # MODEL_SIDE_IMPORTERS; plan.read and plan.search (plan_tools.py) stay deterministic and see
    # transcripts through cdm_ir.plan.image_transcripts, which only reads the stored stream.
    "cdm_ir/capabilities/plan_image_tools.py",
)
MODEL_SIDE = (
    "cdm_ir.capabilities.assist_support",
    "cdm_ir.capabilities.assist_background",
    "cdm_ir.capabilities.assist_tools",
    "cdm_ir.capabilities.plan_image_tools",
    "cdm_ir.llm.assist.runner",
    "cdm_ir.llm.assist.jobs",
)
MODEL_SIDE_IMPORTERS = (
    "cdm_ir/llm/**",
    "cdm_ir/capabilities/assist_*.py",
    "cdm_ir/capabilities/plan_image_tools.py",
    "cdm_ir/vnext/runtime.py",  # builds the project's AssistServices
    "cdm_ir/capabilities/catalog.py",  # registers assist.resolve (assist_tools, INT-0) and plan.read_images (plan_image_tools)
)


def python_files(root: Path, directory: str) -> list[str]:
    return sorted(
        path.relative_to(root).as_posix() for path in (root / directory).rglob("*.py") if "__pycache__" not in path.parts
    )


def deterministic_files(root: Path) -> list[str]:
    return [
        relative for directory in DETERMINISTIC_DIRS for relative in python_files(root, directory)
        if not any(fnmatch.fnmatch(relative, pattern) for pattern in DETERMINISTIC_EXCEPT)
    ]


def imports_in(relative: str, source: str) -> list[tuple[int, str, tuple[str, ...]]]:
    """``(line, module, names)`` of every import in ``source``, wherever it sits, relative
    ones resolved against ``relative``; ``import_module`` / ``__import__`` of a literal too."""

    package = relative[: -len(".py")].split("/")[:-1]  # a module's package; ``__init__``'s own
    found: list[tuple[int, str, tuple[str, ...]]] = []
    for node in ast.walk(ast.parse(source, filename=relative)):
        if isinstance(node, ast.Import):
            found.extend((node.lineno, alias.name, ()) for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                base = package[: len(package) - (node.level - 1)]
                module = ".".join([*base, *([node.module] if node.module else [])])
            else:
                module = node.module or ""
            found.append((node.lineno, module, tuple(alias.name for alias in node.names)))
        elif isinstance(node, ast.Call) and (name := _literal_import(node)) is not None:
            found.append((node.lineno, name, ()))
    return found


def _literal_import(call: ast.Call) -> str | None:
    func = call.func
    named = isinstance(func, ast.Name) and func.id in ("__import__", "import_module")
    if not (named or isinstance(func, ast.Attribute) and func.attr == "import_module"):
        return None
    first = call.args[0] if call.args else None
    return first.value if isinstance(first, ast.Constant) and isinstance(first.value, str) else None


def _targets(module: str, names: Sequence[str]) -> list[str]:
    """The module and, as ``from module import name`` may name a submodule, each name under it."""

    return [module, *(f"{module}.{name}" for name in names if name != "*")]


def _within(target: str, module: str) -> bool:
    return target == module or target.startswith(module + ".")


def _reexported(root: Path) -> frozenset[str]:
    """The names ``cdm_ir.llm.assist`` re-exports from its runner and jobs modules."""

    tree = ast.parse((root / "cdm_ir/llm/assist/__init__.py").read_text(encoding="utf-8"))
    return frozenset(
        alias.asname or alias.name
        for node in tree.body
        if isinstance(node, ast.ImportFrom) and node.level == 1 and node.module in ("runner", "jobs")
        for alias in node.names
    )


def llm_imports(root: Path) -> list[str]:
    """``path:line module`` of every import of ``cdm_ir.llm`` in a deterministic module."""

    found = []
    for relative in deterministic_files(root):
        for line, module, names in imports_in(relative, (root / relative).read_text(encoding="utf-8")):
            if any(_within(target, LLM) for target in _targets(module, names)):
                found.append(f"{relative}:{line} {module}")
    return found


def model_side_imports(root: Path, importers: Sequence[str] = MODEL_SIDE_IMPORTERS) -> list[str]:
    """``path:line module`` of every import of the model side outside ``importers``."""

    reexported = _reexported(root)
    found = []
    for relative in python_files(root, "cdm_ir"):
        if any(fnmatch.fnmatch(relative, pattern) for pattern in importers):
            continue
        for line, module, names in imports_in(relative, (root / relative).read_text(encoding="utf-8")):
            by_module = any(_within(target, side) for target in _targets(module, names) for side in MODEL_SIDE)
            by_name = module == ASSIST and ("*" in names or bool(reexported.intersection(names)))
            if by_module or by_name:
                found.append(f"{relative}:{line} {module}")
    return found


class ImportBoundaryTests(unittest.TestCase):
    def test_deterministic_modules_import_nothing_of_the_llm_package(self) -> None:
        files = deterministic_files(ROOT)
        for expected in (
            "cdm_ir/capabilities/column_slab_tools.py",
            "cdm_ir/capabilities/catalog.py",
            "cdm_ir/vnext/desktop_bridge/tool_invoke.py",
        ):
            self.assertIn(expected, files)
        self.assertFalse([relative for relative in files if relative.startswith("cdm_ir/capabilities/assist_")])
        self.assertEqual(
            llm_imports(ROOT), [],
            "deterministic modules read assist results through the read-only overlay protocol only",
        )

    def test_the_model_side_is_imported_only_by_the_assist_layer_and_the_runtime(self) -> None:
        self.assertEqual(
            model_side_imports(ROOT), [],
            "only MODEL_SIDE_IMPORTERS may import the assist services, background, tool, runner or jobs",
        )
        everyone = {line.split(":")[0] for line in model_side_imports(ROOT, importers=())}
        self.assertIn("cdm_ir/vnext/runtime.py", everyone)  # the rule has something to hold
        self.assertIn("cdm_ir/capabilities/assist_tools.py", everyone)

    def test_every_form_of_import_is_found(self) -> None:
        tmp = tempfile.TemporaryDirectory(prefix="assist-imports-")
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        sources = {
            "cdm_ir/llm/assist/__init__.py": (ROOT / "cdm_ir/llm/assist/__init__.py").read_text(encoding="utf-8"),
            "cdm_ir/capabilities/plain.py": "import cdm_ir.llm.provider\n",
            "cdm_ir/capabilities/package.py": "from cdm_ir import llm\n",
            "cdm_ir/capabilities/relative.py": "from ..llm.assist import AssistRunner\n",
            "cdm_ir/capabilities/nested.py": "def build():\n    from cdm_ir.llm.assist.jobs import open_jobs\n",
            "cdm_ir/capabilities/typing_only.py": (
                "from typing import TYPE_CHECKING\nif TYPE_CHECKING:\n    from cdm_ir.llm.assist import JobView\n"
            ),
            "cdm_ir/capabilities/dynamic.py": "import importlib\nimportlib.import_module('cdm_ir.llm.assist')\n",
            "cdm_ir/capabilities/sub/deeper.py": "from ...llm import provider\n",
            "cdm_ir/vnext/desktop_bridge/bridge.py": "from ...llm.assist import runner\n",
            "cdm_ir/capabilities/assist_layer.py": "from cdm_ir.llm.assist import AssistRunner\n",
            "cdm_ir/capabilities/clean.py": "from cdm_ir.kernel import contracts\nfrom .models import CapabilitySpec\n",
            "cdm_ir/capabilities/sibling.py": "from .assist_support import AssistServices\n",
            "cdm_ir/reading/runner_name.py": "from cdm_ir.llm.assist import AssistRunner\n",
            "cdm_ir/reading/task_side.py": "from cdm_ir.llm.assist import AssistBudget, ClosedChoiceTask, check_verbatim\n",
            "cdm_ir/reading/tool.py": "from cdm_ir.capabilities import assist_tools\n",
            "cdm_ir/reading/star.py": "from cdm_ir.llm.assist import *\n",
            "cdm_ir/vnext/runtime.py": "from cdm_ir.capabilities.assist_support import AssistServices\n",
        }
        for relative, source in sources.items():
            (root / relative).parent.mkdir(parents=True, exist_ok=True)
            (root / relative).write_text(source, encoding="utf-8")

        def files(found: list[str]) -> list[str]:
            return sorted(line.split(":")[0] for line in found)

        self.assertEqual(files(llm_imports(root)), [
            "cdm_ir/capabilities/dynamic.py",
            "cdm_ir/capabilities/nested.py",
            "cdm_ir/capabilities/package.py",
            "cdm_ir/capabilities/plain.py",
            "cdm_ir/capabilities/relative.py",
            "cdm_ir/capabilities/sub/deeper.py",
            "cdm_ir/capabilities/typing_only.py",
            "cdm_ir/vnext/desktop_bridge/bridge.py",
        ])
        self.assertEqual(files(model_side_imports(root)), [
            "cdm_ir/capabilities/nested.py",
            "cdm_ir/capabilities/relative.py",
            "cdm_ir/capabilities/sibling.py",
            "cdm_ir/capabilities/typing_only.py",
            "cdm_ir/reading/runner_name.py",
            "cdm_ir/reading/star.py",
            "cdm_ir/reading/tool.py",
            "cdm_ir/vnext/desktop_bridge/bridge.py",
        ])


if __name__ == "__main__":
    unittest.main()
