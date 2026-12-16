"""The panel's log file: one per panel process, in a folder the caller
gives, that keeps everything the panel logs, tracebacks and uncaught
exceptions included, after the panel exits (`open_log`).

The file starts with a header a bug report needs first. Its lines, the
header's too, have the home directory written as `~`, and its tracebacks
show no local variable values, which can hold KiCad's API token. Only the
newest `KEEP` of the panel's own files stay in the folder.
"""

import contextlib
import importlib.metadata
import os
import platform
import re
import sys
import threading
from datetime import datetime
from pathlib import Path
from types import TracebackType
from typing import TextIO

from loguru import logger

from kistitch.panel.redact import redact_home

KEEP = 10
"""The panel's log files kept in the folder, the new one included."""
NAME_PREFIX = "kistitch-panel-"
NAME_PATTERN = re.compile(rf"{NAME_PREFIX}\d{{8}}-\d{{6}}-\d+\.log")
"""The panel's own files: retention never touches another."""
TIME_FORMAT = "%Y%m%d-%H%M%S"
SOCKET_VARIABLE = "KICAD_API_SOCKET"
TOKEN_VARIABLE = "KICAD_API_TOKEN"
NO_FOLDER = "The panel keeps no log file"
UNCAUGHT = "Uncaught exception"
UNCAUGHT_IN_THREAD = "Uncaught exception in thread {}"


class _RedactingFile:
    """A loguru sink writing to `file` with the home directory as `~`;
    closed when loguru removes it."""

    def __init__(self, file: TextIO) -> None:
        self._file = file

    def write(self, message: str) -> None:
        self._file.write(redact_home(message))

    def stop(self) -> None:
        self._file.close()


def open_log(folder: str, *, socket: str, claim: str, pyside: str) -> Path | None:
    """Log everything from DEBUG up, and uncaught exceptions, to a new file
    in `folder`, after a header naming `socket`, KiCad's socket as kipy
    resolves it, the instance `claim`'s outcome and the `pyside` version.

    The file's path, or None, after one warning, when `folder` is empty or
    relative or the file or its header can't be written there.
    """
    if not folder or not Path(folder).is_absolute():
        logger.warning(f"{NO_FOLDER}: no absolute folder for it ({folder!r})")
        return None
    started = datetime.now()
    path = Path(folder) / f"{NAME_PREFIX}{started:{TIME_FORMAT}}-{os.getpid()}.log"
    lines = header(started, socket, claim, pyside)
    file: TextIO | None = None
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        file = path.open("w", encoding="utf-8", buffering=1)
        sink = _RedactingFile(file)
        for line in lines:
            sink.write(line + "\n")
    except OSError as e:
        if file is not None:
            with contextlib.suppress(OSError):
                file.close()
        logger.warning(f"{NO_FOLDER}: {e}")
        return None
    _prune(path)
    logger.add(sink, level="DEBUG", backtrace=True, diagnose=False)
    _hook_uncaught()
    return path


def header(started: datetime, socket: str, claim: str, pyside: str) -> list[str]:
    """The lines the file starts with: versions, how the panel found KiCad,
    whether it has a token (never its value) and the instance claim."""
    source = SOCKET_VARIABLE if SOCKET_VARIABLE in os.environ else "kipy's default"
    token = "set" if os.environ.get(TOKEN_VARIABLE) else "not set"
    return [
        f"kistitch panel log, started {started:%Y-%m-%d %H:%M:%S}",
        f"kistitch {importlib.metadata.version('kistitch')}",
        f"Python {platform.python_version()}",
        f"kipy {importlib.metadata.version('kicad-python')}",
        f"PySide6 {pyside}",
        f"OS: {platform.platform()}",
        f"KiCad socket: {socket} ({source})",
        f"KiCad API token: {token}",
        f"Instance claim: {claim}",
        "",
    ]


def _prune(new: Path) -> None:
    """Delete all but the newest `KEEP` panel log files beside `new`, by
    modification time, skipping any that can't be read or deleted, such as
    one another panel holds open on Windows, and any of a panel still
    running elsewhere."""
    aged: list[tuple[float, Path]] = []
    try:
        candidates = [
            p
            for p in new.parent.iterdir()
            if p != new and NAME_PATTERN.fullmatch(p.name)
        ]
    except OSError as e:
        logger.warning(f"Cannot list old panel logs: {e}")
        return
    for p in candidates:
        try:
            aged.append((p.stat().st_mtime, p))
        except OSError:
            continue
    aged.sort(reverse=True)
    for _, p in aged[KEEP - 1 :]:
        if _running_elsewhere(int(p.stem.rsplit("-", 1)[1])):
            continue
        try:
            p.unlink()
        except OSError:
            continue


def _running_elsewhere(pid: int) -> bool:
    """Whether another process with `pid` runs, so its file may be open:
    a file with this process's own PID is an older panel's that had it.
    Never on Windows, where `os.kill` would end the process and a file
    held open can't be deleted anyway."""
    if sys.platform == "win32" or pid == os.getpid():
        return False
    try:
        os.kill(pid, 0)
    except (ProcessLookupError, OverflowError):
        return False
    except PermissionError:
        return True
    return True


def _hook_uncaught() -> None:
    """Log uncaught exceptions, in the main thread and others, before the
    hooks in place now handle them as they did."""
    previous = sys.excepthook
    previous_thread = threading.excepthook

    def excepthook(
        kind: type[BaseException], value: BaseException, tb: TracebackType | None
    ) -> None:
        logger.opt(exception=(kind, value, tb)).error(UNCAUGHT)
        previous(kind, value, tb)

    def thread_excepthook(args: threading.ExceptHookArgs) -> None:
        # The default hook ignores SystemExit, so this one does too.
        if args.exc_type is not SystemExit and args.exc_value is not None:
            name = args.thread.name if args.thread is not None else "?"
            logger.opt(
                exception=(args.exc_type, args.exc_value, args.exc_traceback)
            ).error(UNCAUGHT_IN_THREAD.format(name))
        previous_thread(args)

    sys.excepthook = excepthook
    threading.excepthook = thread_excepthook
