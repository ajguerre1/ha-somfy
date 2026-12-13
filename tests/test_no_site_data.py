"""No site data reaches this public repository.

The bus's real node IDs are the addresses of motors in an occupied home, so the repo uses made-up
ones (`FA0001` upwards). The terms kept out are those of the gitignored `local/site-terms.txt`, one
per line, `#` for comments, and every real ID in the gitignored `local/node-ids.json`, plain and
dotted: `sanitize_capture.py` records a new node in the table and nowhere else. Neither file ever
enters the repo, since the terms are the secret. Every file git tracks, or is about to (untracked
and not ignored), is searched for every term, case-insensitively, whatever its encoding.

`local/` is gitignored, so a worktree has none of its own: each file is looked for in this
checkout, then in the main checkout, the parent of `git rev-parse --git-common-dir`. Agents work in
worktrees; without that fallback the check never saw their work. With neither file, as in CI or a
fresh clone, the check skips and says it is off: it never passes silently.

`.githooks/pre-push` runs this file, and checks each commit a push sends with the same terms
(`scripts/site_data.py`); the tests of that check are here too. A finding names the file or the
commit and nothing else. A failure message is output too, and quoting the line would print the very
thing being kept out. `tests/test_made_up_node_ids.py` is the check CI can run: it needs no list.
"""

from __future__ import annotations

import codecs
import io
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import node_ids
import site_data


def _git(*args: str) -> list[str]:
    result = subprocess.run(["git", *args], cwd=ROOT, capture_output=True, text=True, check=True)
    return [line for line in result.stdout.splitlines() if line]


def _tracked_files() -> list[Path]:
    """Everything committed *or about to be*: a guard that saw only commits would speak too late."""
    paths = [*_git("ls-files"), *_git("ls-files", "--others", "--exclude-standard")]
    return [ROOT / line for line in dict.fromkeys(paths)]


def _files_containing(paths: list[Path], terms: list[str], root: Path) -> list[str]:
    """The files, relative to `root`, that contain any of `terms`. Never the term or the line.

    Every file is read as bytes and decoded by its byte-order mark, else as UTF-8 with
    replacement, NULs taken out (`site_data.decode`), rather than skipped when it isn't text: a
    term can end up in an image's metadata or a UTF-16 export as easily as in a docstring.
    """
    found = []
    for path in paths:
        if not path.is_file():
            continue
        if site_data.holds_term(site_data.decode(path.read_bytes()), terms):
            found.append(path.relative_to(root).as_posix())
    return sorted(found)


def test_the_audit_enumerates_a_real_set_of_files() -> None:
    """A guard that scans nothing passes forever."""
    files = _tracked_files()
    assert len(files) > 20
    assert any(path.name == "client.py" for path in files)


def _main_and_worktree(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, Path]:
    main, worktree = tmp_path / "main", tmp_path / "worktree"
    (main / ".git").mkdir(parents=True)
    (main / "local").mkdir()
    worktree.mkdir()
    common = {worktree: str(main / ".git"), main: ".git"}
    monkeypatch.setattr(node_ids, "_git_common_dir", lambda root: common.get(root))
    return main, worktree


def test_the_lists_are_found_in_this_checkout_or_the_main_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    main, worktree = _main_and_worktree(tmp_path, monkeypatch)

    # Neither checkout has either file: no terms at all, so the check says it is off.
    assert site_data.load_terms(worktree) is None
    assert site_data.load_terms(main) is None

    # Only the main checkout has them: a worktree finds both.
    (main / site_data.SITE_TERMS).write_text("# comment\ninvented-term\n", encoding="utf-8")
    (main / node_ids.TABLE).write_text(
        json.dumps({"real_to_fake": {"AAA111": "FA0001"}}), encoding="utf-8"
    )
    expected = ["invented-term", "aaa111", "aa.a1.11"]
    assert site_data.load_terms(worktree) == expected
    assert site_data.load_terms(main) == expected

    # A checkout's own file comes first, file by file.
    (worktree / "local").mkdir()
    (worktree / site_data.SITE_TERMS).write_text("another-invented-one\n", encoding="utf-8")
    assert site_data.load_terms(worktree) == ["another-invented-one", "aaa111", "aa.a1.11"]


def test_a_node_only_the_table_has_is_a_term(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """sanitize_capture.py adds a new node to the table only; the check must keep it out too."""
    main, _ = _main_and_worktree(tmp_path, monkeypatch)
    (main / site_data.SITE_TERMS).write_text("aaa111\naa.a1.11\n", encoding="utf-8")
    table = {"real_to_fake": {"AAA111": "FA0001", "BBB222": "FA0002"}}
    (main / node_ids.TABLE).write_text(json.dumps(table), encoding="utf-8")
    terms = site_data.load_terms(main)
    assert terms == ["aaa111", "aa.a1.11", "bbb222", "bb.b2.22"]

    planted = tmp_path / "new-node.md"
    planted.write_text("the new motor, BB.B2.22, answers\n", encoding="utf-8")
    assert _files_containing([planted], terms, tmp_path) == ["new-node.md"]


def test_git_reports_this_checkouts_common_dir() -> None:
    """The fallback depends on it; a git that can't say would turn the check off in worktrees."""
    common = node_ids._git_common_dir(ROOT)
    assert common is not None
    assert (ROOT / common).resolve().is_dir()


def test_the_matcher_finds_a_planted_term(tmp_path: Path) -> None:
    """The disarmed control: the check passes just as happily when its matching is broken.

    Invented terms in temporary files, so it runs everywhere, CI included, and never needs the
    real list.
    """
    terms = site_data.parse_terms(
        "# a comment, not a term\n\nNot-A-Real-Term\n  another-invented-one  \n"
    )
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


@pytest.mark.parametrize(
    ("name", "data"),
    [
        ("utf16-le.txt", codecs.BOM_UTF16_LE + "Café, Not-A-Real-Term\r\n".encode("utf-16-le")),
        ("utf16-be.txt", codecs.BOM_UTF16_BE + "Café, Not-A-Real-Term\r\n".encode("utf-16-be")),
        ("utf16-no-bom.txt", "Café, Not-A-Real-Term\n".encode("utf-16-le")),
        ("utf8-sig.txt", "Café, Not-A-Real-Term\n".encode("utf-8-sig")),
        ("cp1252.txt", "Café, Not-A-Real-Term, déjà vu\n".encode("cp1252")),
    ],
)
def test_a_term_is_found_whatever_the_files_encoding(
    tmp_path: Path, name: str, data: bytes
) -> None:
    """A file that isn't UTF-8 is read, never skipped; an export from Windows is often UTF-16."""
    path = tmp_path / name
    path.write_bytes(data)
    assert _files_containing([path], ["not-a-real-term"], tmp_path) == [name]
    assert "\x00" not in site_data.decode(data)


def test_no_denylisted_site_term_is_committed() -> None:
    """Reads the gitignored lists, from this checkout or the main one.

    With neither, or with no terms in them, it skips and says the check is off: a fresh clone and
    CI have no `local/`, and a silent pass would read as a check that ran.
    """
    terms = site_data.load_terms(ROOT)
    if terms is None:
        pytest.skip(
            "site-data check is off: no local/site-terms.txt or local/node-ids.json in this "
            "checkout or the main checkout"
        )
    if not terms:
        pytest.skip("site-data check is off: local/ lists no terms")

    found = _files_containing(_tracked_files(), terms, ROOT)
    assert not found, "site data in a public repo, in:\n" + "\n".join(found)


def test_the_gitignore_keeps_local_probe_output_and_secrets_out() -> None:
    ignored = (ROOT / ".gitignore").read_text(encoding="utf-8").splitlines()
    for entry in ("local/", "scripts/output/", "secrets.local.json"):
        assert entry in ignored
    for path in ("local/node-ids.json", "local/site-terms.txt", "scripts/output/probe.json"):
        assert _git("check-ignore", path) == [path], f"{path} isn't ignored"


def test_no_tracked_file_lives_under_local() -> None:
    assert not [p for p in _tracked_files() if p.relative_to(ROOT).parts[:1] == ("local",)]


# -- pre-push: what a push sends ------------------------------------------------------------------

ZERO = "0" * 40
TERMS = ["not-a-real-term", "another-invented-one"]
#: Git's modes for a plain and an executable file, built here: six digits read as a node ID to
#: tests/test_made_up_node_ids.py, and widening its allowlist for them would be the wrong fix.
PLAIN_FILE, EXECUTABLE = "100" + "644", "100" + "755"


def _fast_import(repo: Path, commits: list[tuple[str, dict[str, bytes | None]]]) -> list[str]:
    """Commit (message, {path: content, or None to delete}) in order on main; their SHAs.

    `git fast-import` writes the history directly, so no hook or config of this machine's
    takes part, and nothing here can leave the temporary folder.
    """
    stream = io.BytesIO()
    for mark, (message, files) in enumerate(commits, start=1):
        body = message.encode("utf-8")
        stream.write(f"commit refs/heads/main\nmark :{mark}\n".encode())
        stamp = f"{1_700_000_000 + mark} +0000"
        for role in ("author", "committer"):
            stream.write(f"{role} Test <test@example.invalid> {stamp}\n".encode())
        stream.write(f"data {len(body)}\n".encode() + body + b"\n")
        if mark > 1:
            stream.write(f"from :{mark - 1}\n".encode())
        for path, content in files.items():
            if content is None:
                stream.write(f"D {path}\n".encode())
            else:
                stream.write(f"M {PLAIN_FILE} inline {path}\ndata {len(content)}\n".encode())
                stream.write(content + b"\n")
    marks = repo / "marks.txt"
    subprocess.run(
        ["git", "fast-import", "--quiet", f"--export-marks={marks}"],
        cwd=repo,
        input=stream.getvalue(),
        capture_output=True,
        check=True,
    )
    shas = dict(line.split() for line in marks.read_text().splitlines())
    return [shas[f":{n}"] for n in range(1, len(commits) + 1)]


@pytest.fixture
def history(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, list[str]]:
    """Six commits on main: where the invented terms go in, and where one comes out.

    Git sets `GIT_DIR` and friends for a hook, and `.githooks/pre-push` runs this file: left in
    place, they would point every git command here at the real repository, not the temporary one.
    """
    for name in [name for name in os.environ if name.startswith("GIT_")]:
        monkeypatch.delenv(name)
    repo = tmp_path / "repo"
    subprocess.run(["git", "init", "-q", str(repo)], check=True, capture_output=True)
    utf16 = codecs.BOM_UTF16_LE + "export\r\nanother-invented-one\r\n".encode("utf-16-le")
    shas = _fast_import(
        repo,
        [
            ("start", {"README.md": b"clean\n"}),
            ("add the notes", {"docs/notes.md": b"a line with Not-A-Real-Term in it\n"}),
            ("fix: mention NOT-A-REAL-TERM", {"README.md": b"still clean\n"}),
            ("take the notes out", {"docs/notes.md": None}),
            ("add an export", {"export.txt": utf16}),
            ("tidy", {"README.md": b"clean again\n"}),
        ],
    )
    return repo, shas


def test_the_pre_push_lines_become_ranges() -> None:
    new, old, gone = "a" * 40, "b" * 40, "c" * 40
    lines = [
        f"refs/heads/new {new} refs/heads/new {ZERO}",
        f"refs/heads/old {new} refs/heads/old {old}",
        f"(delete) {ZERO} refs/heads/gone {gone}",
        "",
    ]
    assert site_data.push_ranges(lines) == [(new, None), (new, old)]
    with pytest.raises(ValueError):
        site_data.push_ranges(["refs/heads/x only-three-fields here"])


def test_a_new_branch_is_checked_from_what_no_remote_has(
    history: tuple[Path, list[str]],
) -> None:
    repo, (_, notes, mention, removal, export, tidy) = history
    hits, read = site_data.commits_holding_terms([(tidy, None)], TERMS, repo)
    # Newest first. The commit that takes the notes out only removes the term: it passes.
    assert hits == [export, mention, notes]
    assert removal not in hits
    assert read == 6

    # What a remote-tracking branch already has is published: it isn't checked again.
    subprocess.run(["git", "update-ref", "refs/remotes/origin/main", notes], cwd=repo, check=True)
    assert site_data.commits_holding_terms([(tidy, None)], TERMS, repo) == ([export, mention], 4)


def test_an_update_is_checked_from_the_remotes_sha(history: tuple[Path, list[str]]) -> None:
    repo, (_, notes, mention, _, export, tidy) = history
    assert site_data.commits_holding_terms([(tidy, mention)], TERMS, repo) == ([export], 3)
    # Two refs in one push: a new branch at `mention` and an update from `export` to `tidy`.
    assert site_data.commits_holding_terms([(mention, None), (tidy, export)], TERMS, repo) == (
        [mention, notes],
        4,
    )
    # A remote sha this clone never fetched: everything no remote-tracking branch has.
    unknown = "1" * 40
    assert site_data.commits_holding_terms([(tidy, unknown)], TERMS, repo)[1] == 6


def test_the_hook_names_the_commits_and_never_the_term(
    history: tuple[Path, list[str]],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    repo, (_, notes, mention, _, export, tidy) = history
    monkeypatch.setattr(site_data, "load_terms", lambda root: TERMS)

    assert site_data.pre_push([f"refs/heads/main {tidy} refs/heads/main {ZERO}"], repo) == 1
    printed = capsys.readouterr()
    output = printed.out + printed.err
    assert all(sha in output for sha in (export, mention, notes))
    assert not site_data.holds_term(output, TERMS), "the hook printed a term"

    # A delete sends nothing; a push of the clean tail passes.
    assert site_data.pre_push([f"(delete) {ZERO} refs/heads/main {tidy}"], repo) == 0
    assert site_data.pre_push([f"refs/heads/main {tidy} refs/heads/main {export}"], repo) == 0


def test_without_the_lists_the_hook_says_the_check_is_off(
    history: tuple[Path, list[str]],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    repo, shas = history
    monkeypatch.setattr(site_data, "load_terms", lambda root: None)
    assert site_data.pre_push([f"refs/heads/main {shas[-1]} refs/heads/main {ZERO}"], repo) == 0
    assert "site-data check is off" in capsys.readouterr().out


def test_the_hook_reads_both_lists_and_runs_both_guards() -> None:
    hook = (ROOT / ".githooks" / "pre-push").read_text(encoding="utf-8")
    for needed in (
        "local/site-terms.txt",
        "local/node-ids.json",
        "scripts/site_data.py pre-push",
        "tests/test_no_site_data.py",
        "tests/test_made_up_node_ids.py",
        "site-data check is off",
    ):
        assert needed in hook, needed
    mode = _git("ls-files", "--stage", ".githooks/pre-push")[0].split()[0]
    assert mode == EXECUTABLE, "the hook lost its executable bit"
