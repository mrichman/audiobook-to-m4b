# syntax=docker/dockerfile:1
#
# audiobook-to-m4b with FFmpeg. Whisper (narration titles, credit matching)
# is not included.
#
#   docker build -t audiobook-to-m4b .
#   docker run --rm -v "$PWD":/books audiobook-to-m4b --dry-run
#
# Check the image's FFmpeg against the test suite:
#   docker build --target test .

ARG PYTHON_VERSION=3.15
ARG UV_VERSION=0.13.8
# Static FFmpeg builds (amd64 and arm64). Debian's FFmpeg 7.1 writes MP3 in
# .m4b (--audio copy) with a wrong length, which the checks then refuse.
ARG FFMPEG_VERSION=9.1

FROM ghcr.io/astral-sh/uv:${UV_VERSION} AS uv
FROM mwader/static-ffmpeg:${FFMPEG_VERSION} AS ffmpeg

# Python and FFmpeg: what both the tests and the final image run on.
FROM python:${PYTHON_VERSION}-slim AS base
COPY --from=ffmpeg /ffmpeg /ffprobe /usr/local/bin/
ENV PYTHONUNBUFFERED=1

# The program in a virtual environment at /app/.venv, from the lockfile.
FROM python:${PYTHON_VERSION}-slim AS build
COPY --from=uv /uv /bin/uv
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never
WORKDIR /app
COPY pyproject.toml uv.lock README.md LICENSE ./
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --locked --no-dev --no-install-project --no-editable
COPY src ./src
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --locked --no-dev --no-editable

# docker build --target test .
FROM base AS test
COPY --from=uv /uv /bin/uv
ENV UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never
WORKDIR /app
COPY pyproject.toml uv.lock README.md LICENSE ./
COPY src ./src
COPY tests ./tests
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --locked \
    && uv run --no-sync pytest -p no:cacheprovider

FROM base
COPY --from=build /app/.venv /app/.venv
ENV PATH=/app/.venv/bin:$PATH
# The program keeps its config, logs, failure record and lookup cache under
# $HOME. Any user may run the image (docker run --user), so HOME is writable
# by all; mount a volume on it to keep those between runs.
ENV HOME=/home/abook
RUN mkdir -p -m 1777 "$HOME" "$HOME/.config" "$HOME/.local/state" /books
WORKDIR /books
ENTRYPOINT ["audiobook-to-m4b"]
