"""Boot: `python -m agenda`."""

from __future__ import annotations

import sys

from agenda.server import main

if __name__ == "__main__":
    sys.exit(main())
