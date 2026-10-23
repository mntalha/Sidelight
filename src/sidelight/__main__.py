"""Entry point: ``python -m sidelight`` or the ``sidelight`` launcher."""

from __future__ import annotations

import sys


def main() -> int:
    import sidelight  # noqa: F401 - applies the Qt runtime fix before PySide6 is imported
    from sidelight.app import run

    return run(sys.argv)


if __name__ == "__main__":
    sys.exit(main())
