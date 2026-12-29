"""Modular identifier detector backing `scripts/pii_scan.py` (stdlib only)."""

import os
import sys

sys.dont_write_bytecode = True
sys.pycache_prefix = os.path.join(os.devnull, "nora-pii-no-pycache")
