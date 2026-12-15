#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Root CLI shim forwarding directly to scripts/export_artwork.py so both
`python3 -B export_artwork.py <req.json> <plot.py> <out_dir>` and
`python3 -B scripts/export_artwork.py <req.json> <plot.py> <out_dir>` work identically.
"""
from __future__ import annotations

import sys
from pathlib import Path

_CANDIDATE_DIRS = [
    Path(__file__).resolve().parent / "scripts",
    Path("/skills/weekly-skill/scripts"),
]
for _d in _CANDIDATE_DIRS:
    if _d.is_dir() and str(_d) not in sys.path:
        sys.path.insert(0, str(_d))

from export_artwork import main

if __name__ == "__main__":
    raise SystemExit(main())
