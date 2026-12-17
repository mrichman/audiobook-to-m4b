# Arguments reach commands as "$@", so names with spaces stay whole.
set positional-arguments

image := "audiobook-to-m4b"

# List the recipes
default:
    @just --list

# Create .venv with the package and dev tools, and turn on the git hooks
sync:
    uv sync
    git config core.hooksPath .githooks

# Run the program, e.g. `just run ~/Downloads/"Author - Title" --dry-run`
run *args:
    uv run audiobook-to-m4b "$@"

# Run the tests (needs ffmpeg); extra arguments go to pytest
test *args:
    uv run pytest "$@"

# Run the tests on free-threaded Python (3.15t, no GIL), in .venv-ft; uv fetches that Python if needed
test-ft *args:
    UV_PROJECT_ENVIRONMENT=.venv-ft uv run --frozen --python 3.15t --no-group docs pytest "$@"

# Run only the tests that need no FFmpeg (under a second)
test-fast *args:
    uv run pytest -m "not ffmpeg" "$@"

# The patterns match whole paths, hence the **/: pytest-watcher's default,
# *.py, matches nothing with watchdog 7.

# Rerun the tests that need no FFmpeg each time a .py file is saved; extra arguments go to pytest
watch *args:
    uv run ptw --now --clear --patterns '**/*.py' --ignore-patterns '**/.venv/**' . -m "not ffmpeg" "$@"

# Run the tests and report coverage: missing lines here, the full report in htmlcov/
cov *args:
    uv run pytest --cov --cov-report=term-missing --cov-report=html "$@"

# Lint and check formatting
lint:
    uv run ruff check
    uv run ruff format --check

# Check types with basedpyright, then with ty
typecheck:
    uv run basedpyright
    uv run ty check

# Fix lint findings that can be fixed automatically, and format
fmt:
    uv run ruff check --fix
    uv run ruff format

# Audit the GitHub workflows (zizmor; set GH_TOKEN for its online checks too)
workflows:
    uv run zizmor .github

# Everything CI runs
check: lint typecheck workflows test

# Lint before each commit and run CI's quick checks before each push (.githooks)
hooks:
    git config core.hooksPath .githooks

# Make a fake library and downloads folder in DIR to try the program on
sample-library dir:
    uv run python scripts/sample_library.py "$1"

# Write the man page, man/audiobook-to-m4b.1, from the options
man:
    uv run python scripts/manpage.py

# Serve the docs site at http://localhost:8000, rebuilt as files change
docs:
    uv run zensical serve

# Build the docs site into site/
docs-build:
    uv run zensical build --clean

# Build the wheel and sdist into dist/
build:
    uv build

# Build the wheel and sdist afresh, and check them as users will get them
dist-check:
    rm -rf dist
    uv build
    scripts/check-dist.sh

# Install this checkout as the `audiobook-to-m4b` command
install:
    uv tool install --reinstall .

# Build the Docker image for this machine, e.g. `just docker-build --platform linux/amd64`
docker-build *args:
    docker build -t {{ image }} "$@" .

# Build the image with Whisper (for --chapter-titles narration) as audiobook-to-m4b:whisper
docker-build-whisper *args:
    docker build --target whisper -t {{ image }}:whisper "$@" .

# Run the test suite inside the image, against its FFmpeg
docker-test *args:
    docker build --target test "$@" .

# Build for amd64 and arm64 and push, e.g. `just docker-push ghcr.io/you/audiobook-to-m4b:0.1.0`
docker-push tag:
    docker buildx build --platform linux/amd64,linux/arm64 -t "$1" --push .

# Run the image with DIR mounted at /books, as you, e.g. `just docker-run ~/Downloads "Author - Title" -n`
docker-run dir *args:
    #!/bin/sh
    set -eu
    dir=$(cd "$1" && pwd)
    shift
    tty=""
    [ -t 0 ] && [ -t 1 ] && tty="-t"
    exec docker run --rm -i $tty --user "$(id -u):$(id -g)" -v "$dir":/books {{ image }} "$@"

# Date the changelog's Unreleased notes, set the version, commit and tag, e.g. `just release 0.2.0`
release version:
    #!/bin/sh
    set -eu
    if [ -n "$(git status --porcelain)" ]; then
        echo "commit or stash your changes first" >&2; exit 1
    fi
    if [ "$(git branch --show-current)" != main ]; then
        echo "release from main" >&2; exit 1
    fi
    just check
    python3 scripts/changelog.py release "$1"
    uv version "$1"
    git commit -q -m "Release $1" pyproject.toml uv.lock CHANGELOG.md
    git tag -a "v$1" -m "audiobook-to-m4b $1"
    echo
    echo "Tagged v$1. To publish to ghcr.io (and PyPI, if PYPI_PUBLISH is set) and make the GitHub release:"
    echo "  git push origin main v$1"

# Remove build output and caches
clean:
    rm -rf dist .pytest_cache .ruff_cache htmlcov .coverage
    find . -name __pycache__ -type d -not -path './.venv/*' -prune -exec rm -rf {} +
