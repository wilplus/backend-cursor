#!/usr/bin/env python3
"""Fill AI page moments for recordings that have none yet.

Run by hand. A recording that already has moments is left as it is,
labels included. The list itself never computes them.

Usage:
    python3 scripts/backfill_ai_page_moments.py
"""
from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from services.ai_page import (  # noqa: E402
    _ready_takes, _ready_uploads, _visible, remember_moments,
)
from services.db import db  # noqa: E402


def main() -> None:
    filled = 0
    for row in [*_ready_takes(db), *_ready_uploads(db)]:
        session = _visible(db, row["id"])
        if not session:
            continue
        remember_moments(db, session)
        filled += 1
    print(filled)


if __name__ == "__main__":
    main()
