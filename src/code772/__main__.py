"""Allow ``python -m code772``."""

from __future__ import annotations

import sys

from code772.cli import main

if __name__ == "__main__":
    sys.exit(main())
