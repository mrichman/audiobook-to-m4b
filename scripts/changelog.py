"""CHANGELOG.md for releases.

    python3 scripts/changelog.py release 0.2.0   # "Unreleased" becomes "0.2.0 - <today>"
    python3 scripts/changelog.py notes 0.2.0     # that version's notes, for the GitHub release

Only the standard library, so the release workflow can run it with any Python.
"""

import datetime
import re
import sys
from pathlib import Path

CHANGELOG = Path(__file__).resolve().parent.parent / "CHANGELOG.md"
REPO = "https://github.com/mrichman/audiobook-to-m4b"
HEADING = re.compile(r"^## (?P<name>\S+)(?: - (?P<date>\S+))?[ \t]*$", re.MULTILINE)


def sections(text: str) -> list[tuple[str, int, int]]:
    """(name, start of its body, end of its body) for each '## ' section."""
    found = list(HEADING.finditer(text))
    return [
        (m["name"], m.end(), found[i + 1].start() if i + 1 < len(found) else len(text))
        for i, m in enumerate(found)
    ]


def release(version: str) -> None:
    text = CHANGELOG.read_text(encoding="utf-8")
    secs = sections(text)
    if any(name == version for name, _, _ in secs):
        sys.exit(f"{CHANGELOG.name} already has a section for {version}")
    unreleased = next((s for s in secs if s[0] == "Unreleased"), None)
    if not unreleased or not text[unreleased[1] : unreleased[2]].strip():
        sys.exit(f"{CHANGELOG.name}: write what changed under '## Unreleased' first")
    _, body_start, _ = unreleased
    today = datetime.date.today().isoformat()
    text = text[:body_start] + f"\n\n## {version} - {today}" + text[body_start:]
    CHANGELOG.write_text(text, encoding="utf-8")


def notes(version: str) -> str:
    text = CHANGELOG.read_text(encoding="utf-8")
    secs = sections(text)
    names = [name for name, _, _ in secs]
    if version not in names:
        sys.exit(f"{CHANGELOG.name} has no section for {version}")
    i = names.index(version)
    _, start, end = secs[i]
    body = text[start:end].strip()
    if not body:
        sys.exit(f"{CHANGELOG.name}: the section for {version} is empty")
    older = next((n for n in names[i + 1 :] if n != "Unreleased"), None)
    link = f"{REPO}/compare/v{older}...v{version}" if older else f"{REPO}/commits/v{version}"
    return f"{body}\n\n**Full changelog:** {link}\n"


def main() -> None:
    if len(sys.argv) != 3 or sys.argv[1] not in ("release", "notes"):
        sys.exit(__doc__)
    if sys.argv[1] == "release":
        release(sys.argv[2])
    else:
        sys.stdout.write(notes(sys.argv[2]))


if __name__ == "__main__":
    main()
