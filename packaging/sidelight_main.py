"""Entry point of the packaged app, on Windows and macOS (see scripts/build_app.py): the same as ``python -m sidelight``."""

import sys

from sidelight.__main__ import main

if __name__ == "__main__":
    sys.exit(main())
