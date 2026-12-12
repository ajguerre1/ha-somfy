#!/usr/bin/env python3
"""The site-data denylist, and the pre-push check of what a push publishes.

The terms are every line of the gitignored `local/site-terms.txt` (`#` starts a comment) and every
real ID in `local/node-ids.json`, plain and dotted, all lower-cased. The table counts as well
because `sanitize_capture.py` records a new node there and nowhere else. Each file is read from
this checkout's `local/`, else the main checkout's (node_ids.find_local_file), so the check runs in
a worktree too. tests/test_no_site_data.py checks the files a checkout holds against these terms;
`.githooks/pre-push` runs this script on the commits a push sends:

    python scripts/site_data.py pre-push < <the lines git hands the pre-push hook>

Nothing here prints a term. A finding names a file or a commit, never what matched.
"""

from __future__ import annotations

import codecs
import re
import subprocess
import sys
from collections.abc import Iterable
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from node_ids import REPO_ROOT, TABLE, dotted, find_local_file, load_table

#: The gitignored denylist, relative to a checkout's root.
SITE_TERMS = Path("local") / "site-terms.txt"


def parse_terms(text: str) -> list[str]:
    """A denylist's terms, lower-cased: one per line, blank lines and `#` comments skipped."""
    lines = (line.strip() for line in text.splitlines())
    return [line.lower() for line in lines if line and not line.startswith("#")]


def table_terms(real: Iterable[str]) -> list[str]:
    """Each real ID, plain and dotted, lower-cased."""
    return [form.lower() for node in real for form in (node, dotted(node))]


def load_terms(root: Path = REPO_ROOT) -> list[str] | None:
    """The terms from both files, or None when neither is here or in the main checkout."""
    terms_path = find_local_file(SITE_TERMS, root)
    table_path = find_local_file(TABLE, root)
    if terms_path is None and table_path is None:
        return None
    terms = parse_terms(decode(terms_path.read_bytes())) if terms_path else []
    if table_path is not None:
        terms += table_terms(load_table(table_path))
    return list(dict.fromkeys(terms))


def decode(data: bytes) -> str:
    """Bytes as text for matching, whatever the encoding, with NULs taken out.

    A byte-order mark picks UTF-16 (LE or BE) or UTF-8; anything else is read as UTF-8 with
    `errors="replace"`, so cp1252 and binary files keep their ASCII. The NULs go last: UTF-16
    without a mark reads as ASCII with a NUL between letters, which would hide a term.
    """
    if data.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
        text = data.decode("utf-16", errors="replace")
    elif data.startswith(codecs.BOM_UTF8):
        text = data.decode("utf-8-sig", errors="replace")
    else:
        text = data.decode("utf-8", errors="replace")
    return text.replace("\x00", "")


def holds_term(text: str, terms: Iterable[str]) -> bool:
    """True when `text` contains any of the (lower-cased) `terms`, in any case."""
    lowered = text.lower()
    return any(term in lowered for term in terms)


# -- pre-push: what the push publishes ------------------------------------------------------------

_ZERO = re.compile(r"^0+$")
#: Brackets each commit's message in `git log` output, so the patch after it can be told apart.
_START = "\x1e\x1fpre-push commit "
_END = "\x1e\x1fend of message"
_FORMAT = "--format=%x1e%x1fpre-push commit %H%n%B%x1e%x1fend of message"
#: The patch lines a commit publishes: what it adds, and the paths it adds or renames to. Removed
#: and context lines are left out: they were published by an earlier commit, and reading them would
#: refuse the very commit that takes a term out. `index` lines carry hashes, not content.
_PUBLISHES = ("+", "diff --git ", "rename to ", "copy to ")


def push_ranges(lines: Iterable[str]) -> list[tuple[str, str | None]]:
    """(local sha, remote sha or None for a new branch) for each ref the push updates.

    Git gives the pre-push hook one line per ref: `<local ref> <local sha> <remote ref>
    <remote sha>`. A delete (the local sha all zeros) publishes nothing, so it is skipped.
    """
    ranges: list[tuple[str, str | None]] = []
    for line in lines:
        parts = line.split()
        if not parts:
            continue
        if len(parts) != 4:
            raise ValueError("a pre-push line isn't '<local ref> <sha> <remote ref> <sha>'")
        _, local, _, remote = parts
        if _ZERO.match(local):
            continue
        ranges.append((local, None if _ZERO.match(remote) else remote))
    return ranges


def _git(root: Path, *args: str) -> subprocess.CompletedProcess[bytes]:
    return subprocess.run(["git", *args], cwd=root, capture_output=True, check=True)


def _revisions(root: Path, local: str, remote: str | None) -> list[str]:
    """What `git log` should list: the commits the remote lacks.

    For a new branch, or a remote sha this clone has never fetched, that is every commit no
    remote-tracking branch has.
    """
    if remote is not None:
        try:
            _git(root, "cat-file", "-e", f"{remote}^{{commit}}")
        except subprocess.CalledProcessError:
            remote = None
    return [local, "--not", "--remotes"] if remote is None else [f"{remote}..{local}"]


def _commits(log: str) -> list[tuple[str, str]]:
    """(sha, what it publishes) for each commit in `git log -m -p` output; merges once a parent."""
    found = []
    for chunk in log.split(_START)[1:]:
        head, _, patch = chunk.partition(_END)
        sha, _, message = head.partition("\n")
        added = [line for line in patch.splitlines() if line.startswith(_PUBLISHES)]
        found.append((sha.strip(), message + "\n" + "\n".join(added)))
    return found


def commits_holding_terms(
    ranges: Iterable[tuple[str, str | None]], terms: list[str], root: Path = REPO_ROOT
) -> tuple[list[str], int]:
    """The commits whose message or added lines hold a term, and how many commits were read."""
    hits: dict[str, None] = {}
    seen: set[str] = set()
    for local, remote in ranges:
        log = _git(
            root,
            "-c",
            "core.quotepath=off",
            "log",
            "-m",
            "-p",
            "--text",
            "--no-color",
            "--no-ext-diff",
            "--no-textconv",
            _FORMAT,
            *_revisions(root, local, remote),
        ).stdout
        for sha, published in _commits(decode(log)):
            seen.add(sha)
            if holds_term(published, terms):
                hits[sha] = None
    return list(hits), len(seen)


def pre_push(lines: Iterable[str], root: Path = REPO_ROOT) -> int:
    """Refuse the push when a commit it sends holds a term. Prints commit SHAs and counts only."""
    terms = load_terms(root)
    if not terms:
        print("pre-push: site-data check is off: no terms in local/ here or in the main checkout")
        return 0
    try:
        hits, read = commits_holding_terms(push_ranges(lines), terms, root)
    except (OSError, ValueError, subprocess.CalledProcessError) as exc:
        print(f"pre-push: couldn't list the commits this push sends ({type(exc).__name__}).")
        return 1
    if hits:
        print(f"pre-push: site data in what this push would publish, in {len(hits)} commit(s):")
        for sha in hits:
            print(f"  {sha}")
        return 1
    print(f"pre-push: {read} commit(s) to publish, messages and added lines: no site data")
    return 0


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    if args != ["pre-push"]:
        print(__doc__, file=sys.stderr)
        return 2
    return pre_push(sys.stdin.read().splitlines())


if __name__ == "__main__":
    raise SystemExit(main())
