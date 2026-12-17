"""Library features: layouts, replacing an existing copy, audit, organize, fix,
and carrying Audiobookshelf progress across moves (fake server)."""

import subprocess
from pathlib import Path
from typing import Any, override

import pytest
from conftest import FFprobe, MakeTone, RunMain, mp4_tags

from audiobook_to_m4b.audiobookshelf import AbsServer
from audiobook_to_m4b.library.audit import LibBook, audit_library
from audiobook_to_m4b.library.organize import abs_capture, abs_carry_over, do_moves, plan_moves
from audiobook_to_m4b.metadata import write_extra_atoms
from audiobook_to_m4b.options import parse_args
from audiobook_to_m4b.plan import existing_copy, output_for


def tagged(
    make_tone: MakeTone,
    out: Path,
    *,
    title: str,
    artist: str,
    album: str | None = None,
    dur: float = 12,
    container_mp3: bool = False,
) -> Path:
    """A tone file with tags; an .m4b holding MP3 when container_mp3."""
    raw = make_tone(out.with_suffix(".raw.mp3"), "1", dur)
    meta = [
        "-metadata",
        f"title={title}",
        "-metadata",
        f"artist={artist}",
        "-metadata",
        f"album={album or title}",
    ]
    if out.suffix == ".mp3":
        subprocess.run(
            ["ffmpeg", "-v", "error", "-i", str(raw), "-c", "copy", *meta, str(out)], check=True
        )
    else:
        assert container_mp3
        subprocess.run(
            ["ffmpeg", "-v", "error", "-i", str(raw), "-c", "copy", *meta, "-f", "mp4", str(out)],
            check=True,
        )
    raw.unlink()
    return out


@pytest.fixture
def library(tmp_path: Path, make_tone: MakeTone) -> Path:
    """A small library with one of each problem."""
    root = tmp_path / "Audiobooks"
    # Loose in the author folder, MP3 inside .m4b (like Saturn Run was).
    (root / "John Sandford").mkdir(parents=True)
    tagged(
        make_tone,
        root / "John Sandford" / "Saturn Run (Unabridged).m4b",
        title="Saturn Run (Unabridged)",
        artist="John Sandford",
        container_mp3=True,
    )
    # Proper folder, separate MP3s on two discs.
    book = root / "Ann Lee" / "Sky"
    for disc in ("CD1", "CD2"):
        (book / disc).mkdir(parents=True)
        tagged(make_tone, book / disc / "01.mp3", title=f"{disc} 1", artist="Ann Lee", album="Sky")
    # Two books loose in one author folder.
    (root / "Bo Day").mkdir()
    tagged(make_tone, root / "Bo Day" / "One.m4b", title="One", artist="Bo Day", container_mp3=True)
    tagged(make_tone, root / "Bo Day" / "Two.m4b", title="Two", artist="Bo Day", container_mp3=True)
    # Two parts of one book in a proper folder: not "several books".
    parts = root / "Al Rey" / "Space"
    parts.mkdir(parents=True)
    for n in (1, 2):
        tagged(
            make_tone,
            parts / f"Space, Part {n}.m4b",
            title=f"Space, Part {n}",
            artist="Al Rey",
            album="Space",
            container_mp3=True,
        )
    # Ignored folder.
    (root / "_cleanup").mkdir()
    (root / "_cleanup" / ".ignore").touch()
    tagged(make_tone, root / "_cleanup" / "x.mp3", title="x", artist="x")
    return root


def codes(books: list[LibBook], root: Path, rel: str):
    b = next(b for b in books if b.folder == root / rel)
    return {c for c, _ in b.problems}


@pytest.mark.ffmpeg
def test_audit_finds_each_problem(library: Path):
    books = audit_library(library)
    folders = {b.folder.relative_to(library).as_posix() for b in books}
    assert folders == {"John Sandford", "Ann Lee/Sky", "Bo Day", "Al Rey/Space"}
    assert {"mp3-in-mp4", "loose"} <= codes(books, library, "John Sandford")
    assert codes(books, library, "Ann Lee/Sky") >= {"separate"}
    sky = next(b for b in books if b.folder == library / "Ann Lee" / "Sky")
    assert len(sky.files) == 2 and not sky.fixable("playback") and sky.fixable("all")
    assert {"several-books", "loose"} <= codes(books, library, "Bo Day")
    assert "several-books" not in codes(books, library, "Al Rey/Space")


@pytest.mark.ffmpeg
def test_audit_changes_nothing(
    run_main: RunMain, library: Path, capsys: pytest.CaptureFixture[str]
):
    before = sorted(p.relative_to(library) for p in library.rglob("*"))
    assert run_main(str(library), "--audit") == 0
    assert sorted(p.relative_to(library) for p in library.rglob("*")) == before
    out = capsys.readouterr().out
    assert "MP3 audio inside an .m4b: 5" in out
    assert "--organize would move the books in 2 folder(s)" in out


@pytest.mark.ffmpeg
def test_organize_dry_run_then_real(run_main: RunMain, library: Path):
    assert run_main(str(library), "--audit", "--organize", "-n") == 0
    assert (library / "John Sandford" / "Saturn Run (Unabridged).m4b").exists()
    assert run_main(str(library), "--audit", "--organize") == 0
    assert (library / "John Sandford" / "Saturn Run" / "Saturn Run (Unabridged).m4b").exists()
    assert (library / "Bo Day" / "One" / "One.m4b").exists()
    assert (library / "Bo Day" / "Two" / "Two.m4b").exists()
    assert not list((library / "Bo Day").glob("*.m4b"))


@pytest.mark.ffmpeg
def test_fix_converts_in_place_and_archives(run_main: RunMain, library: Path, ffprobe: FFprobe):
    assert run_main(str(library), "--audit", "--fix", "all") == 0
    saturn = library / "John Sandford" / "Saturn Run (Unabridged).m4b"
    assert (
        next(s for s in ffprobe(saturn)["streams"] if s["codec_type"] == "audio")["codec_name"]
        == "alac"
    )
    archive = library / "_replaced"
    assert (archive / ".ignore").exists()
    assert (archive / "John Sandford" / "Saturn Run (Unabridged).m4b").exists()
    # Disc folders merged into one book; the old files kept their layout.
    sky = library / "Ann Lee" / "Sky" / "Sky.m4b"
    assert len(ffprobe(sky)["chapters"]) == 2
    assert not (library / "Ann Lee" / "Sky" / "CD1").exists()
    assert (archive / "Ann Lee" / "Sky" / "CD2" / "01.mp3").exists()
    # Several books in one folder are left for --organize.
    assert (
        next(
            s
            for s in ffprobe(library / "Bo Day" / "One.m4b")["streams"]
            if s["codec_type"] == "audio"
        )["codec_name"]
        == "mp3"
    )


@pytest.mark.ffmpeg
def test_fix_playback_only_leaves_mp3_folders(run_main: RunMain, library: Path):
    assert run_main(str(library), "--audit", "--fix", "--limit", "1") == 0
    assert (library / "Ann Lee" / "Sky" / "CD1" / "01.mp3").exists()


def test_layout_author_title(tmp_path: Path):
    args = parse_args(
        ["x", "--config", "/nonexistent", "--output-dir", str(tmp_path), "--layout", "author-title"]
    )
    meta = {"title": "Saturn Run", "artist": "John Sandford"}
    out, replaces = output_for(tmp_path, meta, {"series": "S"}, args)
    assert out == tmp_path / "John Sandford" / "Saturn Run" / "Saturn Run.m4b"
    assert replaces == []


@pytest.mark.ffmpeg
def test_existing_copy_is_replaced_in_place(
    run_main: RunMain,
    library: Path,
    tmp_path: Path,
    make_tone: MakeTone,
    ffprobe: FFprobe,
    capsys: pytest.CaptureFixture[str],
):
    src = tmp_path / "Downloads" / "John Sandford, Ctein - Saturn Run (Unabridged)"
    src.mkdir(parents=True)
    tagged(
        make_tone,
        src / "001.mp3",
        title="1",
        artist="John Sandford, Ctein",
        album="Saturn Run (Unabridged)",
    )
    old = library / "John Sandford" / "Saturn Run (Unabridged).m4b"
    # Without --force it refuses, pointing at the copy it found.
    assert run_main(str(src), "--output-dir", str(library), "--layout", "author-title") == 1
    assert "already at" in capsys.readouterr().err
    assert run_main(str(src), "--output-dir", str(library), "--layout", "author-title", "-f") == 0
    assert (
        next(s for s in ffprobe(old)["streams"] if s["codec_type"] == "audio")["codec_name"]
        == "alac"
    )
    assert (library / "_replaced" / "John Sandford" / "Saturn Run (Unabridged).m4b").exists()
    assert not (library / "John Sandford, Ctein").exists()


@pytest.mark.ffmpeg
def test_existing_folder_of_mp3s_is_replaced(library: Path):
    found = existing_copy(library, "Sky", "Ann Lee")
    assert found is not None
    out, replaces = found
    assert out == library / "Ann Lee" / "Sky" / "Sky.m4b"
    assert {p.name for p in replaces} == {"01.mp3"} and len(replaces) == 2
    assert existing_copy(library, "Children of Sky", "Ann Lee") is None


@pytest.mark.ffmpeg
def test_progress_and_edits_follow_a_moved_book(library: Path, monkeypatch: pytest.MonkeyPatch):
    books = audit_library(library)
    moves, _ = plan_moves(books, library)
    saturn = next(mv for mv in moves if mv.title.startswith("Saturn"))
    calls: list[tuple[str, str, dict[str, Any] | None]] = []
    items: dict[str, dict[str, Any]] = {
        "old": {"id": "old", "relPath": "John Sandford", "isFile": False}
    }

    class Fake(AbsServer):
        @override
        def get(self, path: str, *, timeout: float = 60, **params: str) -> dict[str, Any]:
            if path == "/api/me":
                return {"bookmarks": [{"libraryItemId": "old", "time": 42, "title": "here"}]}
            if path.endswith("/search"):
                return {"book": [{"libraryItem": {"id": i}} for i in items]}
            if path.startswith("/api/me/progress/"):
                return {"currentTime": 52.0, "progress": 0.001, "isFinished": False}
            item_id = path.rsplit("/", 1)[1]
            it = dict(items[item_id])
            f = saturn.files[0]
            it["media"] = {
                "audioFiles": [{"metadata": {"filename": f.name, "size": f.stat().st_size}}],
                "chapters": [],
                # Edited in Audiobookshelf; the entry made after the move is read from tags.
                "metadata": {"title": "Saturn Run", "narrators": ["Eric Conger"]}
                if item_id == "old"
                else {"title": "Saturn Run", "narrators": []},
                "tags": ["favorites"] if item_id == "old" else [],
            }
            it["isMissing"] = item_id == "old" and "new" in items
            return it

        @override
        def request(
            self, method: str, path: str, body: dict[str, Any] | None = None
        ) -> dict[str, Any]:
            calls.append((method, path, body))
            return {}

    srv = Fake("http://abs", {}, {"id": "lib"})
    abs_capture(srv, [saturn])
    assert saturn.old_item and saturn.old_item["id"] == "old" and saturn.bookmarks
    do_moves([saturn])
    items["new"] = {"id": "new", "relPath": "John Sandford/Saturn Run", "isFile": False}
    monkeypatch.setattr("time.sleep", lambda s: None)
    abs_carry_over(srv, [saturn])
    assert (
        "PATCH",
        "/api/me/progress/new",
        {"currentTime": 52.0, "progress": 0.001, "isFinished": False},
    ) in calls
    assert ("POST", "/api/me/item/new/bookmark", {"time": 42, "title": "here"}) in calls
    assert (
        "PATCH",
        "/api/items/new/media",
        {"metadata": {"narrators": ["Eric Conger"]}, "tags": ["favorites"]},
    ) in calls
    assert ("DELETE", "/api/items/old", None) in calls


@pytest.mark.ffmpeg
def test_audit_flags_imply_audit(
    run_main: RunMain, library: Path, capsys: pytest.CaptureFixture[str]
):
    # --fix (like --organize, --clean, --dedupe, --fill) audits the library by itself.
    assert run_main(str(library), "--fix", "--dry-run") == 0
    assert "Reading the library at" in capsys.readouterr().err
    assert not (library / "_replaced").exists()


@pytest.mark.ffmpeg
def test_mp4_tags_survive_fix(run_main: RunMain, library: Path):
    write_extra_atoms(
        library / "John Sandford" / "Saturn Run (Unabridged).m4b", {"narrator": "Eric Conger"}
    )
    assert run_main(str(library), "--audit", "--fix") == 0
    tags = mp4_tags(library / "John Sandford" / "Saturn Run (Unabridged).m4b")
    assert tags["\xa9nrt"] == ["Eric Conger"]


@pytest.mark.ffmpeg
def test_only_limits_organize_to_matching_folders(run_main: RunMain, library: Path):
    assert run_main(str(library), "--audit", "--organize", "--only", "sandford") == 0
    assert (library / "John Sandford" / "Saturn Run").is_dir()
    assert (library / "Bo Day" / "One.m4b").exists()


@pytest.mark.ffmpeg
def test_audit_collection_folder_and_title_junk(
    run_main: RunMain, tmp_path: Path, make_tone: MakeTone, capsys: pytest.CaptureFixture[str]
):
    root = tmp_path / "Audiobooks"
    sw = root / "Star Wars" / "01. Kenobi"
    sw.mkdir(parents=True)
    tagged(
        make_tone, sw / "01. Kenobi.m4b", title="01. Kenobi", artist="Star Wars", container_mp3=True
    )
    zahn = root / "Star Wars" / "Outbound Flight"
    zahn.mkdir()
    tagged(
        make_tone,
        zahn / "Outbound Flight.m4b",
        title="Outbound Flight",
        artist="Timothy Zahn",
        container_mp3=True,
    )
    assert run_main(str(root), "--audit", "--collection-folder", "Star Wars") == 0
    out = capsys.readouterr()
    text = out.out + out.err
    assert "Author tag only names the collection folder" in text
    assert "Title tag carries a number" in text and "better 'Kenobi'" in text
    # Real authors in a collection folder aren't "the wrong author".
    assert "Author tag doesn't name the author folder" not in text


@pytest.mark.ffmpeg
def test_fix_leaves_loose_files_for_organize(
    run_main: RunMain, tmp_path: Path, make_tone: MakeTone, ffprobe: FFprobe
):
    """Loose MP3s would be named after the folder they're in: organized first."""
    root = tmp_path / "Audiobooks"
    (root / "Cy Moor").mkdir(parents=True)
    tagged(make_tone, root / "Stray.mp3", title="Stray", artist="Nobody")
    tagged(make_tone, root / "Cy Moor" / "Road.mp3", title="Road", artist="Cy Moor")
    assert run_main(str(root), "--audit", "--fix", "all") == 0
    assert not list(root.rglob("*.m4b"))
    assert run_main(str(root), "--audit", "--organize", "--fix", "all") == 0
    road = root / "Cy Moor" / "Road" / "Road.m4b"
    assert ffprobe(road)["format"]["tags"]["title"] == "Road"
    assert not (root / "Cy Moor" / "Cy Moor.m4b").exists()


@pytest.mark.ffmpeg
def test_audit_json(run_main: RunMain, library: Path, capsys: pytest.CaptureFixture[str]):
    import json

    assert run_main(str(library), "--json") == 0  # --json turns on --audit
    data = json.loads(capsys.readouterr().out)
    assert data["schema"] == 1
    assert data["library"] == str(library)
    assert data["summary"]["books"] == 4
    assert data["summary"]["problems"]["mp3-in-mp4"] == 3  # Saturn Run, Bo Day, Al Rey
    assert data["summary"]["would"]["organize"] == 2
    assert data["problems"]["loose"].startswith("Loose in an author folder")
    saturn = next(b for b in data["books"] if b["folder"] == "John Sandford")
    assert "mp3-in-mp4" in {p["code"] for p in saturn["problems"]}
    assert saturn["codecs"] == ["mp3"] and saturn["files"] == 1
    assert saturn["fixable"] == {"playback": True, "all": True}
    assert data["housekeeping"]["junk"] == []


@pytest.mark.ffmpeg
def test_json_refuses_changes(run_main: RunMain, library: Path, capsys: pytest.CaptureFixture[str]):
    with pytest.raises(SystemExit):
        run_main(str(library), "--json", "--fix")
    assert "--json only reports" in capsys.readouterr().err
