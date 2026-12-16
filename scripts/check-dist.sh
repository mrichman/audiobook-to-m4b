#!/bin/sh
# Check the package in dist/ as users will get it: uv.lock matches
# pyproject.toml, the wheel holds exactly the package's files, and the wheel,
# installed on its own in a fresh environment, imports every module and runs.
# After `uv build` (which builds the wheel from the sdist, so the sdist is
# checked too); `just dist-check`, CI and the release workflow run it.
set -eu

wheels=$(ls dist/*.whl)
if [ "$(printf '%s\n' "$wheels" | wc -l)" -ne 1 ]; then
    echo "error: expected one wheel in dist/, found: $wheels" >&2
    exit 1
fi
wheel=$wheels

echo "== uv.lock is current"
uv lock --check

echo "== $wheel holds the package's files, and only those"
uv run --frozen check-wheel-contents \
    --package src/audiobook_to_m4b --toplevel audiobook_to_m4b "$wheel"

# A fresh environment with nothing but the wheel and its dependencies.
installed() { uv run --isolated --no-project --python 3.15 --with "$wheel" "$@"; }

echo "== every module imports"
installed python -I -c '
import importlib, pkgutil, audiobook_to_m4b as pkg
names = [m.name for m in pkgutil.walk_packages(pkg.__path__, "audiobook_to_m4b.")
         if not m.name.endswith("__main__")]
for name in names:
    importlib.import_module(name)
print(f"{len(names)} modules")'

echo "== the command runs"
installed audiobook-to-m4b --version
installed audiobook-to-m4b --help > /dev/null
installed audiobook-to-m4b --completion zsh > /dev/null
echo "ok"
