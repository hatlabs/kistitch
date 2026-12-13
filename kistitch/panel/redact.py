"""The home directory written as `~` in what the panel shows or keeps: the
user name in it is never needed in a report. Board, project and net names
stay."""

import re
import sys
from functools import cache
from pathlib import Path

WINDOWS = sys.platform == "win32"
SEPARATORS = r"[\\/]"
WINDOWS_SEPARATORS = r"[\\/]+"
"""Either separator, also doubled as in a path written with `repr`."""


@cache
def short_home() -> str | None:
    """This user's home directory in its Windows 8.3 short form, such as
    `C:\\Users\\BOBSMI~1`, which paths from KiCad may use; None off Windows
    or when Windows gives none."""
    if sys.platform != "win32":
        return None
    import ctypes

    home = str(Path.home())
    get_short = ctypes.windll.kernel32.GetShortPathNameW
    size = get_short(home, None, 0)
    if size == 0:
        return None
    buffer = ctypes.create_unicode_buffer(size)
    if get_short(home, buffer, size) == 0:
        return None
    return buffer.value


def redact_home(
    text: str,
    home: str | None = None,
    *,
    windows: bool = WINDOWS,
    short: str | None = None,
) -> str:
    """`text` with `home`, by default this user's home directory, written
    as `~`; on Windows in any case and with either separator, and also in
    its short form `short`, by default this user's when `home` is too. A
    root home is left alone, since it would match every path."""
    if home is None:
        home = str(Path.home())
        short = short_home() if short is None else short
    text = _redact(text, home, windows)
    if windows and short is not None and short.lower() != home.lower():
        text = _redact(text, short, windows)
    return text


def _redact(text: str, home: str, windows: bool) -> str:
    parts = [p for p in re.split(SEPARATORS if windows else "/", home) if p]
    if not parts or (windows and len(parts) == 1):
        return text
    if windows:
        pattern = WINDOWS_SEPARATORS.join(re.escape(p) for p in parts)
    else:
        pattern = "/" + "/".join(re.escape(p) for p in parts)
    flags = re.IGNORECASE if windows else 0
    return re.sub(rf"{pattern}(?!\w)", "~", text, flags=flags)
