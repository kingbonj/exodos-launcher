# SPDX-License-Identifier: GPL-3.0-or-later
"""Select fullscreen side panels for one native DOSBox process."""
from pathlib import Path
import os
import re

HERE = Path(__file__).resolve().parent
DEFAULT = "nightfall"
THEMES = (DEFAULT, "exodos", "gruvbox", "srcery")
BLACK = "#000000"
OFF = "off"
EXTENSIONS = {".png", ".jpg", ".jpeg"}
HEX = re.compile(r"#[0-9a-fA-F]{6}\Z")


def choice(settings):
    value = settings.get("artwork") if isinstance(settings, dict) else None
    if isinstance(value, str) and "\x00" not in value:
        if value == OFF:
            return BLACK
        if HEX.fullmatch(value):
            return value.upper()
        if value in THEMES or (Path(value).is_absolute() and Path(value).suffix.lower() in EXTENSIONS):
            return value
    return DEFAULT


def image_path(value, directory=HERE):
    value = choice({"artwork": value})
    directory = Path(directory)
    if HEX.fullmatch(value):
        return None
    if value in THEMES:
        return directory/"media"/(value+"-panels.png")
    else:
        path = Path(value)
        try:
            if path.is_absolute() and path.suffix.lower() in EXTENSIONS and path.is_file() and os.access(path, os.R_OK):
                return path
        except OSError:
            pass
    return directory/"media"/"nightfall-panels.png"


def environment(config, settings, directory=HERE):
    """Leave the launcher and desktop untouched. Alt+Enter can enable panels later."""
    value = choice(settings)
    if value == BLACK or os.name != "posix" or not os.environ.get("DISPLAY"):
        return None
    if not re.search(r"(?im)^\s*output\s*=\s*opengl(?:nb)?\b", config):
        return None
    library = Path(directory)/"side_art.so"
    if re.search(r"[\s:]", str(library)) or not library.is_file():
        return None
    color = bool(HEX.fullmatch(value))
    if not color:
        path = image_path(value, directory)
        if not path.is_file():
            return None
    env = os.environ.copy()
    # A previous launch's image/colour selector must not affect this choice.
    env.pop("EXODOS_PANEL_IMAGE", None)
    env.pop("EXODOS_PANEL_COLOR", None)
    previous = env.get("LD_PRELOAD", "")
    env["LD_PRELOAD"] = str(library) + (":" + previous if previous else "")
    if color:
        env["EXODOS_PANEL_COLOR"] = value
    else:
        env["EXODOS_PANEL_IMAGE"] = str(path)
    return env
