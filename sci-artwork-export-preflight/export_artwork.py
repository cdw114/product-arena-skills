#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Root CLI shim forwarding directly to scripts/export_artwork.py so both
`python export_artwork.py <req.json> <plot.py> <out_dir>` and
`python scripts/export_artwork.py <req.json> <plot.py> <out_dir>` work identically.
"""
from __future__ import annotations

import sys
from pathlib import Path

_SCRIPTS_DIR = Path(__file__).resolve().parent / "scripts"
if str(_SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS_DIR))

from export_artwork import main

if __name__ == "__main__":
    raise SystemExit(main())
