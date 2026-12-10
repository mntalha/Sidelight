"""The macOS backend, through pyobjc: Quartz window lists and events (:mod:`.desktop`, :mod:`.input`), the
Accessibility API (:mod:`.ax`, :mod:`.accessibility`), Carbon hotkeys (:mod:`.hotkeys`) and the privacy permissions
these need (:mod:`.permissions`).

Positions are points in Quartz's global space: the main display's top-left corner is (0, 0) and y grows downwards,
as in Qt. AppKit's screen frames count from the bottom-left instead; :func:`.desktop.flip` turns them around.
"""
