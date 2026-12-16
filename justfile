# Arguments reach commands as "$@", so names with spaces stay whole.
set positional-arguments

image := "audiobook-to-m4b"

# List the recipes
default:
    @just --list

# Create .venv with the package and dev tools
sync:
    uv sync

# Run the program, e.g. `just run ~/Downloads/"Author - Title" --dry-run`
run *args:
    uv run audiobook-to-m4b "$@"

# Run the tests (needs ffmpeg); extra arguments go to pytest
test *args:
    uv run pytest "$@"

# Lint and check formatting
lint:
    uv run ruff check
    uv run ruff format --check

# Check types
typecheck:
    uv run basedpyright

# Fix lint findings that can be fixed automatically, and format
fmt:
    uv run ruff check --fix
    uv run ruff format

# Everything CI runs
check: lint typecheck test

# Build the wheel and sdist into dist/
build:
    uv build

# Install this checkout as the `audiobook-to-m4b` command
install:
    uv tool install --reinstall .

# Build the Docker image for this machine, e.g. `just docker-build --platform linux/amd64`
docker-build *args:
    docker build -t {{ image }} "$@" .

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

# Remove build output and caches
clean:
    rm -rf dist .pytest_cache .ruff_cache
    find . -name __pycache__ -type d -not -path './.venv/*' -prune -exec rm -rf {} +
