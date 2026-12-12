"""Every node ID in this public repo is a made-up one, and CI can tell without a denylist.

A real SDN node ID is a motor's address on the bus of an occupied home. The repo uses made-up ones
instead, `FA0001` upwards, plus obvious placeholders in tests (`AAAAAA`, `AAA111`). The real ones
live only in the gitignored `local/`; `tests/test_no_site_data.py` checks for them by name, but only
where that denylist exists, which CI is not.

This check needs nothing local. Every 6-hex token in every file git tracks, or is about to, plain
(`FA0025`) or dotted (`FA.00.25`), must be a made-up ID (`FA0001` to `FA00FF`), a placeholder, a
group ID (`010100` to `01011F`: `0101` and the group's index, and this bus has 25; groups are not
nodes) or one of the few non-IDs listed below with their reason. A pasted real ID is a 6-hex token
that is none of those, so it fails here. Every file is read, whatever its encoding: a UTF-16 or
cp1252 file is decoded, never skipped. A finding names the file and line, not the token, which may
be a real ID; `.githooks/pre-push` runs this file on Alvaro's machine too.

The ranges are narrow on purpose, since a real ID inside one would pass. `node_ids.load_table`
refuses a table with a real ID in the made-up or group range, and where the table is here, the last
test checks every allowlist against it.
"""

from __future__ import annotations

import json
import re
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import node_ids
import site_data

MADE_UP = re.compile(r"^FA00[0-9A-F]{2}$")
#: AAAAAA, or AAA111: a letter six times, or three times and then a digit three times.
PLACEHOLDER = re.compile(r"^(?:([A-F])\1{5}|([A-F])\2{2}([1-9])\3{2})$")
GROUP = re.compile(r"^0101[01][0-9A-F]$")

#: 6-hex tokens that aren't node IDs at all. Each one is argued for here: widening the patterns to
#: make a failure go away is how a real ID would get through.
NOT_NODE_IDS: dict[str, str] = {
    "02.03.11": "the gateway's firmware version, FW 02.03.11",
    "493541": "the microseconds of the inventory fixture's start time",
    "999999": "an invalid group ID that test_models.py expects to be refused",
}

_PLAIN = r"[0-9A-Fa-f]{6}"
_DOTTED = r"[0-9A-Fa-f]{2}\.[0-9A-Fa-f]{2}\.[0-9A-Fa-f]{2}"
#: A dotted token mustn't be the tail or head of a longer dotted run, such as a version number.
_TOKEN = re.compile(
    rf"(?<![0-9A-Za-z.]){_DOTTED}(?![0-9A-Za-z]|\.[0-9A-Za-z])"
    rf"|(?<![0-9A-Za-z]){_PLAIN}(?![0-9A-Za-z])"
)


def _git(*args: str) -> list[str]:
    result = subprocess.run(["git", *args], cwd=ROOT, capture_output=True, text=True, check=True)
    return [line for line in result.stdout.splitlines() if line]


def _texts() -> list[tuple[str, str]]:
    """(path, text) for every tracked or about-to-be-tracked file, whatever its encoding.

    `site_data.decode` reads a byte-order mark (UTF-16 LE or BE, UTF-8), else UTF-8 with
    replacement, and takes NULs out, so UTF-16 without a mark reads as plain ASCII too.
    """
    out = []
    paths = [*_git("ls-files"), *_git("ls-files", "--others", "--exclude-standard")]
    for name in dict.fromkeys(paths):
        path = ROOT / name
        if path.is_file():
            out.append((name, site_data.decode(path.read_bytes())))
    return out


def _suspect_matches(text: str) -> list[re.Match[str]]:
    """The 6-hex tokens in `text` that could be a real node ID."""
    found = []
    for match in _TOKEN.finditer(text):
        token = match.group(0).upper()
        node = token.replace(".", "")
        if token in NOT_NODE_IDS or GROUP.match(token):
            continue
        if MADE_UP.match(node) or PLACEHOLDER.match(node):
            continue
        found.append(match)
    return found


def _suspects(text: str) -> list[str]:
    return [match.group(0).upper() for match in _suspect_matches(text)]


def _where(name: str, text: str) -> list[str]:
    """`path:line` for each suspect in `text`: never the token, which may be a real ID."""
    return [f"{name}:{text.count(chr(10), 0, m.start()) + 1}" for m in _suspect_matches(text)]


def test_the_fixture_inventory_names_only_made_up_nodes() -> None:
    inventory = json.loads((ROOT / "tests" / "fixtures" / "bus_inventory.json").read_text("utf-8"))
    ids = [node["node_id"] for node in inventory["nodes"]]
    assert len(ids) == inventory["node_count"] == len(set(ids))
    assert [i for i in ids if not MADE_UP.match(i)] == []
    groups = {g for node in inventory["nodes"] for g in node["groups"]}
    assert groups and all(GROUP.match(g.upper()) for g in groups)


def test_the_wire_samples_name_only_made_up_nodes_and_known_groups() -> None:
    samples = (ROOT / "tests" / "fixtures" / "wire_samples.json").read_text(encoding="utf-8")
    tokens = [m.group(0).upper() for m in _TOKEN.finditer(samples)]
    nodes = [t.replace(".", "") for t in tokens if t not in NOT_NODE_IDS]
    assert nodes and all(MADE_UP.match(n) or GROUP.match(n) for n in nodes)


def test_every_node_id_in_the_repo_is_made_up_or_a_placeholder() -> None:
    texts = _texts()
    assert len(texts) > 20, "git ls-files returned suspiciously little"
    found = [where for name, text in texts for where in _where(name, text)]
    assert not found, (
        "a 6-hex token that is no made-up ID, placeholder or group, at the lines below (the token "
        "isn't printed: it may be a real node ID). If it is one, swap it with "
        "scripts/sanitize_capture.py; if it is no node ID, add it to NOT_NODE_IDS with the "
        "reason.\n" + "\n".join(found)
    )


def test_the_scan_catches_a_real_looking_id() -> None:
    """The disarmed control. The suspect is built at run time, so this file holds none."""
    suspect = "0A1B" + "2C"
    dotted = ".".join(suspect[i : i + 2] for i in range(0, 6, 2))
    text = f"node {suspect}, web {dotted.lower()}, cover.somfy_{suspect.lower()}"
    assert _suspects(text) == [suspect, dotted, suspect]


def test_what_the_scan_lets_through() -> None:
    allowed = "FA0025 fa.00.25 FA.00.29 FA00FF AAAAAA AAA111 BBB222 010114 01010a 01011F 02.03.11"
    assert _suspects(allowed) == []
    # Not a 6-hex token at all: longer runs, and a version or address with more parts.
    assert _suspects("sha 9991e0b2903da4c8 ip 10.0.0.1 v2026.12.1 1.02.03.11") == []


def test_the_ranges_are_no_wider_than_the_made_up_ids_need() -> None:
    """Built at run time, so this file holds none: each is just past an allowed range."""
    past = ["FA" + "0100", "FA" + "1234", "0101" + "20", "0101" + "FF"]
    assert _suspects(" ".join(past)) == past


def test_a_finding_names_the_line_not_the_token() -> None:
    suspect = "0A1B" + "2C"
    found = _where("docs/x.md", f"first line\nsecond {suspect}\n")
    assert found == ["docs/x.md:2"]
    assert suspect not in found[0]


@pytest.mark.parametrize("encoding", ["utf-16", "utf-16-le", "utf-16-be", "cp1252", "utf-8-sig"])
def test_a_file_in_another_encoding_is_read(tmp_path: Path, encoding: str) -> None:
    """UTF-16 (with or without a mark) and cp1252 files are scanned too, not skipped."""
    suspect = "0A1B" + "2C"
    path = tmp_path / "export.txt"
    path.write_bytes(f"Café, node {suspect}, déjà vu\r\n".encode(encoding))
    assert _suspects(site_data.decode(path.read_bytes())) == [suspect]


def test_no_real_id_falls_inside_an_allowlist() -> None:
    """Where the real table is here, no real ID is a token this file would let through.

    node_ids.load_table refuses one in the made-up or group range; this checks the placeholders and
    NOT_NODE_IDS as well. It reports a count, never the ID. CI has no table, so there it skips.
    """
    path = node_ids.find_local_file(node_ids.TABLE)
    if path is None:
        pytest.skip("no local/node-ids.json here or in the main checkout, as in CI")
    real = node_ids.load_table(path)
    assert real, "the table is empty"
    inside = [r for r in real if not _suspects(r) or not _suspects(node_ids.dotted(r))]
    assert not inside, f"{len(inside)} real ID(s) fall inside this file's allowlists: narrow them"
