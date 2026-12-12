"""scripts/node_ids.py and scripts/sanitize_capture.py, on made-up data only.

The "real" IDs here are placeholders (`AAA111` and the like) and the made-up ones are `FA0001`
upwards, as in the repo. Every table is written to a temporary folder: nothing here reads the real
`local/node-ids.json`.
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parent.parent / "scripts"
sys.path.insert(0, str(SCRIPTS))

import node_ids
import sanitize_capture
from node_ids import NodeTableError

TABLE = {"AAA111": "FA0001", "BBB222": "FA0002"}
PLACEHOLDERS = ("AAA111", "BBB222", "CCC333", "DDD444")


def _write_table(root: Path, mapping: dict[str, str] | None = None) -> Path:
    path = root / node_ids.TABLE
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"real_to_fake": mapping or TABLE}), encoding="utf-8")
    return path


def _no_placeholder_in(text: str) -> bool:
    """True when none of the "real" IDs appears in `text`, plain or dotted, in any case."""
    flat = text.replace(".", "").upper()
    return not any(real in flat for real in PLACEHOLDERS)


# -- node_ids: made-up IDs to real ones, for the probes ------------------------------------------


def test_this_checkouts_table_answers(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(node_ids, "_git_common_dir", lambda root: None)
    _write_table(tmp_path)
    assert node_ids.real_ids(["FA0001", "fa.00.02"], root=tmp_path) == {
        "FA0001": "AAA111",
        "fa.00.02": "BBB222",
    }


@pytest.mark.parametrize("relative", [False, True])
def test_a_worktree_uses_the_main_checkouts_table(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, relative: bool
) -> None:
    main, worktree = tmp_path / "main", tmp_path / "worktree"
    (main / ".git").mkdir(parents=True)
    worktree.mkdir()
    _write_table(main)
    common = "../main/.git" if relative else str(main / ".git")
    monkeypatch.setattr(node_ids, "_git_common_dir", lambda root: common)
    assert node_ids.real_ids(["FA0002"], root=worktree) == {"FA0002": "BBB222"}


def test_without_the_table_nothing_is_sent(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(node_ids, "_git_common_dir", lambda root: None)
    with pytest.raises(NodeTableError, match=r"local/node-ids\.json.*nothing was sent"):
        node_ids.real_ids(["FA0001"], root=tmp_path)


def test_an_id_the_table_lacks_stops_the_probe(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(node_ids, "_git_common_dir", lambda root: None)
    _write_table(tmp_path)
    with pytest.raises(NodeTableError) as raised:
        node_ids.real_ids(["FA0001", "FA0009"], root=tmp_path)
    message = str(raised.value)
    assert "FA0009" in message and "nothing was sent" in message
    assert _no_placeholder_in(message), "an error message named a real ID"


@pytest.mark.parametrize(
    "mapping",
    [
        {"AAA111": "FA0001", "BBB222": "FA0001"},  # two nodes, one made-up ID
        {"AAA111": "CCC333"},  # a made-up ID that doesn't look made up
        {"FA0002": "FA0001", "BBB222": "FA0002"},  # a real ID that is also a made-up one
    ],
)
def test_a_table_that_could_cross_two_motors_is_refused(
    tmp_path: Path, mapping: dict[str, str]
) -> None:
    with pytest.raises(NodeTableError):
        node_ids.load_table(_write_table(tmp_path, mapping))


def test_every_probe_that_names_a_node_resolves_it_first() -> None:
    """A probe that sends a made-up ID to the bus addresses nothing, or the wrong motor."""
    for probe in sorted(SCRIPTS.glob("probe_*.py")):
        text = probe.read_text(encoding="utf-8")
        if re.search(r'"FA[0-9A-F]{4}"', text):
            assert "real_ids(" in text, f"{probe.name} names a node but never calls real_ids"


# -- sanitize_capture: real IDs to made-up ones, for fixtures -----------------------------------


def test_every_form_of_a_known_id_is_swapped_in_its_own_form() -> None:
    text, new, count = sanitize_capture.sanitize(
        "AAA111 aaa111 AA.A1.11 aa.a1.11 BbB222 bbb222_cover", TABLE
    )
    assert text == "FA0001 fa0001 FA.00.01 fa.00.01 FA0002 fa0002_cover"
    assert new == {}
    assert count == 6


def test_an_id_inside_a_longer_run_is_left_alone() -> None:
    text, _, count = sanitize_capture.sanitize("AAA1110 xAAA111 AAA111x", TABLE)
    assert text == "AAA1110 xAAA111 AAA111x"
    assert count == 0


def test_a_node_the_table_lacks_gets_the_next_free_id() -> None:
    capture = json.dumps(
        {
            "nodes": [
                {"node_id": "AAA111", "groups": ["010105"]},
                {"node_id": "ccc333", "groups": ["010105"]},
            ],
            "members": ["CCC333", "AAA111"],
            "reply": {"DEVICE": {"NODE": "CC.C3.33"}},
            "sent": '{"params":[{"targetID":"DDD444"}]}',
        }
    )
    text, new, _ = sanitize_capture.sanitize(capture, TABLE)
    assert new == {"CCC333": "FA0003", "DDD444": "FA0004"}
    assert _no_placeholder_in(text)
    data = json.loads(text)
    assert [n["node_id"] for n in data["nodes"]] == ["FA0001", "fa0003"]
    assert data["members"] == ["FA0003", "FA0001"]
    assert data["reply"]["DEVICE"]["NODE"] == "FA.00.03"
    # Group IDs are not node IDs.
    assert data["nodes"][1]["groups"] == ["010105"]


def test_hex_that_names_no_node_is_left_alone() -> None:
    other = "12" + "3456"  # built here, so the repo-wide scan finds no stray 6-hex in this file
    capture = f'{{"started": "{other}", "groups": ["010105"], "id": "{other}"}}'
    text, new, count = sanitize_capture.sanitize(capture, TABLE)
    assert (text, new, count) == (capture, {}, 0)


def test_sanitising_twice_changes_nothing() -> None:
    once, new, _ = sanitize_capture.sanitize('{"node_id": "CCC333"} AAA111', TABLE)
    twice, again, count = sanitize_capture.sanitize(once, {**TABLE, **new})
    assert (twice, again, count) == (once, {}, 0)


def test_run_writes_the_copy_records_new_nodes_and_prints_no_real_id(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    table = _write_table(tmp_path)
    capture = tmp_path / "local" / "capture.json"
    capture.write_bytes(b'{"node_id": "AAA111"},\r\n{"node_id": "CCC333"}\r\n')
    output = tmp_path / "fixtures" / "inventory.json"

    assert sanitize_capture.run(capture, output, table) == 0

    # Line endings and everything but the IDs come through unchanged.
    assert output.read_bytes() == b'{"node_id": "FA0001"},\r\n{"node_id": "FA0003"}\r\n'
    recorded = json.loads(table.read_text(encoding="utf-8"))["real_to_fake"]
    assert recorded == {**TABLE, "CCC333": "FA0003"}
    printed = capsys.readouterr()
    assert "FA0003" in printed.out
    assert _no_placeholder_in(printed.out + printed.err), "run() printed a real ID"

    # A second pass finds nothing new and leaves the table as it was.
    before = table.read_bytes()
    sanitize_capture.run(output, output, table)
    assert table.read_bytes() == before


def test_without_the_table_nothing_is_written(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(sanitize_capture, "find_local_file", lambda name: None)
    capture = tmp_path / "capture.json"
    capture.write_text('{"node_id": "AAA111"}', encoding="utf-8")
    output = tmp_path / "out.json"
    with pytest.raises(NodeTableError, match="Nothing was written"):
        sanitize_capture.main([str(capture), str(output)])
    assert not output.exists()
