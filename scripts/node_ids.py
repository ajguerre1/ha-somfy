"""This repo's made-up node IDs, turned into the bus's real ones for the probes.

Every SDN node ID in this public repo is a made-up one, `FA0001` upwards, so the repo never holds a
real motor address. The table from real IDs to made-up ones is the gitignored
`local/node-ids.json`, `{"real_to_fake": {...}}`. It is read from this checkout's `local/`, or,
from a worktree, from the main checkout's, which is the parent of `git rev-parse --git-common-dir`.

A probe that addresses a node calls `real_ids()` before it touches the bus, so a missing table
stops it before anything is sent. Nothing here prints a real ID: the errors name made-up IDs and
the table's path only.
"""

from __future__ import annotations

import json
import re
import subprocess
from collections.abc import Iterable
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent

#: The gitignored table, relative to a checkout's root.
TABLE = Path("local") / "node-ids.json"

MADE_UP = re.compile(r"^FA[0-9A-F]{4}$")


class NodeTableError(SystemExit):
    """The table is missing or can't answer. Raised before anything reaches the bus."""


def normalise(node_id: str) -> str:
    """`FA.00.25` or `fa0025` -> `FA0025`."""
    return node_id.replace(".", "").strip().upper()


def dotted(node_id: str) -> str:
    """`FA0025` -> `FA.00.25`, the form the web interface uses."""
    plain = normalise(node_id)
    return ".".join(plain[i : i + 2] for i in range(0, len(plain), 2))


def _git_common_dir(root: Path) -> str | None:
    """What `git rev-parse --git-common-dir` prints in `root`, or None if git can't say."""
    try:
        result = subprocess.run(
            ["git", "rev-parse", "--git-common-dir"],
            cwd=root,
            capture_output=True,
            text=True,
            check=True,
        )
    except (OSError, subprocess.CalledProcessError):
        return None
    return result.stdout.strip() or None


def find_local_file(name: Path, root: Path = REPO_ROOT) -> Path | None:
    """`root`'s own `local/...` file, else the main checkout's, else None.

    `local/` is gitignored, so a worktree has none of its own. Git prints the common dir relative
    to `root` in the main checkout and absolute in a worktree; joining handles both.
    """
    own = root / name
    if own.is_file():
        return own
    common = _git_common_dir(root)
    if common is None:
        return None
    main = (root / common).resolve().parent / name
    return main if main.is_file() else None


def load_table(path: Path) -> dict[str, str]:
    """The table as {real ID: made-up ID}, both normalised."""
    data = json.loads(path.read_text(encoding="utf-8"))
    mapping = data.get("real_to_fake") if isinstance(data, dict) else None
    if not isinstance(mapping, dict):
        raise NodeTableError(f"{path}: no real_to_fake object")
    table = {normalise(str(real)): normalise(str(fake)) for real, fake in mapping.items()}
    if not all(MADE_UP.match(fake) for fake in table.values()):
        raise NodeTableError(f"{path}: a made-up ID isn't of the form FA0001")
    if len(set(table.values())) != len(table):
        raise NodeTableError(f"{path}: two real IDs share one made-up ID")
    if set(table) & set(table.values()):
        raise NodeTableError(f"{path}: a real ID is also one of the made-up ones")
    return table


def real_ids(made_up: Iterable[str], root: Path = REPO_ROOT) -> dict[str, str]:
    """Each made-up ID, as given, mapped to the real one the bus knows."""
    path = find_local_file(TABLE, root)
    if path is None:
        raise NodeTableError(
            f"{TABLE.as_posix()} isn't in this checkout or the main checkout. The probes need it "
            "to turn this repo's made-up node IDs into the bus's real ones; nothing was sent."
        )
    to_real = {fake: real for real, fake in load_table(path).items()}
    found: dict[str, str] = {}
    for node_id in made_up:
        real = to_real.get(normalise(node_id))
        if real is None:
            raise NodeTableError(f"{node_id} isn't in {TABLE.as_posix()}; nothing was sent.")
        found[node_id] = real
    return found
