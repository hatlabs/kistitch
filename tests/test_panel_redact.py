import sys
from pathlib import Path

import pytest

from kistitch.panel import redact
from kistitch.panel.redact import redact_home, short_home

POSIX_HOME = "/home/bob"
WINDOWS_HOME = r"C:\Users\Bob"


def posix(text: str) -> str:
    return redact_home(text, POSIX_HOME, windows=False)


def windows(text: str) -> str:
    return redact_home(text, WINDOWS_HOME, windows=True)


class TestPosix:
    def test_the_home_directory_becomes_a_tilde(self) -> None:
        text = 'File "/home/bob/kicad/main.kicad_pcb", line 3'

        assert posix(text) == 'File "~/kicad/main.kicad_pcb", line 3'

    def test_every_occurrence_and_the_home_itself(self) -> None:
        assert posix("/home/bob/a and /home/bob") == "~/a and ~"

    def test_a_longer_name_sharing_the_prefix_stays(self) -> None:
        assert posix("/home/bobby/a") == "/home/bobby/a"

    def test_case_matters(self) -> None:
        assert posix("/HOME/BOB/a") == "/HOME/BOB/a"

    def test_backslashes_are_not_separators(self) -> None:
        assert posix(r"\home\bob\a") == r"\home\bob\a"

    def test_a_short_form_is_ignored(self) -> None:
        text = "/home/BOB~1/a"

        assert redact_home(text, POSIX_HOME, windows=False, short="/home/BOB~1") == text

    def test_a_root_home_redacts_nothing(self) -> None:
        assert redact_home("/usr/lib/a", "/", windows=False) == "/usr/lib/a"


class TestWindows:
    @pytest.mark.parametrize(
        ("path", "redacted"),
        [
            (r"C:\Users\Bob\board.kicad_pcb", r"~\board.kicad_pcb"),
            ("C:/Users/Bob/board.kicad_pcb", "~/board.kicad_pcb"),
            (r"C:\Users/Bob\board.kicad_pcb", r"~\board.kicad_pcb"),
            (r"c:\users\bob\board.kicad_pcb", r"~\board.kicad_pcb"),
        ],
    )
    def test_any_case_and_either_separator(self, path: str, redacted: str) -> None:
        assert windows(f"open {path}") == f"open {redacted}"

    def test_a_longer_name_sharing_the_prefix_stays(self) -> None:
        assert windows(r"C:\Users\Bobby\a") == r"C:\Users\Bobby\a"

    def test_a_repr_d_path_in_an_error_line(self) -> None:
        line = (
            r"FileNotFoundError: [Errno 2] No such file: 'C:\\Users\\Bob\\x.kicad_pro'"
        )

        assert windows(line) == (
            r"FileNotFoundError: [Errno 2] No such file: '~\\x.kicad_pro'"
        )

    def test_a_drive_root_home_redacts_nothing(self) -> None:
        assert redact_home(r"C:\x", "C:\\", windows=True) == r"C:\x"


class TestWindowsShortForm:
    """The home's 8.3 short form, as in KiCad's socket path."""

    HOME = r"C:\Users\Bob Smith"
    SHORT = r"C:\Users\BOBSMI~1"
    SOCKET = r"ipc://C:\Users\BOBSMI~1\AppData\Local\Temp\kicad\api.sock"

    def redact(self, text: str, short: str | None = SHORT) -> str:
        return redact_home(text, self.HOME, windows=True, short=short)

    def test_the_short_form_becomes_a_tilde(self) -> None:
        assert self.redact(self.SOCKET) == r"ipc://~\AppData\Local\Temp\kicad\api.sock"

    def test_the_short_form_in_any_case(self) -> None:
        assert self.redact(r"c:\users\bobsmi~1\a") == r"~\a"

    def test_the_long_form_still_becomes_a_tilde(self) -> None:
        assert self.redact(rf"{self.HOME}\a and {self.SHORT}\b") == r"~\a and ~\b"

    @pytest.mark.parametrize("short", [None, HOME], ids=["none", "same-as-long"])
    def test_without_a_short_form_only_the_long_form_goes(
        self, short: str | None
    ) -> None:
        text = rf"{self.HOME}\a {self.SHORT}\b"

        assert self.redact(text, short) == rf"~\a {self.SHORT}\b"

    def test_the_default_home_brings_its_short_form(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(Path, "home", lambda: self.HOME)
        monkeypatch.setattr(redact, "short_home", lambda: self.SHORT)

        assert redact_home(self.SOCKET, windows=True) == (
            r"ipc://~\AppData\Local\Temp\kicad\api.sock"
        )


@pytest.mark.skipif(sys.platform == "win32", reason="Windows has short forms")
def test_no_short_form_off_windows() -> None:
    assert short_home() is None


def test_defaults_to_this_machines_home() -> None:
    home = Path.home()

    assert redact_home(str(home / "board.kicad_pcb")) == str(
        Path("~") / "board.kicad_pcb"
    )
