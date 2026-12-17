"""--interactive's flows for a batch, a library check, and a book whose plan
fails, without FFmpeg: the work at the end (run_batch, run_library,
plan_book) is recorded rather than done.

Answers are paired with words from their question, so a test that drifts out
of step with the questions fails naming the question, and the command each
flow prints as "Same as:" must give exactly the options it runs with.
"""

import shlex
import sys
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

import pytest
from conftest import FakeMedia, PatchAll, RunMain

from audiobook_to_m4b import runlock
from audiobook_to_m4b.options import Options, parse_args
from audiobook_to_m4b.util import BookError


@dataclass
class Dialog:
    """The questions asked so far and the answers left to give."""

    script: list[tuple[str, str]] = field(default_factory=list)
    transcript: str = ""

    def answers(self, *pairs: tuple[str, str]) -> None:
        """(words from the question, answer) for each question in turn; ""
        takes the recommended answer."""
        self.script = list(pairs)

    def same_as(self) -> list[list[str]]:
        """Each "Same as:" command printed, as argv."""
        prefix = "Same as: audiobook-to-m4b "
        return [
            shlex.split(line.removeprefix(prefix))
            for line in self.transcript.splitlines()
            if line.startswith(prefix)
        ]


@pytest.fixture
def dialog(
    patch_all: PatchAll, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> Dialog:
    d = Dialog()
    since = [0]  # where the transcript was at the last question

    def fake_input(prompt: str = "") -> str:
        d.transcript += capsys.readouterr().err + prompt
        asked = d.transcript[since[0] :]
        since[0] = len(d.transcript)
        assert d.script, f"a question the test didn't expect:\n{asked}"
        words, ans = d.script.pop(0)
        assert words in asked, f"expected a question about {words!r}, got:\n{asked}"
        d.transcript += ans + "\n"
        return ans

    patch_all("interactive_tty", lambda: True)
    patch_all("whisper_exe", lambda _args: None)
    monkeypatch.setattr("builtins.input", fake_input)
    # --jobs swaps the streams for Routed ones; put them back after the test.
    monkeypatch.setattr(sys, "stdout", sys.stdout)
    monkeypatch.setattr(sys, "stderr", sys.stderr)
    return d


@dataclass
class Runs:
    """The options each recorded run was called with, and the lock held then."""

    calls: list[Options] = field(default_factory=list)
    locked: list[bool] = field(default_factory=list)
    written: list[Path] = field(default_factory=list)
    failed: list[tuple[str, str]] = field(default_factory=list)

    def record(self, args: Options) -> None:
        self.calls.append(args)
        self.locked.append(any(runlock.locks_dir().glob("*.json")))


@pytest.fixture
def runs(patch_all: PatchAll) -> Runs:
    r = Runs()

    def run_batch(_root: Path, args: Options) -> tuple[list[Path], list[tuple[str, str]]]:
        r.record(args)
        return ([] if args.dry_run else r.written), r.failed

    def run_library(_root: Path, args: Options) -> int:
        r.record(args)
        return 0

    patch_all("run_batch", run_batch)
    patch_all("run_library", run_library)
    return r


def finish(dialog: Dialog, capsys: pytest.CaptureFixture[str]) -> None:
    """Every scripted answer was asked for; the transcript is complete."""
    dialog.transcript += capsys.readouterr().err
    assert not dialog.script, f"questions never asked: {dialog.script}"


@pytest.fixture
def downloads(tmp_path: Path) -> Path:
    """Two book folders (the files aren't read: run_batch is recorded)."""
    root = tmp_path / "downloads"
    for name in ("Ann Lee - Sky", "Bo Day - River"):
        (root / name).mkdir(parents=True)
        (root / name / "01.mp3").touch()
    return root


def same_options(dialog: Dialog, ran: Options) -> None:
    """The last command printed gives exactly what ran."""
    assert parse_args(dialog.same_as()[-1]) == ran


# ---- every book below a folder (--batch)


def test_batch_recommended_answers(
    run_main: RunMain,
    dialog: Dialog,
    runs: Runs,
    downloads: Path,
    capsys: pytest.CaptureFixture[str],
):
    dialog.answers(
        ("What do you want to do?", ""),  # every book folder below
        ("Audio:", ""),
        ("Look each book up on Audible", ""),
        ("into its own folder", ""),
        ("Books to build at once", "1"),
        ("quality report", ""),
        ("move its source files", ""),
        ("Build the 2 book(s)", ""),
    )
    assert run_main(str(downloads), "-i", "--min-free", "5") == 0
    finish(dialog, capsys)
    [ran] = runs.calls
    assert ran.batch and ran.audio == "auto" and ran.lookup and ran.jobs == 1
    assert not (ran.output_dir or ran.report or ran.archive_sources or ran.dry_run)
    assert ran.min_free == 5  # an option the questions don't touch is kept
    same_options(dialog, ran)
    assert runs.locked == [True]


def test_batch_preview_then_changed_answers_keep_the_last_ones(
    run_main: RunMain,
    dialog: Dialog,
    runs: Runs,
    downloads: Path,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
):
    library = tmp_path / "library"
    first = (
        ("Audio:", "2"),  # AAC
        ("AAC bitrate", "64k"),
        ("Look each book up on Audible", "n"),
        ("into its own folder", "n"),
        ("Folder to write them to", str(library)),
        ("Folders there:", "1"),  # Author/Series/Title
        ("Books to build at once", "2"),
        ("quality report", "y"),
        ("move its source files", "n"),
    )
    dialog.answers(
        ("What do you want to do?", ""),
        *first,
        ("Go ahead?", "2"),  # a dry run first
        ("Go ahead?", "3"),  # change my answers: each defaults to the last one
        *((q, "") for q, _ in first),
        ("Go ahead?", "1"),
    )
    assert run_main(str(downloads), "-i", "--audio", "alac") == 0
    finish(dialog, capsys)
    preview, ran = runs.calls
    assert preview.dry_run and not ran.dry_run
    assert (ran.audio, ran.bitrate, ran.lookup) == ("aac", "64k", False)
    assert (ran.output_dir, ran.layout, ran.jobs, ran.report) == (str(library), "abs", 2, True)
    same_options(dialog, ran)
    assert dialog.same_as()[-1].count("--audio") == 1  # the answer replaced --audio alac
    assert runs.locked == [False, True]  # a dry run takes no lock


def test_batch_into_a_library_with_audiobookshelf_and_a_failed_book(
    run_main: RunMain,
    dialog: Dialog,
    runs: Runs,
    downloads: Path,
    tmp_path: Path,
    patch_all: PatchAll,
    capsys: pytest.CaptureFixture[str],
):
    scanned: list[list[Path]] = []
    patch_all("abs_scan", lambda _args, written: scanned.append(written))
    runs.written = [tmp_path / "library" / "Ann Lee" / "Sky" / "Sky.m4b"]
    runs.failed = [("Bo Day - River", "no audio")]
    dialog.answers(
        ("What do you want to do?", ""),
        ("Audio:", ""),
        ("Look each book up on Audible", "n"),
        # --output-dir given: where the books go isn't asked
        ("Books to build at once", "1"),
        ("quality report", ""),
        ("Audiobookshelf to rescan", ""),
        ("move its source files", "y"),
        ("Go ahead?", ""),
    )
    argv = [
        *("-i", "--output-dir", str(tmp_path / "library"), "--layout", "abs"),
        *("--abs-url", "http://abs.invalid", "--archive-sources", "/tmp/sources"),
    ]
    assert run_main(str(downloads), *argv) == 1  # a book failed
    finish(dialog, capsys)
    [ran] = runs.calls
    assert ran.abs_scan and ran.archive_sources == "/tmp/sources"
    assert f"Books go under {tmp_path / 'library'}" in dialog.transcript
    assert scanned == [runs.written]  # told about what was written
    same_options(dialog, ran)


def test_batch_quit_writes_nothing(
    run_main: RunMain,
    dialog: Dialog,
    runs: Runs,
    downloads: Path,
    capsys: pytest.CaptureFixture[str],
):
    dialog.answers(("What do you want to do?", ""), ("Audio:", "q"))
    assert run_main(str(downloads), "-i") == 1
    finish(dialog, capsys)
    assert runs.calls == []
    assert "Cancelled; nothing was written." in dialog.transcript


# ---- a library check (--audit)


@pytest.fixture
def library(tmp_path: Path) -> Path:
    """A folder with no audio of its own and no book folders: only the check is offered."""
    lib = tmp_path / "library"
    lib.mkdir()
    return lib


def test_audit_report_only_changes_nothing(
    run_main: RunMain,
    dialog: Dialog,
    runs: Runs,
    library: Path,
    capsys: pytest.CaptureFixture[str],
):
    dialog.answers(
        ("What do you want to do?", ""),
        ("Convert books?", ""),
        ("Fill in missing chapters and covers", ""),
        ("Move loose books", ""),
        ("Move leftovers", ""),
        ("duplicate copies", ""),
        ("Only books whose folder path contains", "Tolkien"),  # not a change
        ("Run the report (changes nothing)", ""),
    )
    assert run_main(str(library), "-i") == 0
    finish(dialog, capsys)
    [ran] = runs.calls
    assert ran.audit and ran.only == "Tolkien" and not ran.dry_run
    assert not (ran.fix or ran.fill or ran.organize or ran.clean or ran.dedupe)
    same_options(dialog, ran)
    assert runs.locked == [False]


def test_audit_changes_are_shown_then_applied(
    run_main: RunMain,
    dialog: Dialog,
    runs: Runs,
    library: Path,
    capsys: pytest.CaptureFixture[str],
):
    dialog.answers(
        ("What do you want to do?", ""),
        ("Convert books?", "3"),  # all
        ("Fill in missing chapters and covers", "4"),  # covers
        ("Move loose books", "y"),
        ("Move leftovers", "n"),
        ("duplicate copies", "n"),
        ("Only books whose folder path contains", ""),
        ("Tell Audiobookshelf about the changes", ""),
        ("Show what would change (a dry run)", ""),
        ("Apply these changes?", "1"),
    )
    assert run_main(str(library), "-i", "--abs-url", "http://abs.invalid", "--clean") == 0
    finish(dialog, capsys)
    preview, ran = runs.calls
    assert preview == replace(ran, dry_run=True)
    assert (ran.fix, ran.fill, ran.organize, ran.clean, ran.abs_scan) == (
        "all",
        "covers",
        True,
        False,  # answered no, though --clean was given
        True,
    )
    same_options(dialog, ran)
    assert runs.locked == [False, True]


def test_audit_changes_not_applied_by_default(
    run_main: RunMain,
    dialog: Dialog,
    runs: Runs,
    library: Path,
    capsys: pytest.CaptureFixture[str],
):
    """Enter at "Apply these changes?" quits: changing a library takes a yes."""
    dialog.answers(
        ("What do you want to do?", ""),
        ("Convert books?", "2"),
        ("Fill in missing chapters and covers", ""),
        ("Move loose books", ""),
        ("Move leftovers", ""),
        ("duplicate copies", ""),
        ("Only books whose folder path contains", ""),
        ("Show what would change (a dry run)", ""),
        ("Apply these changes?", ""),
    )
    assert run_main(str(library), "-i") == 1
    finish(dialog, capsys)
    assert [r.dry_run for r in runs.calls] == [True]
    assert "Cancelled; nothing was written." in dialog.transcript


# ---- one book whose plan fails


@pytest.fixture
def plans(patch_all: PatchAll) -> list[Options]:
    """plan_book refuses each time: first as Audible's chapters do when the
    recording runs 3.4% long, then for a reason the answers can't help."""
    calls: list[Options] = []
    errors = [
        "Audible's chapters don't fit: the recording is 1:02:04 (+3.4%) long; "
        "allow it with --audible-tolerance 4",
        "no chapters found",
    ]

    def plan_book(_root: Path, args: Options) -> Any:
        calls.append(args)
        raise BookError(errors[min(len(calls), len(errors)) - 1])

    patch_all("plan_book", plan_book)
    return calls


BOOK_QUESTIONS = (
    ("Audio:", ""),
    ("Look the book up on Audible", "n"),
    ("Chapters:", ""),
    ("Use these?", ""),
    ("Write the .m4b into", ""),
    ("quality report", ""),
    ("move the source files", ""),
)


def test_book_plan_that_needs_a_stretch_offers_it(
    run_main: RunMain,
    dialog: Dialog,
    plans: list[Options],
    fake_media: FakeMedia,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
):
    d = tmp_path / "Jane Author - Test Book"
    fake_media(d / "01.mp3", duration=1800)
    fake_media(d / "02.mp3", duration=1800)
    dialog.answers(
        ("What do you want to do?", ""),
        *BOOK_QUESTIONS,
        ("stretched 3.4% to fit?", ""),  # yes: tried again with a tolerance
        ("What now?", "1"),  # change my answers: asked again
        *BOOK_QUESTIONS,
        ("What now?", "2"),  # quit
    )
    assert run_main(str(d), "-i") == 1
    finish(dialog, capsys)
    assert [p.audible_tolerance for p in plans][:2] == [3, 5]  # ceil(3.4) + 1
    assert all(p.dry_run for p in plans)
    assert "That won't work: no chapters found" in dialog.transcript


def test_book_replacing_an_existing_m4b_adds_force_to_the_command(
    run_main: RunMain,
    dialog: Dialog,
    fake_media: FakeMedia,
    patch_all: PatchAll,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
):
    d = tmp_path / "Jane Author - Test Book"
    fake_media(d / "01.mp3", duration=1800)
    fake_media(d / "02.mp3", duration=1800)
    (d / "Test Book.m4b").touch()  # from an earlier run
    built: list[Options] = []

    def build_book(plan: Any, args: Options) -> Path:
        built.append(args)
        assert any(runlock.locks_dir().glob("*.json"))  # built under the lock
        return plan.output

    patch_all("build_book", build_book)
    dialog.answers(
        ("What do you want to do?", ""),
        *BOOK_QUESTIONS,
        ("already exists. Replace it?", "y"),
        ("Build it", ""),
    )
    assert run_main(str(d), "-i") == 0
    finish(dialog, capsys)
    [ran] = built
    assert ran.force and not ran.dry_run
    assert "--force" in dialog.same_as()[-1]
    same_options(dialog, ran)


def test_book_existing_m4b_kept_offers_no_build(
    run_main: RunMain,
    dialog: Dialog,
    fake_media: FakeMedia,
    patch_all: PatchAll,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
):
    d = tmp_path / "Jane Author - Test Book"
    fake_media(d / "01.mp3", duration=1800)
    fake_media(d / "02.mp3", duration=1800)  # one chapter a file: no silences to find
    (d / "Test Book.m4b").touch()
    patch_all("build_book", lambda *_: pytest.fail("built though the answer was no"))
    dialog.answers(
        ("What do you want to do?", ""),
        *BOOK_QUESTIONS,
        ("already exists. Replace it?", ""),  # no
        ("Go ahead?", ""),  # "Build it" isn't offered: change my answers is first
        *BOOK_QUESTIONS,
        ("already exists. Replace it?", ""),
        ("Go ahead?", "2"),  # quit
    )
    assert run_main(str(d), "-i") == 1
    finish(dialog, capsys)
    assert "Build it" not in dialog.transcript


def test_answers_are_matched_to_their_questions(dialog: Dialog):
    """The fixture itself: an answer meant for another question fails the test."""
    from audiobook_to_m4b.interactive import ask

    dialog.answers(("Audio:", "2"))
    with pytest.raises(AssertionError, match="expected a question about 'Audio:'"):
        ask("Books to build at once")
