#!/usr/bin/env python3
"""CLI wrapper that delegates to the zero-dependency `ai_diff_audit` package."""

import os
import sys

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT_DIR not in sys.path:
    sys.path.insert(0, ROOT_DIR)

if __name__ == "__main__":
    from ai_diff_audit.cli import main

    sys.exit(main())
