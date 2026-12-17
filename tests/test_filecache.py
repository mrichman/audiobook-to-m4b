"""Packet sums and silences remembered between runs (filecache.py): a dry run
and the real run after it read each file once."""

import os
from pathlib import Path

import pytest
from conftest import FakeMedia, PatchAll

from audiobook_to_m4b import filecache
from audiobook_to_m4b.filecache import cache_file, remembered, save
from audiobook_to_m4b.options import parse_args
from audiobook_to_m4b.plan import plan_book
from audiobook_to_m4b.state import read_json


@pytest.fixture(autouse=True)
def fresh_memory(monkeypatch: pytest.MonkeyPatch) -> None:
    """Each test starts as a new run would: nothing loaded, nothing pending."""
    monkeypatch.setattr(filecache, "_loaded", {})
    monkeypatch.setattr(filecache, "_fresh", {})


def new_run() -> None:
    filecache._loaded.clear()


class Counter:
    def __init__(self, value: object = 42) -> None:
        self.calls: int = 0
        self.value: object = value

    def __call__(self) -> object:
        self.calls += 1
        return self.value


def test_a_result_is_read_once(tmp_path: Path):
    f = tmp_path / "a.mp3"
    f.write_bytes(b"x" * 10)
    count = Counter()
    assert remembered(f, "ticks", count) == 42
    assert remembered(f, "ticks", count) == 42
    assert count.calls == 1
    assert remembered(f, "other", count) == 42 and count.calls == 2  # each kind on its own


def test_a_later_run_reads_what_was_saved(tmp_path: Path):
    f = tmp_path / "a.mp3"
    f.write_bytes(b"x" * 10)
    remembered(f, "ticks", Counter(7))
    save()
    assert next(iter(read_json(cache_file()).values()))["ticks"] == 7
    new_run()
    count = Counter(8)
    assert remembered(f, "ticks", count) == 7 and count.calls == 0


def test_a_changed_file_is_read_again(tmp_path: Path):
    f = tmp_path / "a.mp3"
    f.write_bytes(b"x" * 10)
    remembered(f, "ticks", Counter(7))
    remembered(f, "silence", Counter([[1.0, 2.0]]))
    save()
    new_run()
    f.write_bytes(b"y" * 10)  # same size, newer
    st = f.stat()
    os.utime(f, ns=(st.st_atime_ns, st.st_mtime_ns + 1_000_000_000))
    count = Counter(9)
    assert remembered(f, "ticks", count) == 9 and count.calls == 1
    save()
    new_run()
    count = Counter([])
    assert remembered(f, "silence", count) == [] and count.calls == 1  # the old one went with it


def test_a_failed_read_is_not_kept(tmp_path: Path):
    f = tmp_path / "a.mp3"
    f.write_bytes(b"x")
    count = Counter(None)
    assert remembered(f, "ticks", count) is None
    assert remembered(f, "ticks", count) is None
    assert count.calls == 2
    save()
    assert not cache_file().exists()


def test_a_file_that_is_gone_is_just_read(tmp_path: Path):
    count = Counter(3)
    assert remembered(tmp_path / "gone.mp3", "ticks", count) == 3
    assert remembered(tmp_path / "gone.mp3", "ticks", count) == 3 and count.calls == 2


def test_runs_at_once_keep_each_others_results(tmp_path: Path):
    a, b = tmp_path / "a.mp3", tmp_path / "b.mp3"
    a.write_bytes(b"a")
    b.write_bytes(b"b")
    remembered(a, "ticks", Counter(1))
    save()
    new_run()  # another run, which loaded the file before the first saved
    filecache._loaded[cache_file()] = {}
    remembered(b, "ticks", Counter(2))
    save()
    assert sorted(e["ticks"] for e in read_json(cache_file()).values()) == [1, 2]


def test_a_dry_run_then_the_real_run_read_each_file_once(
    fake_media: FakeMedia, tmp_path: Path, patch_all: PatchAll
):
    book = tmp_path / "Ann Lee - Spoken"
    for n in (1, 2):
        fake_media(book / f"0{n}.m4a", codec="aac", duration=1800.0)
    from audiobook_to_m4b import media

    ticks, silences = Counter(), Counter()
    real_ticks = media.packet_ticks  # fake_media's

    def counted_ticks(path: Path) -> int | None:
        ticks()
        return real_ticks(path)

    def counted_silence(*_: object, **__: object) -> list[tuple[float, float]]:
        silences()
        return [(900.0, 903.0)]

    patch_all("packet_ticks", counted_ticks)
    patch_all("detect_silence", counted_silence)
    args = parse_args(
        [str(book), "--config", str(tmp_path / "none.toml"), "-n", "--chapters", "silence"]
    )
    first = plan_book(book, args)
    new_run()  # the real run, in a new process
    second = plan_book(book, args)
    assert (ticks.calls, silences.calls) == (2, 2)
    assert [c[0] for c in first.chapters] == [c[0] for c in second.chapters]
    # A pause in each file, read back from the cache as pairs: 900-903 s, then 2700-2703 s.
    assert [c[0] for c in second.chapters] == [0.0, 902.5, 2702.5]
