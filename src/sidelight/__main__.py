"""Entry point: ``python -m sidelight`` or the ``sidelight`` launcher.

``--bridge-host`` makes it the native messaging host of Sidelight's browser extension instead (what the packaged app
is started with by the browser; see :mod:`sidelight.apply.bridge_host`): no Qt, no window.
"""

from __future__ import annotations

import sys


def main() -> int:
    if "--bridge-host" in sys.argv[1:]:
        from sidelight.apply.bridge_host import main as bridge_host

        return bridge_host([arg for arg in sys.argv[1:] if arg != "--bridge-host"])
    import sidelight  # noqa: F401 - applies the Qt runtime fix before PySide6 is imported
    from sidelight.app import run

    return run(sys.argv)


if __name__ == "__main__":
    sys.exit(main())
