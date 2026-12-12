"""No site data reaches this public repository.

The bus's real node IDs are the addresses of motors in an occupied home, so the repo uses made-up
ones (`FA0001` upwards). The real IDs, plain and dotted, are the denylist in the gitignored
`local/site-terms.txt`, one term per line, `#` for comments. That file never enters the repo,
since the terms are the secret. Every file git tracks, or is about to (untracked and not ignored),
is searched for every term, case-insensitively.

`local/` is gitignored, so a worktree has none of its own: the denylist is looked for in this
checkout, then in the main checkout, the parent of `git rev-parse --git-common-dir`. Agents work in
worktrees; without that fallback the check never saw their work. With no denylist at all, as in CI
or a fresh clone, the check skips and says it is off: it never passes silently.

A finding names the file and nothing else. A failure message is output too, and quoting the line
would print the very thing being kept out. `tests/test_made_up_node_ids.py` is the check CI can
run: it needs no denylist.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]

#: The gitignored denylist, relative to a checkout's root.
DENYLIST = Path("local") / "site-terms.txt"


def _git(*args: str) -> list[str]:
    result = subprocess.run(["git", *args], cwd=ROOT, capture_output=True, text=True, check=True)
    return [line for line in result.stdout.splitlines() if line]


def _tracked_files() -> list[Path]:
    """Everything committed *or about to be*: a guard that saw only commits would speak too late."""
    paths = [*_git("ls-files"), *_git("ls-files", "--others", "--exclude-standard")]
    return [ROOT / line for line in dict.fromkeys(paths)]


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


def _find_denylist(root: Path, common_dir: str | None) -> Path | None:
    """This checkout's `local/site-terms.txt`, else the main checkout's, else None.

    Git prints `common_dir` relative to `root` in the main checkout and absolute in a worktree;
    joining handles both.
    """
    own = root / DENYLIST
    if own.is_file():
        return own
    if common_dir is None:
        return None
    main = (root / common_dir).resolve().parent / DENYLIST
    return main if main.is_file() else None


def _terms(text: str) -> list[str]:
    """The denylist's terms, lower-cased: one per line, blank lines and `#` comments skipped."""
    lines = (line.strip() for line in text.splitlines())
    return [line.lower() for line in lines if line and not line.startswith("#")]


def _files_containing(paths: list[Path], terms: list[str], root: Path) -> list[str]:
    """The files, relative to `root`, that contain any of `terms`. Never the term or the line.

    Every file is read as bytes and decoded leniently rather than skipped when it isn't text: a
    term can end up in an image's metadata as easily as in a docstring.
    """
    found = []
    for path in paths:
        if not path.is_file():
            continue
        text = path.read_bytes().decode("utf-8", errors="ignore").lower()
        if any(term in text for term in terms):
            found.append(path.relative_to(root).as_posix())
    return sorted(found)


def test_the_audit_enumerates_a_real_set_of_files() -> None:
    """A guard that scans nothing passes forever."""
    files = _tracked_files()
    assert len(files) > 20
    assert any(path.name == "client.py" for path in files)


def test_the_denylist_is_found_in_this_checkout_or_the_main_one(tmp_path: Path) -> None:
    main = tmp_path / "main"
    worktree = tmp_path / "worktree"
    (main / ".git").mkdir(parents=True)
    worktree.mkdir()
    absolute = str(main / ".git")

    # Neither checkout has one: nothing is found, so the check says it is off.
    assert _find_denylist(worktree, absolute) is None
    assert _find_denylist(main, ".git") is None
    assert _find_denylist(worktree, None) is None

    # Only the main checkout has one: a worktree finds it, whichever way git spells the path.
    (main / DENYLIST).parent.mkdir()
    (main / DENYLIST).write_text("invented\n", encoding="utf-8")
    expected = (main / DENYLIST).resolve()
    assert _find_denylist(worktree, absolute) == expected
    assert _find_denylist(worktree, "../main/.git") == expected
    assert _find_denylist(main, ".git") == main / DENYLIST

    # A checkout's own list comes first.
    (worktree / DENYLIST).parent.mkdir()
    (worktree / DENYLIST).write_text("invented\n", encoding="utf-8")
    assert _find_denylist(worktree, absolute) == worktree / DENYLIST


def test_git_reports_this_checkouts_common_dir() -> None:
    """The fallback depends on it; a git that can't say would turn the check off in worktrees."""
    common = _git_common_dir(ROOT)
    assert common is not None
    assert (ROOT / common).resolve().is_dir()


def test_the_matcher_finds_a_planted_term(tmp_path: Path) -> None:
    """The disarmed control: the check passes just as happily when its matching is broken.

    Invented terms in temporary files, so it runs everywhere, CI included, and never needs the
    real list.
    """
    terms = _terms("# a comment, not a term\n\nNot-A-Real-Term\n  another-invented-one  \n")
    assert terms == ["not-a-real-term", "another-invented-one"]

    clean = tmp_path / "clean.md"
    clean.write_text("nothing to see here\n", encoding="utf-8")
    planted = tmp_path / "docs" / "leaky.md"
    planted.parent.mkdir()
    planted.write_text("a line with NOT-A-REAL-TERM in it\n", encoding="utf-8")
    image = tmp_path / "image.png"
    image.write_bytes(b"\x89PNG\x00\xffanother-invented-one\x00")

    assert _files_containing([clean, planted, image], terms, tmp_path) == [
        "docs/leaky.md",
        "image.png",
    ]


def test_no_denylisted_site_term_is_committed() -> None:
    """Reads the gitignored denylist, from this checkout or the main one.

    With none, or an empty one, it skips and says the check is off: a fresh clone and CI have no
    `local/`, and a silent pass would read as a check that ran.
    """
    denylist = _find_denylist(ROOT, _git_common_dir(ROOT))
    if denylist is None:
        pytest.skip(
            "site-data check is off: no local/site-terms.txt in this checkout or the main checkout"
        )
    terms = _terms(denylist.read_text(encoding="utf-8"))
    if not terms:
        pytest.skip("site-data check is off: local/site-terms.txt lists no terms")

    found = _files_containing(_tracked_files(), terms, ROOT)
    assert not found, "site data in a public repo, in:\n" + "\n".join(found)


def test_the_gitignore_keeps_local_probe_output_and_secrets_out() -> None:
    ignored = (ROOT / ".gitignore").read_text(encoding="utf-8").splitlines()
    for entry in ("local/", "scripts/output/", "secrets.local.json"):
        assert entry in ignored


def test_no_tracked_file_lives_under_local() -> None:
    assert not [p for p in _tracked_files() if p.relative_to(ROOT).parts[:1] == ("local",)]
