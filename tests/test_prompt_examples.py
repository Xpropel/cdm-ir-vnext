"""Prompts teach with generic examples, never with the demo project's members, sheets or answers."""

from __future__ import annotations

import re
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
SKILLS = REPO_ROOT / "cdm_ir" / "skills"
PERSONA = REPO_ROOT / "desktop" / "dsh" / "plugins" / "cad-persona" / "src" / "sections.ts"
DEMO_PROJECT = re.compile(r"BPB\d|水池处|温控测温|P6\s*与\s*P8|06/33|05/33")
# plan.search.md is being rewritten elsewhere (WP1-1); drop this once its member-id example is generic.
PENDING = {"system_docs/l2_hints/plan.search.md": ("BPB01 也认 BPB-1、bpb01，不认 BPB010",)}


class PromptExampleTests(unittest.TestCase):
    def test_hints_skills_and_persona_carry_no_demo_project_examples(self) -> None:
        prompts = [
            *sorted((SKILLS / "system_docs" / "l2_hints").glob("*.md")),
            *sorted((SKILLS / "system_docs" / "l3").glob("*.md")),
            *sorted((SKILLS / "specs").glob("*.json")),
        ]
        self.assertGreater(len(prompts), 40)
        for path in [*prompts, PERSONA]:
            text = path.read_text(encoding="utf-8")
            name = path.relative_to(SKILLS).as_posix() if path.is_relative_to(SKILLS) else path.name
            for phrase in PENDING.get(name, ()):
                text = text.replace(phrase, "")
            with self.subTest(name):
                self.assertEqual(DEMO_PROJECT.findall(text), [])


if __name__ == "__main__":
    unittest.main()
