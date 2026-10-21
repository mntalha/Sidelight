"""Entry point: ``python -m glanceai`` or the ``glanceai`` launcher."""

from __future__ import annotations

import sys


def main() -> int:
    import glanceai  # noqa: F401 - applies the Qt runtime fix before PySide6 is imported
    from glanceai.app import run

    return run(sys.argv)


if __name__ == "__main__":
    sys.exit(main())
