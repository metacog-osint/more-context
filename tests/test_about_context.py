"""web/app.js: the About page says how Watchfloor differs from Context, and when to use which."""
from __future__ import annotations

import unittest
from pathlib import Path

APP = Path(__file__).resolve().parent.parent / "web" / "app.js"


class AboutContext(unittest.TestCase):
    def test_statement(self):
        about = APP.read_text(encoding="utf-8").split("function viewAbout()")[1].split("async function viewSources()")[0]
        block = about.split('"Watchfloor and Context"')[1]
        for claim in ("every 15 minutes", "two independent sources", "twice a day",
                      "same shift on the zone's past 14 days", "Use Watchfloor", "use Context",
                      "https://context.theintelligence.company"):
            self.assertIn(claim, block)


if __name__ == "__main__":
    unittest.main()
