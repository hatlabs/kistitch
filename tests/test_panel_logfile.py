import errno
import importlib.metadata
import io
import os
import sys
import threading
import time
from pathlib import Path
from types import TracebackType

import pytest
from loguru import logger

from kistitch.panel.logfile import KEEP, open_log

pytestmark = pytest.mark.usefixtures("restore_logging")

SOCKET = "ipc:///tmp/kicad/api.sock"
LOCAL_VALUE = "local-value-in-a-frame"
TOKEN = "token-value-never-logged"
DEAD_PID = 4_194_305
"""Above every POSIX system's largest PID, so no process has it."""


def open_in(folder: Path, socket: str = SOCKET, claim: str = "SERVING") -> Path:
    path = open_log(str(folder), socket=socket, claim=claim, pyside="6.12.0")
    assert path is not None
    return path


def warnings() -> list[str]:
    lines: list[str] = []
    logger.add(lambda m: lines.append(str(m)), format="{level.name} {message}")
    return lines


def fail_with_a_local() -> None:
    value = LOCAL_VALUE.upper()
    raise ValueError(len(value))


def older_log(folder: Path, name: str, age_s: float) -> Path:
    path = folder / name
    path.write_text("old\n")
    when = time.time() - age_s
    os.utime(path, (when, when))
    return path


def old_name(i: int, pid: int = DEAD_PID) -> str:
    return f"kistitch-panel-20260101-0000{i:02d}-{pid}.log"


def panel_logs(folder: Path) -> set[Path]:
    return {p for p in folder.iterdir() if p.name.startswith("kistitch-panel-")}


class TestSink:
    def test_info_and_debug_both_reach_the_file(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("LOGURU_LEVEL", "INFO")
        path = open_in(tmp_path)

        logger.info("an info line")
        logger.debug("a debug line")

        text = path.read_text(encoding="utf-8")
        assert "an info line" in text
        assert "a debug line" in text

    def test_the_file_is_in_the_folder_named_for_the_panel_and_process(
        self, tmp_path: Path
    ) -> None:
        path = open_in(tmp_path / "logs")

        assert path.parent == tmp_path / "logs"
        assert path.name.startswith("kistitch-panel-")
        assert path.name.endswith(f"-{os.getpid()}.log")

    def test_lines_reach_the_file_before_it_is_closed(self, tmp_path: Path) -> None:
        path = open_in(tmp_path)

        logger.info("written at once")

        assert "written at once" in path.read_text(encoding="utf-8")

    def test_a_traceback_is_written_without_local_values(self, tmp_path: Path) -> None:
        path = open_in(tmp_path)

        try:
            fail_with_a_local()
        except ValueError as e:
            logger.opt(exception=e).error("it failed")

        text = path.read_text(encoding="utf-8")
        assert "Traceback" in text
        assert "fail_with_a_local" in text
        assert LOCAL_VALUE.upper() not in text

    def test_the_home_directory_is_written_as_tilde(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        home = Path(__file__).parent
        monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))
        path = open_in(tmp_path)

        logger.info(f"board at {home}/main.kicad_pcb")
        try:
            fail_with_a_local()
        except ValueError as e:
            logger.opt(exception=e).error("it failed")

        text = path.read_text(encoding="utf-8")
        assert "board at ~/main.kicad_pcb" in text
        assert "~/test_panel_logfile.py" in text
        assert str(home) not in text


class TestHeader:
    def header(self, path: Path) -> str:
        return path.read_text(encoding="utf-8")

    def test_the_file_starts_with_the_versions_socket_and_claim(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.delenv("KICAD_API_SOCKET", raising=False)
        monkeypatch.delenv("KICAD_API_TOKEN", raising=False)
        path = open_in(tmp_path, claim="ALONE")
        logger.info("after the header")

        text = self.header(path)
        head, _, rest = text.partition("after the header")
        kistitch = importlib.metadata.version("kistitch")
        kipy = importlib.metadata.version("kicad-python")
        assert f"kistitch {kistitch}" in head
        assert f"Python {sys.version.split()[0]}" in head
        assert f"kipy {kipy}" in head
        assert "PySide6 6.12.0" in head
        assert "OS: " in head
        assert f"KiCad socket: {SOCKET} (kipy's default)" in head
        assert "KiCad API token: not set" in head
        assert "Instance claim: ALONE" in head
        assert "Instance claim" not in rest

    def test_a_socket_from_the_environment_is_named_so_and_home_redacted(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        socket = f"ipc://{Path.home()}/.var/kicad/api.sock"
        monkeypatch.setenv("KICAD_API_SOCKET", socket)

        text = self.header(open_in(tmp_path, socket=socket))

        assert "KiCad socket: ipc://~/.var/kicad/api.sock (KICAD_API_SOCKET)" in text

    def test_a_set_token_is_said_to_be_set_and_never_written(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("KICAD_API_TOKEN", TOKEN)
        path = open_in(tmp_path)
        logger.info("a line")

        text = self.header(path)
        assert "KiCad API token: set" in text
        assert TOKEN not in text


class TestRetention:
    def test_the_newest_by_modification_time_are_kept_with_the_new_one(
        self, tmp_path: Path
    ) -> None:
        # Names sort the other way round from ages, so a name-based pick fails.
        old = [older_log(tmp_path, old_name(i), 100 + i) for i in range(12)]
        other = older_log(tmp_path, "other.log", 10_000)
        notes = older_log(tmp_path, "kistitch-panel-notes.txt", 10_000)

        new = open_in(tmp_path)

        assert panel_logs(tmp_path) - {notes} == {new, *old[: KEEP - 1]}
        assert other.exists()
        assert notes.exists()

    @pytest.mark.skipif(
        sys.platform == "win32", reason="Windows refuses to delete a file held open"
    )
    def test_a_running_panels_file_is_kept_however_old(self, tmp_path: Path) -> None:
        old = [older_log(tmp_path, old_name(i), 100 + i) for i in range(KEEP + 2)]
        running = older_log(tmp_path, old_name(99, os.getppid()), 10_000)

        new = open_in(tmp_path)

        assert panel_logs(tmp_path) == {new, *old[: KEEP - 1], running}

    def test_an_old_file_with_this_process_id_is_pruned(self, tmp_path: Path) -> None:
        old = [older_log(tmp_path, old_name(i), 100 + i) for i in range(KEEP + 2)]
        reused = older_log(tmp_path, old_name(99, os.getpid()), 10_000)

        new = open_in(tmp_path)

        assert panel_logs(tmp_path) == {new, *old[: KEEP - 1]}
        assert not reused.exists()

    def test_a_file_that_cannot_be_deleted_is_skipped(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        old = [older_log(tmp_path, old_name(i), 100 + i) for i in range(KEEP + 2)]
        held = old[-1]
        unlink = Path.unlink

        def refuse(self: Path, missing_ok: bool = False) -> None:
            if self == held:
                raise PermissionError("held by another panel")
            unlink(self, missing_ok)

        monkeypatch.setattr(Path, "unlink", refuse)

        new = open_in(tmp_path)

        assert panel_logs(tmp_path) == {new, *old[: KEEP - 1], held}


class TestNoFolder:
    @pytest.mark.parametrize("folder", ["", "relative/logs"], ids=["empty", "relative"])
    def test_no_usable_folder_gives_none_after_one_warning(
        self, folder: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.chdir(tmp_path)
        lines = warnings()

        assert open_log(folder, socket=SOCKET, claim="SERVING", pyside="6") is None

        assert [line.split()[0] for line in lines] == ["WARNING"]
        assert list(tmp_path.iterdir()) == []

    def test_a_folder_that_is_a_file_gives_none_after_one_warning(
        self, tmp_path: Path
    ) -> None:
        taken = tmp_path / "logs"
        taken.write_text("")
        lines = warnings()

        assert open_log(str(taken), socket=SOCKET, claim="SERVING", pyside="6") is None

        assert [line.split()[0] for line in lines] == ["WARNING"]

    @pytest.mark.skipif(
        sys.platform == "win32" or os.geteuid() == 0,
        reason="needs a directory permission that binds this user",
    )
    def test_a_folder_that_cannot_be_written_gives_none(self, tmp_path: Path) -> None:
        folder = tmp_path / "logs"
        folder.mkdir()
        folder.chmod(0o500)
        lines = warnings()
        try:
            assert (
                open_log(str(folder), socket=SOCKET, claim="SERVING", pyside="6")
                is None
            )
        finally:
            folder.chmod(0o700)

        assert [line.split()[0] for line in lines] == ["WARNING"]

    def test_a_header_that_cannot_be_written_gives_none_and_closes_the_file(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        class Full(io.StringIO):
            def write(self, s: str) -> int:
                raise OSError(errno.ENOSPC, "No space left on device")

        full = Full()
        real_open = Path.open

        def open_full(self: Path, *args: object, **kwargs: object) -> io.IOBase:
            if self.parent == tmp_path:
                return full
            return real_open(self, *args, **kwargs)

        monkeypatch.setattr(Path, "open", open_full)
        hooks = (sys.excepthook, threading.excepthook)
        lines = warnings()

        assert (
            open_log(str(tmp_path), socket=SOCKET, claim="SERVING", pyside="6") is None
        )

        assert [line.split()[0] for line in lines] == ["WARNING"]
        assert full.closed
        assert (sys.excepthook, threading.excepthook) == hooks

    def test_no_folder_leaves_the_exception_hooks_alone(self) -> None:
        hooks = (sys.excepthook, threading.excepthook)

        open_log("", socket=SOCKET, claim="SERVING", pyside="6")

        assert (sys.excepthook, threading.excepthook) == hooks


class TestUncaught:
    def test_an_uncaught_exception_is_logged_and_the_old_hook_still_runs(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        seen: list[type[BaseException]] = []

        def previous(
            kind: type[BaseException],
            value: BaseException,
            tb: TracebackType | None,
        ) -> None:
            seen.append(kind)

        monkeypatch.setattr(sys, "excepthook", previous)
        path = open_in(tmp_path)

        try:
            raise LookupError("uncaught in the main thread")
        except LookupError as e:
            sys.excepthook(type(e), e, e.__traceback__)

        assert "uncaught in the main thread" in path.read_text(encoding="utf-8")
        assert seen == [LookupError]

    def test_an_exception_in_a_thread_is_logged_and_the_old_hook_still_runs(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        seen: list[threading.ExceptHookArgs] = []
        monkeypatch.setattr(threading, "excepthook", seen.append)
        path = open_in(tmp_path)

        def fail() -> None:
            raise LookupError("uncaught in a thread")

        thread = threading.Thread(target=fail)
        thread.start()
        thread.join()

        assert "uncaught in a thread" in path.read_text(encoding="utf-8")
        assert [args.exc_type for args in seen] == [LookupError]
