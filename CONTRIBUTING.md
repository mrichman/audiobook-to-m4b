# Contributing

Bug reports, fixes and new features are welcome. For anything larger than a
small fix, open an issue first so we can agree on the approach;
[BACKLOG.md](BACKLOG.md) lists what's planned.

## Set up

You need [uv](https://docs.astral.sh/uv/), FFmpeg 9.1 or newer, and
optionally [just](https://github.com/casey/just).

```sh
git clone https://github.com/mrichman/audiobook-to-m4b
cd audiobook-to-m4b
just sync        # .venv with the package and the dev tools, and the git hooks
```

The hooks check lint and formatting before each commit, and run CI's quick
checks (lint, both type checkers, the tests that need no FFmpeg, the workflow
audit) before each push, in about 4 seconds. Without just: `uv sync`, then
`git config core.hooksPath .githooks`.

`just` lists the other recipes. The README's
[Development](README.md#development) section explains the layout of the code.

## Before you open a pull request

- `just check` passes: ruff, basedpyright, zizmor on the workflows, and the
  tests. `just test-fast` runs the tests that need no FFmpeg in about a second,
  and `just watch` reruns them each time you save.
  It also runs ty, a second type checker, which CI requires too.
- `just test-ft` passes: the suite on free-threaded Python, where threads
  really run at once. State that threads share (a cache, a record, a set of
  running processes) changes only under a lock, with a test in
  `tests/test_free_threading.py` that starts many threads on it at once, and a
  new dependency must not turn the GIL back on (`test_the_gil_stays_off`).
- `just cov` passes: coverage (of branches) doesn't drop below `fail_under` in
  `pyproject.toml`. If your tests raise it, raise `fail_under` to match.
- A parser of names or text (folder names, titles, timestamps) has a property
  test in `tests/test_properties.py` as well as examples.
- A test leaves the program as it found it, whatever order the tests run in
  (a random one each time). Change a setting, the environment or the working
  folder with `monkeypatch`, which undoes it; the suite fails a test that
  leaves one changed. A value a run sets up for itself (from main(), or a cache
  a run fills) goes in `RESET_EACH_TEST` in `tests/conftest.py`, and the
  program puts back what it changes for a while (the output streams, the cores
  shared by parallel builds) however it ends.
- New behavior has a test. Tests that run FFmpeg are marked
  `@pytest.mark.ffmpeg` (the suite fails one that isn't); logic that only
  reads what ffprobe says can use the `fake_media` fixture and stay fast.
- Code and tests are type-checked (basedpyright's recommended mode, and ty), so
  annotate everything; a test's fixture parameters take the types in
  `tests/conftest.py` (`run_main: RunMain`, `fake_media: FakeMedia`, ...), and
  a test builds its options with `make_options(...)`.
- A change users would notice has a line under "Unreleased" in
  [CHANGELOG.md](CHANGELOG.md).
- A new or changed option: run `just man` to update the man page.
- The README says how to use anything new; it's also the docs site.

Commit messages: a short subject in the imperative ("Add --deep to the
audit"), then a paragraph on what changed and why if it isn't obvious.

## Reporting a bug

Use the bug report form, and include the output of
`audiobook-to-m4b --version` and of the failing command with `--debug`.
Security problems go through [SECURITY.md](SECURITY.md) instead.
