"""Sidelight: a helper at the side of your screen that sees what you see. Talk to it, show it things, no copy-paste."""

from sidelight._bootstrap import harden_process, prepare_qt_runtime

__version__ = "0.1.0"
APP_NAME = "Sidelight"

harden_process()
prepare_qt_runtime()
