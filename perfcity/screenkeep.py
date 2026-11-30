"""Keep the display awake while the city is being served ("TV mode").

Windows switches the display off on its power-settings timeout unless something
tells it not to. The same mechanism video players use — SetThreadExecutionState
with ES_CONTINUOUS | ES_DISPLAY_REQUIRED — is what "like a movie" means: the
screen stays on for as long as the flag is held, and releasing it (ES_CONTINUOUS
alone) hands control straight back to Windows power settings.

Display only: this stops the screen timing out; it does not prevent the machine
from sleeping or hibernating. The flag lives in the process, so a hard kill
releases it automatically.
"""

from __future__ import annotations

import sys

ES_CONTINUOUS = 0x80000000
ES_DISPLAY_REQUIRED = 0x00000002


def supported() -> bool:
    """True where the flag can actually be set (Windows)."""
    return sys.platform == "win32"


def apply(keep: bool) -> bool:
    """Hold or release the display-awake flag. Returns True when it took effect."""
    if not supported():
        return False
    import ctypes

    flags = ES_CONTINUOUS | (ES_DISPLAY_REQUIRED if keep else 0)
    ctypes.windll.kernel32.SetThreadExecutionState(flags)
    return True
