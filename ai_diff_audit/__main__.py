"""Allow running `python3 -m ai_diff_audit`."""

import sys

from .cli import main

if __name__ == "__main__":
    sys.exit(main())
