"""Write man/audiobook-to-m4b.1 from the command-line options (`just man`).

The options' sections come from argparse (argparse-manpage); exit status,
environment, files and see-also are added here. tests/test_cli.py checks
that the committed page is current.
"""

import os
import sys
from pathlib import Path

from argparse_manpage.manpage import Manpage  # pyright: ignore[reportMissingTypeStubs]  # untyped

from audiobook_to_m4b.options import build_parser

OUT = Path(__file__).parent.parent / "man" / "audiobook-to-m4b.1"

EXTRA = r"""
.SH EXIT STATUS
.TP
.B 0
Done; with \-\-batch or \-\-audit, every book was.
.TP
.B 1
Something couldn't be done: a book or item failed (the others were still
done), or ffmpeg or ffprobe is missing.
.TP
.B 2
Bad options or config file values, or the folder doesn't exist.
.TP
.B 75
Another run is already working on the same folders; nothing was done.
Try again later. With \-\-quiet, the status is 0 instead.
.TP
.B 130
Interrupted (Ctrl\-C or SIGTERM); partial files are removed.
.SH ENVIRONMENT
.TP
.B ABS_TOKEN
The Audiobookshelf API token, if \-\-abs\-token isn't given.
.TP
.B AUDIOBOOK_TO_M4B_DEBUG
Set to anything to show each external command, as \-\-debug does.
.SH FILES
.TP
.I ~/.config/audiobook\-to\-m4b.toml
Defaults for any option, by its long name with underscores
(output_dir = "~/Audiobooks"); options on the command line override them.
\-\-config names another file.
.TP
.I ~/.local/state/audiobook\-to\-m4b/
Build logs, the record of failed books, the Audible lookup and
\-\-deep caches, each file's packet lengths and silences (so a
\-\-dry\-run and the real run after it read the audio once), and in
.IR locks/ ,
the runs in progress and the folders each is working on.
.SH SEE ALSO
.BR ffmpeg (1),
.BR ffprobe (1)
.PP
https://github.com/mrichman/audiobook\-to\-m4b
"""


def render() -> str:
    columns = os.environ.get("COLUMNS")
    os.environ["COLUMNS"] = "80"  # argparse wraps help to the terminal's width
    try:
        page = Manpage(build_parser())
        page.description = "merge audiobook files into one chapterized .m4b"
        page.source = "audiobook-to-m4b"
        page.manual = "User Commands"
        return str(page).rstrip("\n") + "\n" + EXTRA.lstrip("\n")
    finally:  # as it was: the tests render the page in their own process
        if columns is None:
            del os.environ["COLUMNS"]
        else:
            os.environ["COLUMNS"] = columns


def main() -> None:
    OUT.parent.mkdir(exist_ok=True)
    OUT.write_text(render(), encoding="utf-8")
    print(f"wrote {OUT.relative_to(Path.cwd()) if OUT.is_relative_to(Path.cwd()) else OUT}")


if __name__ == "__main__":
    sys.exit(main())
