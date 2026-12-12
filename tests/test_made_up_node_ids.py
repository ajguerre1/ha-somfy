"""Every node ID in this public repo is a made-up one, and CI can tell without a denylist.

A real SDN node ID is a motor's address on the bus of an occupied home. The repo uses made-up ones
instead, `FA0001` upwards, plus obvious placeholders in tests (`AAAAAA`, `AAA111`). The real ones
live only in the gitignored `local/`; `tests/test_no_site_data.py` checks for them by name, but only
where that denylist exists, which CI is not.

This check needs nothing local. Every 6-hex token in every file git tracks, or is about to, plain
(`FA0025`) or dotted (`FA.00.25`), must be a made-up ID, a placeholder, a group ID (`0101` and the
group's index; groups are not nodes) or one of the few non-IDs listed below with their reason. A
pasted real ID is a 6-hex token that is none of those, so it fails here.
"""

from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

MADE_UP = re.compile(r"^FA[0-9A-F]{4}$")
#: AAAAAA, or AAA111: a letter six times, or three times and then a digit three times.
PLACEHOLDER = re.compile(r"^(?:([A-F])\1{5}|([A-F])\2{2}([1-9])\3{2})$")
GROUP = re.compile(r"^0101[0-9A-F]{2}$")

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
    """(path, text) for every tracked or about-to-be-tracked file that reads as UTF-8."""
    out = []
    paths = [*_git("ls-files"), *_git("ls-files", "--others", "--exclude-standard")]
    for name in dict.fromkeys(paths):
        path = ROOT / name
        if not path.is_file():
            continue
        try:
            out.append((name, path.read_text(encoding="utf-8")))
        except UnicodeDecodeError:
            continue
    return out


def _suspects(text: str) -> list[str]:
    """The 6-hex tokens in `text` that could be a real node ID."""
    found = []
    for match in _TOKEN.finditer(text):
        token = match.group(0).upper()
        node = token.replace(".", "")
        if token in NOT_NODE_IDS or GROUP.match(token):
            continue
        if MADE_UP.match(node) or PLACEHOLDER.match(node):
            continue
        found.append(token)
    return found


def test_the_fixture_inventory_names_only_made_up_nodes() -> None:
    inventory = json.loads((ROOT / "tests" / "fixtures" / "bus_inventory.json").read_text("utf-8"))
    ids = [node["node_id"] for node in inventory["nodes"]]
    assert len(ids) == inventory["node_count"] == len(set(ids))
    assert [i for i in ids if not MADE_UP.match(i)] == []
    groups = {g for node in inventory["nodes"] for g in node["groups"]}
    assert groups and all(GROUP.match(g.upper()) for g in groups)


def test_every_node_id_in_the_repo_is_made_up_or_a_placeholder() -> None:
    texts = _texts()
    assert len(texts) > 20, "git ls-files returned suspiciously little"
    found = [f"{name}: {token}" for name, text in texts for token in _suspects(text)]
    assert not found, (
        "a 6-hex token that is no made-up ID, placeholder or group: if it is a real node ID, swap "
        "it with scripts/sanitize_capture.py; if it is no node ID, add it to NOT_NODE_IDS with "
        "the reason.\n" + "\n".join(found)
    )


def test_the_scan_catches_a_real_looking_id() -> None:
    """The disarmed control. The suspect is built at run time, so this file holds none."""
    suspect = "0A1B" + "2C"
    dotted = ".".join(suspect[i : i + 2] for i in range(0, 6, 2))
    text = f"node {suspect}, web {dotted.lower()}, cover.somfy_{suspect.lower()}"
    assert _suspects(text) == [suspect, dotted, suspect]


def test_what_the_scan_lets_through() -> None:
    allowed = "FA0025 fa.00.25 FA.00.29 AAAAAA AAA111 BBB222 010114 01010a FW 02.03.11"
    assert _suspects(allowed) == []
    # Not a 6-hex token at all: longer runs, and a version or address with more parts.
    assert _suspects("sha 9991e0b2903da4c8 ip 10.0.0.1 v2026.12.1 1.02.03.11") == []
