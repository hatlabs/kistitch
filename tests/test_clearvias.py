import sys

import kipy.board_types
import pytest
from kipy.errors import ConnectionError as KiCadConnectionError
from shapely.geometry import LineString, box

from kistitch import clear_command, clearvias, cli, commit
from kistitch.clearvias import RemovableVias, stitching_vias
from kistitch.commit import (
    DRY_RUN_REFILL_MESSAGE,
    REFILLS_OFF_MESSAGE,
    UNKNOWN_PUSH_REFILL_MESSAGE,
    CommitOutcome,
    eco2_segment,
)
from kistitch.overlay import DEFAULT_OVERLAY_LAYERS
from kistitch.progress import Cancelled, Stage
from kistitch.snapshot import Pad, PadKind, Snapshot, Track, Via, Zone

TWO_LAYERS = ("F.Cu", "B.Cu")
GND_AREA = box(0, 0, 20, 20)
POWER_AREA = box(20, 0, 40, 20)


def zone(net, outline):
    return Zone(
        net=net,
        layers=TWO_LAYERS,
        priority=0,
        outline=outline,
        fills={L: outline for L in TWO_LAYERS},
    )


ZONES = (zone("GND", GND_AREA), zone("+3.3V", POWER_AREA))


def via(net, x, y, locked=False):
    return Via(
        id=f"{net}@{x},{y}",
        net=net,
        position=(x, y),
        diameter=0.6,
        drill=0.3,
        locked=locked,
    )


def snapshot(vias, tracks=(), pads=(), zones=ZONES):
    return Snapshot(
        copper_layers=TWO_LAYERS,
        vias=list(vias),
        tracks=list(tracks),
        pads=list(pads),
        zones=list(zones),
    )


def test_unattached_via_in_its_pour_is_removed():
    v = via("GND", 10, 10)

    assert stitching_vias(snapshot([v])) == [v]


def test_via_with_a_same_net_track_ending_on_it_is_kept():
    v = via("GND", 10, 10)
    t = Track("t", "GND", "F.Cu", 0.2, LineString([(5, 10), (10, 10)]))

    assert stitching_vias(snapshot([v], tracks=[t])) == []


@pytest.mark.parametrize(
    ("pad_net", "removed"), [("GND", False), ("+3.3V", True)], ids=["same", "other"]
)
def test_only_a_same_net_pad_keeps_the_via(pad_net, removed):
    v = via("GND", 10, 10)
    p = Pad(
        id="p",
        footprint_id=None,
        net=pad_net,
        kind=PadKind.SMD,
        number="1",
        position=(10, 10),
        drill=0.0,
        shapes={"F.Cu": box(9, 9, 11, 11)},
    )

    assert stitching_vias(snapshot([v], pads=[p])) == ([v] if removed else [])


def test_locked_via_is_kept():
    assert stitching_vias(snapshot([via("GND", 10, 10, locked=True)])) == []


def test_via_without_a_zone_or_outside_its_fill_is_kept():
    no_zone = via("SIG", 10, 10)
    outside = via("GND", 30, 10)

    assert stitching_vias(snapshot([no_zone, outside])) == []


def test_nets_limit_the_removal():
    gnd, power = via("GND", 10, 10), via("+3.3V", 30, 10)

    assert stitching_vias(snapshot([gnd, power])) == [gnd, power]
    assert stitching_vias(snapshot([gnd, power]), nets=["GND"]) == [gnd]


# ---- kistitch clear --vias -------------------------------------------------------


class ViaBoard:
    """A board without images whose vias `clear --vias` may remove."""

    def __init__(self, vias, shapes=(), push_error=None):
        self.vias = vias
        self.shapes = list(shapes)
        self.push_error = push_error
        self.calls: list = []
        self.labels: list[str] = []

    def get_shapes(self):
        return self.shapes

    def get_footprints(self):
        return []

    def get_vias(self):
        return self.vias

    def begin_commit(self):
        self.calls.append("begin_commit")
        return "c"

    def remove_items(self, items):
        self.calls.append(("remove_items", [i.id.value for i in items]))

    def push_commit(self, c, message=""):
        self.calls.append("push_commit")
        self.labels.append(message)
        if self.push_error is not None:
            raise self.push_error

    def drop_commit(self, c):
        self.calls.append("drop_commit")

    def refill_zones(self, block=True, max_poll_seconds=0):
        self.calls.append("refill_zones")


class FakeKiCad:
    def __init__(self, board):
        self.board = board

    def get_board(self):
        return self.board

    def ping(self):
        pass


def kipy_via(via_id):
    v = kipy.board_types.Via()
    v.proto.id.value = via_id
    return v


def clear(monkeypatch, snap, argv, **board_args):
    board = ViaBoard([kipy_via(v.id) for v in snap.vias], **board_args)
    monkeypatch.setattr(cli.kipy, "KiCad", lambda: FakeKiCad(board))

    def from_board(b):
        b.calls.append("snapshot")
        return snap

    monkeypatch.setattr(clearvias.Snapshot, "from_board", staticmethod(from_board))
    monkeypatch.setattr(cli, "configure_logging", lambda: None)
    monkeypatch.setattr(sys, "argv", ["kistitch", *argv])
    cli.main()
    return board


TWO_GND_ONE_POWER = (via("GND", 5, 5), via("GND", 15, 5), via("+3.3V", 30, 5))


def test_clear_vias_refills_selects_removes_in_one_commit_then_refills(
    monkeypatch, log
):
    board = clear(monkeypatch, snapshot(TWO_GND_ONE_POWER), ["clear", "--vias"])

    assert any("Removing stitching vias: 2 on GND, 1 on +3.3V" in m for m in log)
    assert board.calls == [
        "refill_zones",
        "snapshot",
        "snapshot",
        "begin_commit",
        ("remove_items", [v.id for v in TWO_GND_ONE_POWER]),
        "push_commit",
        "refill_zones",
    ]
    assert board.labels[0].startswith("kistitch clear ")


def test_clear_vias_and_markers_go_in_one_remove(monkeypatch):
    marker = eco2_segment((1, 1), (2, 2))
    marker.proto.id.value = "marker"
    snap = snapshot(TWO_GND_ONE_POWER[:1])

    board = clear(monkeypatch, snap, ["clear", "--vias"], shapes=[marker])

    assert board.calls[3:6] == [
        "begin_commit",
        ("remove_items", ["marker", TWO_GND_ONE_POWER[0].id]),
        "push_commit",
    ]


def test_clear_vias_skips_the_refill_when_the_push_times_out(monkeypatch, log):
    # A lost connection would leave the refill waiting out its deadline.
    board = clear(
        monkeypatch,
        snapshot(TWO_GND_ONE_POWER),
        ["clear", "--vias"],
        push_error=KiCadConnectionError("timed out"),
    )

    assert board.calls[-1] == "push_commit"
    assert board.calls.count("refill_zones") == 1  # before counting only
    assert any("it may have landed" in m for m in log)
    assert any(UNKNOWN_PUSH_REFILL_MESSAGE in m for m in log)


def test_clear_vias_without_refills_does_not_ask_for_a_refill_after_a_lost_push(
    monkeypatch, log
):
    board = clear(
        monkeypatch,
        snapshot(TWO_GND_ONE_POWER),
        ["--no-refill", "clear", "--vias"],
        push_error=KiCadConnectionError("timed out"),
    )

    assert board.calls[-1] == "push_commit"
    assert any("it may have landed" in m for m in log)
    assert not any(UNKNOWN_PUSH_REFILL_MESSAGE in m for m in log)


def test_clear_without_vias_does_not_ask_for_a_refill_after_a_lost_push(
    monkeypatch, log
):
    marker = eco2_segment((1, 1), (2, 2))

    clear(
        monkeypatch,
        snapshot(()),
        ["clear"],
        shapes=[marker],
        push_error=KiCadConnectionError("timed out"),
    )

    assert any("it may have landed" in m for m in log)
    assert not any(UNKNOWN_PUSH_REFILL_MESSAGE in m for m in log)


def test_clear_nets_without_vias_is_a_usage_error(monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", ["kistitch", "clear", "--nets", "GND"])

    with pytest.raises(SystemExit) as exc:
        cli.parse_args()

    assert exc.value.code == 2
    assert "--nets requires --vias" in capsys.readouterr().err


def test_clear_vias_warns_about_nets_without_a_zone(monkeypatch, log):
    clear(
        monkeypatch,
        snapshot(TWO_GND_ONE_POWER),
        ["clear", "--vias", "--nets", "GND", "GDN"],
    )

    assert any("No copper zone on net GDN" in m for m in log)
    assert not any("No copper zone on net GND" in m for m in log)


@pytest.mark.parametrize("nets", [[], ["--nets", "GND"]], ids=["all", "selected"])
def test_clear_vias_warns_about_unfilled_zones(monkeypatch, log, nets):
    unfilled = Zone(
        net="GND", layers=TWO_LAYERS, priority=0, outline=GND_AREA, fills={}
    )
    snap = snapshot(TWO_GND_ONE_POWER, zones=(unfilled, ZONES[1]))

    clear(monkeypatch, snap, ["clear", "--vias", *nets])

    assert any("1 zone of GND has no fill after the refill" in m for m in log)
    assert not any("press B" in m for m in log)


def test_clear_vias_without_refills_asks_for_a_refill_of_unfilled_zones(
    monkeypatch, log
):
    unfilled = Zone(
        net="GND", layers=TWO_LAYERS, priority=0, outline=GND_AREA, fills={}
    )
    snap = snapshot(TWO_GND_ONE_POWER, zones=(unfilled, ZONES[1]))

    clear(monkeypatch, snap, ["--no-refill", "clear", "--vias"])

    assert any(
        "1 zone of GND has no fill" in m and "press B in KiCad" in m for m in log
    )


def test_clear_vias_ignores_unfilled_zones_of_other_nets(monkeypatch, log):
    unfilled = Zone(
        net="GND", layers=TWO_LAYERS, priority=0, outline=GND_AREA, fills={}
    )
    snap = snapshot(TWO_GND_ONE_POWER, zones=(unfilled, ZONES[1]))

    clear(monkeypatch, snap, ["clear", "--vias", "--nets", "+3.3V"])

    assert not any("has no fill" in m for m in log)


def test_clear_vias_nets_limit_the_removal(monkeypatch):
    board = clear(
        monkeypatch, snapshot(TWO_GND_ONE_POWER), ["clear", "--vias", "--nets", "GND"]
    )

    assert ("remove_items", [v.id for v in TWO_GND_ONE_POWER[:2]]) in board.calls


def test_clear_vias_dry_run_removes_nothing_and_reports_per_net(monkeypatch, log):
    board = clear(monkeypatch, snapshot(TWO_GND_ONE_POWER), ["-n", "clear", "--vias"])

    assert board.calls == ["snapshot", "snapshot"]
    assert sum(DRY_RUN_REFILL_MESSAGE in m for m in log) == 1
    assert any("Would remove stitching vias: 2 on GND, 1 on +3.3V" in m for m in log)
    assert any(
        "Dry run: would remove 0 shapes" in m and "3 stitching vias" in m for m in log
    )


def test_clear_dry_run_leaves_the_markers(monkeypatch, log):
    marker = eco2_segment((1, 1), (2, 2))

    board = clear(monkeypatch, snapshot(()), ["-n", "clear"], shapes=[marker])

    assert board.calls == []
    assert any("Dry run: would remove 1 shapes on User.Eco2" in m for m in log)


def test_clear_without_vias_leaves_vias_and_zones_alone(monkeypatch, log):
    board = clear(monkeypatch, snapshot(TWO_GND_ONE_POWER), ["clear"])

    assert board.calls == []
    assert any("Nothing to clear" in m for m in log)


def test_clear_vias_without_refills_only_removes(monkeypatch, log):
    board = clear(
        monkeypatch, snapshot(TWO_GND_ONE_POWER), ["--no-refill", "clear", "--vias"]
    )

    assert board.calls == [
        "snapshot",
        "snapshot",
        "begin_commit",
        ("remove_items", [v.id for v in TWO_GND_ONE_POWER]),
        "push_commit",
    ]
    assert len([m for m in log if REFILLS_OFF_MESSAGE in m]) == 1
    assert not [m for m in log if "refill not confirmed" in m]


def test_clear_vias_dry_run_without_refills_does_not_refill(monkeypatch, log):
    board = clear(
        monkeypatch,
        snapshot(TWO_GND_ONE_POWER),
        ["--no-refill", "-n", "clear", "--vias"],
    )

    assert "refill_zones" not in board.calls
    assert len([m for m in log if REFILLS_OFF_MESSAGE in m]) == 1


def test_clear_vias_warns_and_goes_on_when_the_first_refill_is_unconfirmed(
    monkeypatch, log
):
    monkeypatch.setattr(commit, "refill_tolerant", lambda kicad, board, **_: False)

    board = clear(monkeypatch, snapshot(TWO_GND_ONE_POWER), ["clear", "--vias"])

    assert any("Zone refill not confirmed; fills may be stale" in m for m in log)
    assert "push_commit" in board.calls


def test_clear_without_vias_does_not_mention_refills(monkeypatch, log):
    marker = eco2_segment((1, 1), (2, 2))

    board = clear(monkeypatch, snapshot(()), ["--no-refill", "clear"], shapes=[marker])

    assert "push_commit" in board.calls
    assert not [m for m in log if REFILLS_OFF_MESSAGE in m]


# ---- removal as a library ---------------------------------------------------------


def library_board(monkeypatch, *snaps):
    """A board whose successive reads give `snaps`; the last one repeats."""
    board = ViaBoard([kipy_via(v.id) for v in snaps[0].vias])
    reads = list(snaps)

    def from_board(b):
        b.calls.append("snapshot")
        return reads.pop(0) if len(reads) > 1 else reads[0]

    monkeypatch.setattr(clearvias.Snapshot, "from_board", staticmethod(from_board))
    return board, FakeKiCad(board)


def removed_ids(board):
    return [ids for c in board.calls if c[0] == "remove_items" for ids in c[1]]


def test_counting_reports_per_net_vias_and_unfilled_zones_and_changes_nothing(
    monkeypatch,
):
    unfilled = Zone(
        net="GND", layers=TWO_LAYERS, priority=0, outline=GND_AREA, fills={}
    )
    snap = snapshot(TWO_GND_ONE_POWER, zones=(*ZONES, unfilled))
    board, kicad = library_board(monkeypatch, snap)

    found = clearvias.find_removable_vias(kicad, board)  # type: ignore[arg-type]

    assert found.counts == {"GND": 2, "+3.3V": 1}
    assert found.unfilled_zones == {"GND": 1}
    assert found.total == 3
    assert board.calls == ["refill_zones", "snapshot"]


def test_counting_in_a_dry_run_uses_the_fills_as_they_are(monkeypatch, log):
    board, kicad = library_board(monkeypatch, snapshot(TWO_GND_ONE_POWER))

    found = clearvias.find_removable_vias(kicad, board, dry_run=True)  # type: ignore[arg-type]

    assert found.total == 3
    assert board.calls == ["snapshot"]
    assert sum(DRY_RUN_REFILL_MESSAGE in m for m in log) == 1


def test_removal_removes_exactly_the_counted_vias(monkeypatch):
    board, kicad = library_board(monkeypatch, snapshot(TWO_GND_ONE_POWER))
    found = clearvias.find_removable_vias(kicad, board)  # type: ignore[arg-type]

    cleared = clear_command.clear(kicad, board, DEFAULT_OVERLAY_LAYERS, found)  # type: ignore[arg-type]

    assert cleared == clear_command.Cleared(
        vias=3, commit=CommitOutcome.LANDED, refilled=True
    )
    assert sorted(removed_ids(board)) == sorted(v.id for v in TWO_GND_ONE_POWER)
    assert board.calls[-1] == "refill_zones"


def test_removal_reports_an_unconfirmed_refill(monkeypatch):
    board, kicad = library_board(monkeypatch, snapshot(TWO_GND_ONE_POWER))
    found = clearvias.find_removable_vias(kicad, board)  # type: ignore[arg-type]
    monkeypatch.setattr(commit, "refill_tolerant", lambda kicad, board: False)

    cleared = clear_command.clear(kicad, board, DEFAULT_OVERLAY_LAYERS, found)  # type: ignore[arg-type]

    assert cleared == clear_command.Cleared(vias=3, commit=CommitOutcome.LANDED)


def test_removal_without_refills_reports_none(monkeypatch):
    board, kicad = library_board(monkeypatch, snapshot(TWO_GND_ONE_POWER))
    found = clearvias.find_removable_vias(kicad, board, refill=False)  # type: ignore[arg-type]

    cleared = clear_command.clear(
        kicad,  # type: ignore[arg-type]
        board,  # type: ignore[arg-type]
        DEFAULT_OVERLAY_LAYERS,
        found,
        refill=False,
    )

    assert cleared == clear_command.Cleared(vias=3, commit=CommitOutcome.LANDED)


def test_removal_limited_to_one_net_leaves_the_other_nets_vias(monkeypatch):
    board, kicad = library_board(monkeypatch, snapshot(TWO_GND_ONE_POWER))
    found = clearvias.find_removable_vias(kicad, board, ["GND"])  # type: ignore[arg-type]

    cleared = clear_command.clear(kicad, board, DEFAULT_OVERLAY_LAYERS, found)  # type: ignore[arg-type]

    assert found.counts == {"GND": 2}
    assert cleared.vias == 2
    assert removed_ids(board) == [v.id for v in TWO_GND_ONE_POWER[:2]]


def test_counted_via_tied_down_before_removal_stays(monkeypatch):
    tied = TWO_GND_ONE_POWER[0]
    track = Track("t", "GND", "F.Cu", 0.2, LineString([(1, 5), tied.position]))
    board, kicad = library_board(
        monkeypatch,
        snapshot(TWO_GND_ONE_POWER),
        snapshot(TWO_GND_ONE_POWER, tracks=[track]),
    )
    found = clearvias.find_removable_vias(kicad, board)  # type: ignore[arg-type]

    cleared = clear_command.clear(kicad, board, DEFAULT_OVERLAY_LAYERS, found)  # type: ignore[arg-type]

    assert cleared.vias == 2
    assert tied.id not in removed_ids(board)


def test_via_added_after_counting_is_not_removed(monkeypatch):
    late = via("GND", 12, 12)
    board, kicad = library_board(
        monkeypatch,
        snapshot(TWO_GND_ONE_POWER),
        snapshot([*TWO_GND_ONE_POWER, late]),
    )
    board.vias.append(kipy_via(late.id))
    found = clearvias.find_removable_vias(kicad, board)  # type: ignore[arg-type]

    cleared = clear_command.clear(kicad, board, DEFAULT_OVERLAY_LAYERS, found)  # type: ignore[arg-type]

    assert cleared.vias == 3
    assert late.id not in removed_ids(board)


def test_removal_whose_push_loses_the_connection_reports_an_unknown_outcome(
    monkeypatch,
):
    board, kicad = library_board(monkeypatch, snapshot(TWO_GND_ONE_POWER))
    board.push_error = KiCadConnectionError("timed out")
    found = clearvias.find_removable_vias(kicad, board)  # type: ignore[arg-type]

    cleared = clear_command.clear(kicad, board, DEFAULT_OVERLAY_LAYERS, found)  # type: ignore[arg-type]

    # Like a placement, only a removal known to have landed counts.
    assert cleared == clear_command.Cleared(vias=0, commit=CommitOutcome.UNKNOWN)


def test_dry_run_removal_reports_nothing_removed(monkeypatch):
    board, kicad = library_board(monkeypatch, snapshot(TWO_GND_ONE_POWER))
    found = clearvias.find_removable_vias(kicad, board)  # type: ignore[arg-type]

    cleared = clear_command.clear(
        kicad,  # type: ignore[arg-type]
        board,  # type: ignore[arg-type]
        DEFAULT_OVERLAY_LAYERS,
        found,
        dry_run=True,
    )

    assert cleared == clear_command.Cleared(vias=0, commit=CommitOutcome.NOTHING)
    assert found.total == 3
    assert board.calls == ["refill_zones", "snapshot", "snapshot"]


def test_nothing_to_clear_reports_nothing(monkeypatch):
    board, kicad = library_board(monkeypatch, snapshot(()))
    found = clearvias.find_removable_vias(kicad, board)  # type: ignore[arg-type]

    cleared = clear_command.clear(kicad, board, DEFAULT_OVERLAY_LAYERS, found)  # type: ignore[arg-type]

    assert found == RemovableVias(
        nets=None, counts={}, unfilled_zones={}, ids=frozenset()
    )
    assert cleared == clear_command.Cleared(vias=0, commit=CommitOutcome.NOTHING)


def test_removal_reports_reading_committing_and_the_refill(monkeypatch, recorder):
    board, kicad = library_board(monkeypatch, snapshot(TWO_GND_ONE_POWER))
    found = clearvias.find_removable_vias(kicad, board)  # type: ignore[arg-type]
    rec = recorder(board.calls)

    clear_command.clear(
        kicad, board, DEFAULT_OVERLAY_LAYERS, found, progress=rec.progress
    )  # type: ignore[arg-type]

    assert [s for s, _ in rec.stages()] == [Stage.READ, Stage.COMMIT, Stage.REFILL]
    committing = board.calls.index((Stage.COMMIT, None))
    assert board.calls[committing - 1] == "check"
    assert "check" not in board.calls[committing:]
    assert board.calls.index("begin_commit") > committing


def test_removal_without_refills_reports_no_refill(monkeypatch, recorder):
    board, kicad = library_board(monkeypatch, snapshot(TWO_GND_ONE_POWER))
    found = clearvias.find_removable_vias(kicad, board, refill=False)  # type: ignore[arg-type]
    rec = recorder()

    clear_command.clear(
        kicad,  # type: ignore[arg-type]
        board,  # type: ignore[arg-type]
        DEFAULT_OVERLAY_LAYERS,
        found,
        refill=False,
        progress=rec.progress,
    )

    assert [s for s, _ in rec.stages()] == [Stage.READ, Stage.COMMIT]


def test_removal_stopped_before_its_commit_removes_nothing(monkeypatch, recorder):
    board, kicad = library_board(monkeypatch, snapshot(TWO_GND_ONE_POWER))
    found = clearvias.find_removable_vias(kicad, board)  # type: ignore[arg-type]
    before = list(board.calls)
    rec = recorder(stop_at=Stage.READ)

    with pytest.raises(Cancelled):
        clear_command.clear(
            kicad, board, DEFAULT_OVERLAY_LAYERS, found, progress=rec.progress
        )  # type: ignore[arg-type]

    assert board.calls == [*before, "snapshot"]
    assert removed_ids(board) == []


def test_removal_stopped_once_committing_still_removes_and_refills(
    monkeypatch, recorder
):
    board, kicad = library_board(monkeypatch, snapshot(TWO_GND_ONE_POWER))
    found = clearvias.find_removable_vias(kicad, board)  # type: ignore[arg-type]
    rec = recorder(stop_at=Stage.COMMIT)

    cleared = clear_command.clear(
        kicad,  # type: ignore[arg-type]
        board,  # type: ignore[arg-type]
        DEFAULT_OVERLAY_LAYERS,
        found,
        progress=rec.progress,
    )

    assert cleared == clear_command.Cleared(
        vias=3, commit=CommitOutcome.LANDED, refilled=True
    )
    assert board.calls[-1] == "refill_zones"
