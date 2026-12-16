"""scripts/changelog.py: dating the Unreleased notes, and a version's notes."""

import importlib.util
from pathlib import Path
from types import ModuleType

import pytest

SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "changelog.py"


@pytest.fixture
def changelog(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[ModuleType, Path]:
    spec = importlib.util.spec_from_file_location("changelog", SCRIPT)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    path = tmp_path / "CHANGELOG.md"
    path.write_text(
        "# Changelog\n\nIntro.\n\n## Unreleased\n\n- New thing\n\n## 0.1.0 - 2026-01-01\n\n- Old\n"
    )
    monkeypatch.setattr(mod, "CHANGELOG", path)
    return mod, path


def test_release_dates_the_unreleased_notes(changelog: tuple[ModuleType, Path]):
    mod, path = changelog
    mod.release("0.2.0")
    text = path.read_text()
    assert "## Unreleased\n\n## 0.2.0 - " in text
    notes = mod.notes("0.2.0")
    assert notes.startswith("- New thing\n")
    assert "compare/v0.1.0...v0.2.0" in notes
    # Released once only, and never with empty notes.
    with pytest.raises(SystemExit, match="already has a section"):
        mod.release("0.2.0")
    with pytest.raises(SystemExit, match="write what changed"):
        mod.release("0.3.0")


def test_notes_for_a_missing_version(changelog: tuple[ModuleType, Path]):
    mod, _ = changelog
    with pytest.raises(SystemExit, match=r"no section for 9\.9\.9"):
        mod.notes("9.9.9")


def test_the_real_changelog_is_ready_to_release():
    text = SCRIPT.parent.parent.joinpath("CHANGELOG.md").read_text()
    assert "\n## Unreleased\n" in text
