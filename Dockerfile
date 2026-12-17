# syntax=docker/dockerfile:1
#
# audiobook-to-m4b with FFmpeg. Whisper (narration titles, credit matching)
# is in the "whisper" target only.
#
#   docker build -t audiobook-to-m4b .
#   docker build --target whisper -t audiobook-to-m4b:whisper .
#   docker run --rm -v "$PWD":/books audiobook-to-m4b --dry-run
#
# Check the image's FFmpeg against the test suite:
#   docker build --target test .

# The versions are written in the FROM lines, not ARGs, so Dependabot can
# propose updates to them. Each is pinned by digest as well, so a tag that's
# moved (or a registry that's been tampered with) can't change what's built;
# Dependabot updates the tag and the digest together.
FROM ghcr.io/astral-sh/uv:0.13.17@sha256:8378047194bd6f361220fb1a9af9cebb3f348ae967f2c7d5997d47fc3dd64fe9 AS uv
# Static FFmpeg builds (amd64 and arm64). Debian's FFmpeg 7.1 writes MP3 in
# .m4b (--audio copy) with a wrong length, which the checks then refuse.
FROM mwader/static-ffmpeg:9.1@sha256:dd09509d8c2152bfa601c8c20e3dd166bde906d37951b9f7e8bbd922267f5ac9 AS ffmpeg

# Python and FFmpeg: what both the tests and the final image run on.
FROM python:3.15-slim@sha256:b70a7fb3e60ceaf202ec9643be7d05cfddd334840ec58c54cda64242d743e41d AS base
COPY --from=ffmpeg /ffmpeg /ffprobe /usr/local/bin/
ENV PYTHONUNBUFFERED=1

# The program in a virtual environment at /app/.venv, from the lockfile.
FROM python:3.15-slim@sha256:b70a7fb3e60ceaf202ec9643be7d05cfddd334840ec58c54cda64242d743e41d AS build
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
COPY scripts ./scripts
COPY CHANGELOG.md ./
COPY man ./man
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --locked \
    && uv run --no-sync pytest -p no:cacheprovider --cov --cov-report=term

# The image: the program, Python and FFmpeg.
FROM base AS app
COPY --from=build /app/.venv /app/.venv
ENV PATH=/app/.venv/bin:$PATH
# The program keeps its config, logs, failure record and lookup cache under
# $HOME. Any user may run the image (docker run --user), so HOME is writable
# by all; mount a volume on it to keep those between runs.
ENV HOME=/home/abook
RUN mkdir -p -m 1777 "$HOME" "$HOME/.config" "$HOME/.local/state" /books
WORKDIR /books
ENTRYPOINT ["audiobook-to-m4b"]

# OpenAI Whisper in a virtual environment of its own, on PyTorch's CPU-only
# wheels (the CUDA ones are gigabytes larger and need no GPU here).
FROM python:3.15-slim@sha256:b70a7fb3e60ceaf202ec9643be7d05cfddd334840ec58c54cda64242d743e41d AS whisper-build
COPY --from=uv /uv /bin/uv
ENV UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never
COPY docker/whisper-requirements.txt docker/whisper-overrides.txt /tmp/
RUN --mount=type=cache,target=/root/.cache/uv \
    uv venv /opt/whisper \
    && uv pip install --python /opt/whisper/bin/python \
        -r /tmp/whisper-requirements.txt --override /tmp/whisper-overrides.txt \
        --index-url https://download.pytorch.org/whl/cpu \
        --extra-index-url https://pypi.org/simple --index-strategy unsafe-best-match

# docker build --target whisper: the image with Whisper too, for
# --chapter-titles narration and matching an Audible edition by its opening
# credits. The model is downloaded to $HOME/.cache/whisper on first use.
FROM app AS whisper
COPY --from=whisper-build /opt/whisper /opt/whisper
RUN ln -s /opt/whisper/bin/whisper /usr/local/bin/whisper

# The default target: the image without Whisper.
FROM app
