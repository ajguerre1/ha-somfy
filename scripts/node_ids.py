"""This repo's made-up node IDs: the bus's real ones for the probes, made up again on screen.

Every SDN node ID in this public repo is a made-up one, `FA0001` upwards, so the repo never holds a
real motor address. The table from real IDs to made-up ones is the gitignored
`local/node-ids.json`, `{"real_to_fake": {...}}`. It is read from this checkout's `local/`, or,
from a worktree, from the main checkout's, which is the parent of `git rev-parse --git-common-dir`.

A probe that addresses a node calls `real_ids()` before it touches the bus, so a missing table
stops it before anything is sent. Everything a probe prints goes through `mask()`, which turns the
real IDs back into made-up ones: each probe runs under `masked_console()`. Nothing here prints a
real ID: the errors name made-up IDs and the table's path only.
"""

from __future__ import annotations

import contextlib
import functools
import json
import re
import subprocess
import sys
import traceback
from collections.abc import Iterable, Iterator
from pathlib import Path
from typing import TextIO

REPO_ROOT = Path(__file__).resolve().parent.parent

#: The gitignored table, relative to a checkout's root.
TABLE = Path("local") / "node-ids.json"

#: The made-up IDs, `FA0001` to `FA00FF`. tests/test_made_up_node_ids.py lets these through, so no
#: real ID may fall inside, and none is handed out beyond.
MADE_UP = re.compile(r"^FA00[0-9A-F]{2}$")
#: A group's ID, `0101` and its index (this bus has 25): never a node's. The test lets these
#: through too.
GROUP = re.compile(r"^0101[01][0-9A-F]$")
_HEX6 = re.compile(r"^[0-9A-F]{6}$")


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
    if not all(_HEX6.match(real) for real in table):
        raise NodeTableError(f"{path}: a real ID isn't six hex digits")
    if not all(MADE_UP.match(fake) for fake in table.values()):
        raise NodeTableError(f"{path}: a made-up ID isn't of the form FA0001 to FA00FF")
    if len(set(table.values())) != len(table):
        raise NodeTableError(f"{path}: two real IDs share one made-up ID")
    if set(table) & set(table.values()):
        raise NodeTableError(f"{path}: a real ID is also one of the made-up ones")
    if any(MADE_UP.match(real) or GROUP.match(real) for real in table):
        raise NodeTableError(
            f"{path}: a real ID falls in the made-up range (FA00xx) or the group range (0101xx), "
            "where tests/test_made_up_node_ids.py would let it through"
        )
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


# -- the screen: real IDs back to made-up ones ---------------------------------------------------


@functools.cache
def console_table(root: Path = REPO_ROOT) -> dict[str, str]:
    """The table `mask()` uses by default, read once per run. Without one, nothing is sent."""
    path = find_local_file(TABLE, root)
    if path is None:
        raise NodeTableError(
            f"{TABLE.as_posix()} isn't in this checkout or the main checkout. The probes need it "
            "to keep the bus's real node IDs off the screen; nothing was sent."
        )
    return load_table(path)


def _as_text(obj: object) -> str:
    if isinstance(obj, str):
        return obj
    if isinstance(obj, bytes):
        return obj.decode("utf-8", errors="replace")
    if isinstance(obj, dict | list | tuple):
        return json.dumps(obj, default=str, ensure_ascii=False)
    return str(obj)


def mask(obj_or_text: object, table: dict[str, str] | None = None) -> str:
    """`obj_or_text` as text, with every real node ID made up. Prints nothing.

    Built on `sanitize_capture.sanitize()`: every real ID in the table, plain or dotted and in any
    case, becomes its made-up one in the same form. So does an ID the table lacks wherever the
    text names a node (`node_id`, `NODE`, `targetID`, `members`, a ping's `result`); its made-up
    ID is added to `table` in memory, so it stays the same for the rest of the run, and the file
    is never written. An ID the table lacks anywhere else gets through: run
    `scripts/sanitize_capture.py` on the capture to record it.

    A string is masked as it is, bytes as UTF-8, a dict, list or tuple as JSON, anything else as
    `str()`. `table` is {real: made-up}, as `load_table` returns it; by default, this checkout's
    (`console_table()`), and without one this raises NodeTableError.
    """
    from sanitize_capture import sanitize  # sanitize_capture imports this module

    table = console_table(REPO_ROOT) if table is None else table
    masked, new, _ = sanitize(_as_text(obj_or_text), table)
    table.update(new)
    return masked


class _MaskedStream:
    """A text stream that passes each line through `mask()` on its way out.

    A partial line waits for its end, or for `flush()`, so an ID split across two writes is still
    caught. Everything else is the wrapped stream's.
    """

    def __init__(self, stream: TextIO, table: dict[str, str]) -> None:
        self._stream = stream
        self._table = table
        self._pending = ""

    def write(self, text: str) -> int:
        self._pending += text
        lines, newline, rest = self._pending.rpartition("\n")
        if newline:
            self._stream.write(mask(lines + newline, self._table))
            self._pending = rest
        return len(text)

    def flush(self) -> None:
        if self._pending:
            self._stream.write(mask(self._pending, self._table))
            self._pending = ""
        self._stream.flush()

    def __getattr__(self, name: str) -> object:
        return getattr(self._stream, name)


@contextlib.contextmanager
def masked_console(root: Path = REPO_ROOT) -> Iterator[None]:
    """Run a probe with everything it prints, on stdout or stderr, passed through `mask()`.

        if __name__ == "__main__":
            with masked_console():
                raise SystemExit(main())

    The table is read first, so without it the probe stops before anything is sent. An exception
    that escapes the probe is printed here, masked, and becomes exit status 1 (130 for Ctrl-C),
    since Python would otherwise print its traceback after the streams are put back. What a probe
    writes to a file, in the gitignored `scripts/output/` or `local/`, stays raw.
    """
    table = console_table(root)
    out, err = sys.stdout, sys.stderr
    sys.stdout, sys.stderr = _MaskedStream(out, table), _MaskedStream(err, table)
    try:
        yield
    except SystemExit as exc:
        if exc.code is None or isinstance(exc.code, int):
            raise
        print(exc.code, file=sys.stderr)
        raise SystemExit(1) from None
    except BaseException as exc:
        sys.stderr.write(traceback.format_exc())
        raise SystemExit(130 if isinstance(exc, KeyboardInterrupt) else 1) from None
    finally:
        for stream in (sys.stdout, sys.stderr):
            stream.flush()
        sys.stdout, sys.stderr = out, err
