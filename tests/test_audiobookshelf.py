"""The Audiobookshelf calls, against a fake server over real HTTP (conftest.FakeAbs)."""

import shutil
import unicodedata
import urllib.error
from pathlib import Path
from typing import Any

import pytest
from conftest import FakeAbs, MakeTone, RunMain, StartAbs, make_options

from audiobook_to_m4b.audiobookshelf import (
    AbsServer,
    abs_connect,
    abs_forget_archived,
    abs_item_for,
    abs_progress,
    abs_sync_chapters,
)
from audiobook_to_m4b.options import Options

pytestmark = pytest.mark.ffmpeg  # every test here runs ffmpeg


def chaptered(make_tone: MakeTone, out: Path, titles: list[str], dur: float = 12):
    """An AAC .m4b with evenly spaced chapters."""
    import subprocess

    out.parent.mkdir(parents=True, exist_ok=True)
    raw = make_tone(out.with_suffix(".raw.m4a"), "1", dur, codec="aac")
    meta = out.with_suffix(".txt")
    step = dur / len(titles)
    meta.write_text(
        ";FFMETADATA1\n"
        + "".join(
            f"[CHAPTER]\nTIMEBASE=1/1000\nSTART={round(i * step * 1000)}\n"
            f"END={round((i + 1) * step * 1000)}\ntitle={t}\n"
            for i, t in enumerate(titles)
        )
    )
    subprocess.run(
        ["ffmpeg", "-v", "error", "-y", "-i", str(raw), "-i", str(meta), "-map", "0:a",
         "-map_chapters", "1", "-c", "copy", "-f", "mp4", str(out)],
        check=True,
    )  # fmt: skip
    raw.unlink()
    meta.unlink()
    return out


@pytest.fixture
def shelf(
    tmp_path: Path, make_tone: MakeTone, fake_abs: StartAbs
) -> tuple[Path, FakeAbs, AbsServer]:
    """A library of two books, scanned by a fake server; returns (root, server, AbsServer)."""
    root = tmp_path / "Audiobooks"
    chaptered(make_tone, root / "Ann Lee" / "Sky" / "Sky.m4b", ["One", "Two"])
    chaptered(make_tone, root / "Bo Day" / "River" / "River.m4b", ["Start", "End"])
    fake = fake_abs(root)
    fake.scan()
    client = AbsServer(fake.url, {"Authorization": f"Bearer {fake.TOKEN}"}, fake.library)
    return root, fake, client


def abs_args(fake: FakeAbs, **fields: Any) -> Options:
    fields = {"abs_url": fake.url, "abs_token": fake.TOKEN, "abs_sync_chapters": True, **fields}
    return make_options(**fields)


def test_item_found_by_search_and_by_listing(shelf: tuple[Path, FakeAbs, AbsServer]):
    root, fake, client = shelf
    sky = root / "Ann Lee" / "Sky" / "Sky.m4b"
    assert (it := abs_item_for(client, sky, "Sky")) and it["relPath"] == "Ann Lee/Sky"
    # A title the fuzzy search misses is still found in the listing.
    fake.search_finds = False
    assert (it := abs_item_for(client, sky, "Ann Lee 1 - Sky")) and it["relPath"] == "Ann Lee/Sky"
    # A search that finds only another book falls back to the listing.
    fake.search_finds = True
    river = abs_item_for(client, root / "Bo Day" / "River" / "River.m4b", "Sky")
    assert river is not None and river["relPath"] == "Bo Day/River"


def test_item_is_stale_until_the_new_file_is_scanned(
    shelf: tuple[Path, FakeAbs, AbsServer], make_tone: MakeTone
):
    root, fake, client = shelf
    sky = root / "Ann Lee" / "Sky" / "Sky.m4b"
    chaptered(make_tone, sky, ["One", "Two", "Three"], dur=20)  # rebuilt, larger
    assert (it := abs_item_for(client, sky, "Sky")) and it["stale"]
    fake.scan()
    item = abs_item_for(client, sky, "Sky")
    assert item is not None and "stale" not in item


def test_paths_match_across_unicode_forms(tmp_path: Path, make_tone: MakeTone, fake_abs: StartAbs):
    root = tmp_path / "Audiobooks"
    nfc = unicodedata.normalize("NFC", "Albert-László Barabási")
    book = chaptered(make_tone, root / nfc / "Linked" / "Linked.m4b", ["One"])
    fake = fake_abs(root)
    fake.scan()
    # The server spells the author folder with decomposed accents.
    item = next(iter(fake.items.values()))
    item["relPath"] = unicodedata.normalize("NFD", item["relPath"]).upper()
    client = AbsServer(fake.url, {"Authorization": f"Bearer {fake.TOKEN}"}, fake.library)
    assert abs_item_for(client, book, "Linked") is not None


def test_connect_picks_the_library_holding_the_files(shelf: tuple[Path, FakeAbs, AbsServer]):
    root, fake, _ = shelf
    srv = abs_connect(abs_args(fake), [root / "Ann Lee" / "Sky"])
    assert srv is not None and srv.library["id"] == "lib1"
    assert abs_connect(abs_args(fake, abs_library="audiobooks"), []) is not None


def test_connect_without_a_token_warns(
    shelf: tuple[Path, FakeAbs, AbsServer],
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
):
    _, fake, _ = shelf
    monkeypatch.delenv("ABS_TOKEN", raising=False)
    args = abs_args(fake, abs_token=None)
    assert abs_connect(args, []) is None
    assert "--abs-token" in capsys.readouterr().err


def test_retries_a_busy_server_but_not_a_bookmark(shelf: tuple[Path, FakeAbs, AbsServer]):
    _, fake, client = shelf
    fake.fail_next = [503, 503]
    assert client.get("/api/me") == {"bookmarks": []}
    fake.fail_next = [503]
    with pytest.raises(urllib.error.HTTPError):
        client.post("/api/me/item/li_1/bookmark", {"time": 1, "title": "x"})
    assert fake.bookmarks == []  # not added twice by a retry, nor at all here
    fake.fail_next = [404]
    with pytest.raises(urllib.error.HTTPError):
        client.get("/api/me")  # a 4xx isn't tried again
    assert len([1 for _, p, _ in fake.log if p == "/api/me"]) == 4


def test_progress_is_none_when_never_started(shelf: tuple[Path, FakeAbs, AbsServer]):
    _, fake, client = shelf
    assert abs_progress(client, "li_1") is None
    fake.progress["li_1"] = {"currentTime": 5.0}
    assert abs_progress(client, "li_1") == {"currentTime": 5.0}


def test_sync_chapters_replaces_stored_ones(
    shelf: tuple[Path, FakeAbs, AbsServer], make_tone: MakeTone, capsys: pytest.CaptureFixture[str]
):
    root, fake, client = shelf
    sky = root / "Ann Lee" / "Sky" / "Sky.m4b"
    river = root / "Bo Day" / "River" / "River.m4b"
    chaptered(make_tone, sky, ["Prologue", "Middle", "Epilogue"], dur=15)
    fake.scan()  # the server knows the book: it keeps "One", "Two"
    assert [c["title"] for c in fake.item_at("Ann Lee/Sky")["media"]["chapters"]] == ["One", "Two"]
    abs_sync_chapters(client, [sky, river])
    assert [c["title"] for c in fake.item_at("Ann Lee/Sky")["media"]["chapters"]] == [
        "Prologue",
        "Middle",
        "Epilogue",
    ]
    assert [p for p, _ in fake.calls("POST", "/api/items/")] == [
        f"/api/items/{fake.item_at('Ann Lee/Sky')['id']}/chapters"
    ]
    err = capsys.readouterr().err
    assert "'River' chapters already match" in err and "updated to match the file (3)" in err


def test_sync_chapters_gives_up_on_a_book_never_scanned(
    shelf: tuple[Path, FakeAbs, AbsServer], make_tone: MakeTone, capsys: pytest.CaptureFixture[str]
):
    root, _, client = shelf
    new = chaptered(make_tone, root / "Cy Moor" / "Road" / "Road.m4b", ["A"])
    abs_sync_chapters(client, [new], timeout=0)
    assert "hasn't picked up Road yet" in capsys.readouterr().err


def test_forget_archived_drops_only_archived_entries(shelf: tuple[Path, FakeAbs, AbsServer]):
    root, fake, client = shelf
    archived = root / "_replaced" / "Ann Lee" / "Sky"
    archived.mkdir(parents=True)
    shutil.copy(root / "Ann Lee" / "Sky" / "Sky.m4b", archived / "Sky.m4b")
    fake.scan()
    abs_forget_archived(client, settle=0)
    assert sorted(it["relPath"] for it in fake.items.values()) == ["Ann Lee/Sky", "Bo Day/River"]


def test_scan_after_a_build(
    run_main: RunMain,
    tmp_path: Path,
    make_tone: MakeTone,
    fake_abs: StartAbs,
    capsys: pytest.CaptureFixture[str],
):
    """One book built into the library: scan, then its chapters set on the server."""
    root = tmp_path / "Audiobooks"
    old = chaptered(make_tone, root / "Ann Lee" / "Sky" / "Sky.m4b", ["Old"])
    fake = fake_abs(root)
    fake.scan()
    src = tmp_path / "Ann Lee - Sky"
    src.mkdir()
    for n in (1, 2):
        make_tone(src / f"{n:02} Chapter {n}.mp3", "1", 6)
    argv = [str(src), "-o", str(old), "-f", "--cover-source", "local", *fake.args()]
    assert run_main(*argv) == 0
    assert fake.calls("POST", "/api/libraries/lib1/scan")
    assert len(fake.item_at("Ann Lee/Sky")["media"]["chapters"]) == 2
    assert "chapters updated to match the file (2)" in capsys.readouterr().err


def test_scan_after_a_build_sends_the_details(
    run_main: RunMain,
    tmp_path: Path,
    make_tone: MakeTone,
    fake_abs: StartAbs,
    capsys: pytest.CaptureFixture[str],
):
    """Audiobookshelf reads no publisher, series or ASIN from an .m4b, and
    keeps the narrator it stored when the book is rebuilt: they're sent."""
    root = tmp_path / "Audiobooks"
    root.mkdir()
    fake = fake_abs(root)
    src = tmp_path / "Ann Lee - Sky"
    src.mkdir()
    for n in (1, 2):  # the ASIN from a tag: --asin would look the book up on Audible
        make_tone(src / f"{n:02} Chapter {n}.mp3", "1", 6, extra=["-metadata", "asin=B000SKY"])
    out = root / "Ann Lee" / "Sky" / "Sky.m4b"
    details = ["--publisher", "Sky Audio", "--series", "Sky Saga", "--series-part", "2"]
    details += ["--narrator", "Kate Reading", "--cover-source", "local"]
    assert run_main(str(src), "-o", str(out), *details, *fake.args()) == 0
    meta = fake.item_at("Ann Lee/Sky")["media"]["metadata"]
    assert meta["publisher"] == "Sky Audio" and meta["asin"] == "B000SKY"
    assert meta["series"] == [{"name": "Sky Saga", "sequence": "2"}]
    assert meta["narrators"] == ["Kate Reading"]  # the scan read it: not sent
    assert "'Sky' publisher, series, ASIN set from the file" in capsys.readouterr().err

    # Rebuilt with another narrator: the server keeps the one it stored.
    argv = [str(src), "-o", str(out), "-f", *details, "--narrator", "Michael Kramer"]
    assert run_main(*argv, *fake.args()) == 0
    assert fake.item_at("Ann Lee/Sky")["media"]["metadata"]["narrators"] == ["Michael Kramer"]
    assert "'Sky' narrator set from the file" in capsys.readouterr().err

    # Asked not to: nothing sent.
    fake.log.clear()
    argv[-1] = "Somebody Else"
    assert run_main(*argv, *fake.args(), "--no-abs-sync-details") == 0
    assert not fake.calls("PATCH", "/api/items/")
