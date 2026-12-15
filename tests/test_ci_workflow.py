"""The CI workflow's token: read-only. A workflow with no `permissions:` block gets the repository's default token,
which may write; this one only checks out the code and runs tests."""
from __future__ import annotations

import re
import unittest
from pathlib import Path

WORKFLOWS = Path(__file__).resolve().parent.parent / ".github" / "workflows"


class Permissions(unittest.TestCase):
    def test_every_workflow_names_a_read_only_token(self):
        files = sorted(WORKFLOWS.glob("*.yml"))
        self.assertTrue(files)
        for f in files:
            text = f.read_text(encoding="utf-8")
            block = re.search(r"^permissions:\n((?:[ ]+\S.*\n)+)", text, re.M)
            self.assertIsNotNone(block, f"{f.name} has no top-level permissions block")
            grants = {k: v.split("#")[0].strip() for k, v in
                      (line.strip().split(": ", 1) for line in block.group(1).splitlines())}
            self.assertEqual(grants.get("contents"), "read", f.name)
            if f.name == "ci.yml":  # tests only: nothing but reading the code
                self.assertEqual(grants, {"contents": "read"})


if __name__ == "__main__":
    unittest.main()
