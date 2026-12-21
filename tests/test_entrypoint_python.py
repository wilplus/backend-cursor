"""
GUARD      The Railway web process starts gunicorn for app:app, not a bare
           system python that can miss the app's dependencies.
CATCHES    A well-meaning edit that drops the gunicorn boot.
IF REMOVED The web service can boot on an interpreter without the app.
PROVES     test_web_execs_gunicorn
             reads the shell SOURCE TEXT (comment lines stripped); it does
             not run the script
WHY        The worker is gone with the MVP queue. The web entrypoint is what
           still boots the app.
"""
from __future__ import annotations

import unittest
from pathlib import Path


def _code(path: str) -> str:
    """Shell source minus comment lines."""
    src = Path(path).read_text(encoding="utf-8")
    return "\n".join(
        line for line in src.splitlines() if not line.lstrip().startswith("#")
    )


class WebInterpreterPinTests(unittest.TestCase):

    def test_web_execs_gunicorn(self):
        code = _code("bin/railway-web.sh")
        self.assertIn("exec gunicorn app:app", code)


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
