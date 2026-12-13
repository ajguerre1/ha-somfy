#!/usr/bin/env python3
"""Swap a capture's real node IDs for made-up ones, so it can become a fixture.

    python scripts/sanitize_capture.py local/bus_inventory.json tests/fixtures/bus_inventory.json

Reads the capture, for example a fresh inventory from probe_uai.py kept in the gitignored `local/`,
and writes the result to the second path. Every real ID in `local/node-ids.json` (see node_ids.py),
plain (`AAA111`) or dotted (`AA.A1.11`) and in any case, becomes its made-up ID in the same form and
case. A node ID the table doesn't have, wherever the capture names a node (`node_id`, `NODE`,
`targetID`, `members`, or the `result` list of a ping), gets the next free `FA` ID, and the table
records it. Group IDs (`0101` and the index), which a `sdn.group.get` reply lists the same way, are
left alone.

Node IDs only: names, the gateway's address and anything else from the site stay as they are, so
read the result before it is committed. Nothing here prints a real ID.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from node_ids import (
    GROUP,
    MADE_UP,
    TABLE,
    NodeTableError,
    dotted,
    find_local_file,
    load_table,
    normalise,
)

_ID = r"[0-9A-Fa-f]{2}(?:\.?[0-9A-Fa-f]{2}){2}"
_PLAIN = re.compile(r"^[0-9A-Fa-f]{6}$")
_DOTTED = re.compile(r"^[0-9A-Fa-f]{2}\.[0-9A-Fa-f]{2}\.[0-9A-Fa-f]{2}$")

#: Where a capture names a node: a key holding one ID, or a list of them (`result` is a ping's
#: reply). The optional backslashes also catch these inside a JSON-escaped string, such as a raw
#: reply kept in `notifications`, and single quotes catch a Python repr that a probe printed.
_Q = r"""\\?["']"""
_NODE_VALUE = re.compile(rf"{_Q}(?:node_id|NODE|targetID){_Q}\s*:\s*{_Q}({_ID}){_Q}")
_NODE_LIST = re.compile(rf"{_Q}(?:members|result){_Q}\s*:\s*\[([^\]]*)\]")
_QUOTED_ID = re.compile(rf"{_Q}({_ID}){_Q}")


def _node_ids_named(text: str) -> set[str]:
    """Every node ID the capture names as a node, normalised."""
    found = [m.group(1) for m in _NODE_VALUE.finditer(text)]
    for listed in _NODE_LIST.finditer(text):
        found.extend(m.group(1) for m in _QUOTED_ID.finditer(listed.group(1)))
    ids = {normalise(i) for i in found if _PLAIN.match(i) or _DOTTED.match(i)}
    return {i for i in ids if not GROUP.match(i)}


def _next_free(taken: set[str]) -> str:
    """The `FA` ID after the highest one in `taken`."""
    n = max((int(i[2:], 16) for i in taken if MADE_UP.match(i)), default=0) + 1
    while f"FA{n:04X}" in taken:
        n += 1
    if not MADE_UP.match(f"FA{n:04X}"):
        raise NodeTableError("no made-up ID is left in FA0001 to FA00FF; nothing was written")
    return f"FA{n:04X}"


def _same_form(found: str, made_up: str) -> str:
    """`made_up` written the way `found` was: dotted or plain, lower or upper case."""
    out = dotted(made_up) if "." in found else made_up
    return out.lower() if found.lower() == found and found.upper() != found else out


def sanitize(text: str, table: dict[str, str]) -> tuple[str, dict[str, str], int]:
    """`text` with every real node ID made up, the new table entries, and how many were swapped.

    `table` maps normalised real IDs to made-up ones, as node_ids.load_table returns it, and is not
    changed: the entries for nodes it didn't have come back separately, as {real: made-up}. A
    made-up ID already in the table is left alone, so sanitising twice changes nothing.
    """
    unknown = sorted(_node_ids_named(text) - set(table) - set(table.values()))
    # Never hand out an ID that is in use, or that is some node's real one.
    taken = set(table.values()) | set(table) | set(unknown)
    new: dict[str, str] = {}
    for real in unknown:
        new[real] = _next_free(taken)
        taken.add(new[real])

    mapping = {**table, **new}
    if not mapping:
        return text, new, 0
    forms = sorted({f for real in mapping for f in (real, dotted(real))}, key=len, reverse=True)
    pattern = re.compile(
        r"(?<![0-9A-Za-z])(?:" + "|".join(map(re.escape, forms)) + r")(?![0-9A-Za-z])",
        re.IGNORECASE,
    )
    swapped, count = pattern.subn(
        lambda m: _same_form(m.group(0), mapping[normalise(m.group(0))]), text
    )
    return swapped, new, count


def run(capture: Path, output: Path, table_path: Path) -> int:
    """Sanitise `capture` into `output`, recording any new node in `table_path`."""
    swapped, new, count = sanitize(
        capture.read_text(encoding="utf-8", newline=""), load_table(table_path)
    )

    if new:
        data = json.loads(table_path.read_text(encoding="utf-8"))
        data["real_to_fake"].update(new)
        scratch = table_path.with_name(table_path.name + ".tmp")
        scratch.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
        os.replace(scratch, table_path)

    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(swapped, encoding="utf-8", newline="")
    print(f"sanitize_capture: swapped {count} node ID(s) for made-up ones; wrote {output}")
    if new:
        made_up = ", ".join(sorted(new.values()))
        print(f"sanitize_capture: {len(new)} new node(s), recorded in the table as {made_up}")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("capture", type=Path, help="the capture to read, e.g. in local/")
    parser.add_argument("output", type=Path, help="where to write the sanitised copy")
    args = parser.parse_args(argv)

    table_path = find_local_file(TABLE)
    if table_path is None:
        raise NodeTableError(
            f"{TABLE.as_posix()} isn't in this checkout or the main checkout; without it, every "
            "node would get a made-up ID that clashes with the repo's. Nothing was written."
        )
    return run(args.capture, args.output, table_path)


if __name__ == "__main__":
    raise SystemExit(main())
