#!/usr/bin/env bash
# Linux x86_64, Python 3.11+, NSIS, Zig 0.13.0. Use a fresh build directory.
set -eu
mkdir -p ../release /tmp/w
curl -fsSL https://www.python.org/ftp/python/3.11.9/python-3.11.9-embed-amd64.zip -o /tmp/python.zip
echo '009d6bf7e3b2ddca3d784fa09f90fe54336d5b60f0e0f305c37f400bf83cfd3b  /tmp/python.zip' | sha256sum -c
python -m pip download -d /tmp/w --platform win_amd64 --only-binary=:all: --python-version 311 -r requirements.txt
python icon.py
zig cc -target x86_64-windows-gnu -O2 -shared loop.c -lole32 -luuid -o /tmp/loop.dll
zig cc -target x86_64-windows-gnu -O2 launch.c kiwi.rc -o /tmp/Kiwi.exe
python pack.py
makensis setup.nsi
