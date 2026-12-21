"""A launcherek és a program mappái egy helyen.

A modulok a saját névterükbe importálják őket (from paths import HEROIC), így a tesztek
modulonként cserélhetik őket ideiglenes mappára (mock.patch.object(indicator, "HEROIC", ...)).
"""

import os
from pathlib import Path

HOME = Path.home()
HEROIC = HOME / ".config/heroic"
STEAM = HOME / ".local/share/Steam"
SYSTEM_TOOL_DIRS = (Path("/usr/share/steam/compatibilitytools.d"),
                    Path("/usr/local/share/steam/compatibilitytools.d"))
CONFIG_DIR = Path(os.environ.get("XDG_CONFIG_HOME") or HOME / ".config") / "game-inspector"
STATE_DIR = Path(os.environ.get("XDG_STATE_HOME") or HOME / ".local/state") / "game-inspector"
OPTISCALER_MANIFEST = HOME / ".cache/protonfixes/upscalers/manifest.json"
