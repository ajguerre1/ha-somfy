"""scripts/node_ids.py and scripts/sanitize_capture.py, on made-up data only.

The "real" IDs here are placeholders (`AAA111` and the like) and the made-up ones are `FA0001`
upwards, as in the repo. Every table is written to a temporary folder or passed in: nothing here
reads the real `local/node-ids.json`.
"""

from __future__ import annotations

import ast
import io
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
        {"FA00F0": "FA0001"},  # a real ID in the made-up range: the made-up ID test would pass it
        {"010110": "FA0001"},  # a real ID in the group range: likewise
        {"AAA111": "FA" + "0100"},  # a made-up ID past FA00FF, which that test would flag
        {"AAA11": "FA0001"},  # a real ID that isn't six hex digits
    ],
)
def test_a_table_that_could_cross_two_motors_is_refused(
    tmp_path: Path, mapping: dict[str, str]
) -> None:
    with pytest.raises(NodeTableError) as raised:
        node_ids.load_table(_write_table(tmp_path, mapping))
    assert not any(real.upper() in str(raised.value) for real in mapping), "it named a real ID"


def test_every_probe_that_names_a_node_resolves_it_first() -> None:
    """A probe that sends a made-up ID to the bus addresses nothing, or the wrong motor."""
    for probe in sorted(SCRIPTS.glob("probe_*.py")):
        text = probe.read_text(encoding="utf-8")
        if re.search(r'"FA[0-9A-F]{4}"', text):
            assert "real_ids(" in text, f"{probe.name} names a node but never calls real_ids"


#: Scripts that never reach the gateway, so print no node ID: they may run unmasked.
UNMASKED = {
    "make_brand_assets.py": "draws the brand images from assets/",
    "sanitize_capture.py": "prints counts and made-up IDs only (tested below)",
    "site_data.py": "prints commit SHAs and counts only (tests/test_no_site_data.py)",
}


def _main_block(script: Path) -> ast.If | None:
    """The script's top-level `if __name__ == "__main__":`, if it has one."""
    for node in ast.parse(script.read_text(encoding="utf-8")).body:
        if isinstance(node, ast.If) and "__main__" in ast.unparse(node.test):
            return node
    return None


def _runs_masked(block: ast.If) -> bool:
    """True when the block is one `with masked_console():` holding everything it runs."""
    if len(block.body) != 1 or not isinstance(block.body[0], ast.With):
        return False
    call = block.body[0].items[0].context_expr
    return isinstance(call, ast.Call) and ast.unparse(call.func) == "masked_console"


def test_every_script_that_reaches_the_gateway_masks_what_it_prints() -> None:
    """Probe output lands in a terminal and a session's transcript; real IDs must not.

    Every script in scripts/ with a `__main__` runs under masked_console(), unless it is listed
    above with the reason it never prints a node ID.
    """
    blocks = {s.name: _main_block(s) for s in sorted(SCRIPTS.glob("*.py"))}
    scripts = {name: block for name, block in blocks.items() if block is not None}
    assert len(scripts) > 10
    assert set(UNMASKED) <= set(scripts), "UNMASKED names a script that isn't one"
    unmasked = [n for n, block in scripts.items() if n not in UNMASKED and not _runs_masked(block)]
    assert not unmasked, f"these print without node_ids.masked_console(): {unmasked}"


# -- node_ids.mask and masked_console: real IDs back to made-up ones, for the screen -------------


def test_mask_swaps_every_form_of_a_known_id_and_prints_nothing(
    capsys: pytest.CaptureFixture[str],
) -> None:
    text = node_ids.mask("AAA111 aa.a1.11 Bbb222 node_bbb222 AAA1110 010105", dict(TABLE))
    assert text == "FA0001 fa.00.01 FA0002 node_fa0002 AAA1110 010105"
    assert capsys.readouterr() == ("", "")


def test_mask_takes_objects_as_json_or_str() -> None:
    table = dict(TABLE)
    reply = {"result": {"name": "RoomA SH"}, "params": [{"targetID": "AAA111"}], "id": 7}
    assert json.loads(node_ids.mask(reply, table))["params"] == [{"targetID": "FA0001"}]
    assert node_ids.mask(["AAA111", "BB.B2.22"], table) == '["FA0001", "FA.00.02"]'
    assert node_ids.mask(b"raw AAA111", table) == "raw FA0001"
    assert node_ids.mask(RuntimeError("no reply from AAA111"), table) == "no reply from FA0001"


def test_mask_hides_a_node_the_table_lacks_where_the_text_names_a_node() -> None:
    """A ping's `result` lists every node, including one added since the table was made."""
    table = dict(TABLE)
    ping = '{ "result" : [ "AAA111","CCC333"],"id":1001}'
    assert node_ids.mask(ping, table) == '{ "result" : [ "FA0001","FA0003"],"id":1001}'
    # The new node keeps its made-up ID for the rest of the run; the file is never written.
    assert table["CCC333"] == "FA0003"
    assert node_ids.mask("later: CCC333 and cc.c3.33", table) == "later: FA0003 and fa.00.03"
    # A group list is no node list.
    groups = '{"result":["010105","010109"],"id":1108}'
    assert node_ids.mask(groups, table) == groups


def test_mask_without_the_table_refuses(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(node_ids, "find_local_file", lambda name, root=None: None)
    node_ids.console_table.cache_clear()
    try:
        with pytest.raises(NodeTableError, match="nothing was sent"):
            node_ids.mask("AAA111")
    finally:
        node_ids.console_table.cache_clear()


def _masked_run(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, body) -> tuple[str, str]:
    """Run `body` under masked_console() with a placeholder table; what reached the real streams."""
    monkeypatch.setattr(node_ids, "_git_common_dir", lambda root: None)
    _write_table(tmp_path)
    out, err = io.StringIO(), io.StringIO()
    monkeypatch.setattr(sys, "stdout", out)
    monkeypatch.setattr(sys, "stderr", err)
    node_ids.console_table.cache_clear()
    try:
        with node_ids.masked_console(tmp_path):
            body()
    finally:
        node_ids.console_table.cache_clear()
        assert sys.stdout is out and sys.stderr is err, "the streams weren't put back"
    return out.getvalue(), err.getvalue()


def test_the_masked_console_masks_stdout_and_stderr(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def probe() -> None:
        print("target AAA111", '{"params":[{"targetID":"BBB222"}]}')
        print("refused", "bb.b2.22", file=sys.stderr)
        sys.stdout.write("an ID split across writes: AA")
        sys.stdout.write("A111\n")
        print("no newline yet: AAA111", end="", flush=True)

    out, err = _masked_run(tmp_path, monkeypatch, probe)
    assert out == (
        'target FA0001 {"params":[{"targetID":"FA0002"}]}\n'
        "an ID split across writes: FA0001\n"
        "no newline yet: FA0001"
    )
    assert err == "refused fa.00.02\n"


def test_an_exception_in_a_masked_probe_is_printed_masked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def probe() -> None:
        raise RuntimeError("no reply from AAA111")

    with pytest.raises(SystemExit) as raised:
        _masked_run(tmp_path, monkeypatch, probe)
    assert raised.value.code == 1
    err = sys.stderr.getvalue()
    assert "RuntimeError: no reply from FA0001" in err
    assert _no_placeholder_in(err)


def test_the_masked_console_keeps_a_probes_exit_status(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def probe() -> None:
        raise SystemExit(3)

    with pytest.raises(SystemExit) as raised:
        _masked_run(tmp_path, monkeypatch, probe)
    assert raised.value.code == 3


def test_without_the_table_a_masked_probe_never_starts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(node_ids, "_git_common_dir", lambda root: None)
    ran = []
    node_ids.console_table.cache_clear()
    try:
        with (
            pytest.raises(NodeTableError, match="nothing was sent"),
            node_ids.masked_console(tmp_path),
        ):
            ran.append(True)
    finally:
        node_ids.console_table.cache_clear()
    assert ran == []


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


def test_a_pings_result_list_names_nodes_and_a_group_list_does_not() -> None:
    capture = json.dumps(
        {
            "notifications": ['{ "result" : [ "AAA111","CCC333"],"id":1001}'],
            "groups": '{"result":["010105","01010A"],"id":1047}',
            "printed": "{'result': ['DDD444'], 'id': 1002}",
        }
    )
    text, new, _ = sanitize_capture.sanitize(capture, TABLE)
    assert new == {"CCC333": "FA0003", "DDD444": "FA0004"}
    assert _no_placeholder_in(text)
    assert '"010105' in text and '"01010A' in text


def test_the_made_up_ids_run_out_at_fa00ff() -> None:
    full = {f"{n:06X}": f"FA{n:04X}" for n in range(1, 256)}
    with pytest.raises(NodeTableError, match="FA00FF"):
        sanitize_capture.sanitize('{"node_id": "CCC333"}', full)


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
