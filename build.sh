#!/usr/bin/env bash
# Linux x86_64; Python 3.11, NSIS 3.11, Zig 0.13.0. No ambient wheel cache.
set -euo pipefail
ROOT="$(cd -- "$(dirname -- "$0")" && pwd -P)"
cd -- "$ROOT"
VERSION="${KIWI_VERSION:-0.2.0-alpha}"
RELEASE="${KIWI_RELEASE_DIR:-$ROOT/../release}"
mkdir -p -- "$RELEASE"
RELEASE="$(cd -- "$RELEASE" && pwd -P)"
[[ "$VERSION" =~ ^[0-9]+\.[0-9]+\.[0-9]+(-[A-Za-z0-9.-]+)?$ ]]
[[ ! -e "$RELEASE/Kiwi-Portable-$VERSION.zip" && ! -e "$RELEASE/Kiwi-Setup-$VERSION.exe" ]] || { echo 'Refusing to overwrite release artifacts' >&2; exit 1; }
python -c 'import sys; assert sys.version_info[:2]==(3,11), "Use Python 3.11"'
[[ "$(zig version)" == 0.13.0 ]]
[[ "$(makensis -VERSION)" == v3.11* ]]
WORK="$(mktemp -d "${TMPDIR:-/tmp}/kiwi-build.XXXXXXXX")"
trap 'rm -rf -- "$WORK"' EXIT
mkdir -p -- "$WORK/wheels"
curl -fsSL https://www.python.org/ftp/python/3.11.9/python-3.11.9-embed-amd64.zip -o "$WORK/python.zip"
printf '%s  %s\n' '009d6bf7e3b2ddca3d784fa09f90fe54336d5b60f0e0f305c37f400bf83cfd3b' "$WORK/python.zip" | sha256sum -c
python -m pip download --index-url https://pypi.org/simple --require-hashes --no-deps --only-binary=:all: --implementation cp --python-version 311 --abi cp311 --platform win_amd64 -d "$WORK/wheels" -r requirements-win-lock.txt
# kiwi.ico is the reviewed, tracked visual asset. No unpinned host Qt generator.
zig cc -target x86_64-windows-gnu -O2 -shared loop.c -lole32 -luuid -o "$WORK/loop.dll"
zig cc -target x86_64-windows-gnu -O2 launch.c kiwi.rc -o "$WORK/Kiwi.exe"
python pack.py --workdir "$WORK" --release-dir "$RELEASE" --version "$VERSION"
makensis -DBUILD_DIST_PATTERN="$WORK/dist/*" -DRELEASE_DIR="$RELEASE" -DKIWI_VERSION="$VERSION" setup.nsi
(cd -- "$RELEASE" && sha256sum "Kiwi-Portable-$VERSION.zip" "Kiwi-Setup-$VERSION.exe" > "SHA256SUMS-$VERSION.txt")
