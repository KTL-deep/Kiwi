# Kiwi build and verification

A complete Windows runtime is locked to CPython 3.11.9 and nine exact PyPI Windows x64 wheels in `requirements-win-lock.txt` / `wheel-manifest.json`. Both the downloader and `pack.py` independently verify each artifact's SHA-256; the manifest records official wheel filenames, sizes and URLs. The runtime has no global Python, model server or admin dependency. Use a disposable Linux x64 build environment with Python 3.11, pip, Zig 0.13.0 and NSIS 3.11. The tracked ICO is the approved source asset; do not regenerate it with an arbitrary host Qt version.

```
KIWI_VERSION=0.3.0 KIWI_RELEASE_DIR="/absolute/empty/output" bash build.sh
```

The script uses a new private temporary directory and refuses to replace an already existing artifact. It compiles the native launcher and WASAPI DLL, packages the exact dependency closure and produces Portable ZIP and user-scope NSIS Setup, with checksums. ZIP member order and timestamps are fixed; the script pins native Zig version but does not yet claim byte-identical native builds across different NSIS/compiler host environments. Verify the archive/installer payloads and store the SHA-256 with the exact source commit.

For **Windows QA only**, `pack.py --workdir ... --release-dir ... --version 0.3.0` also accepts `python.zip`, nine locked wheels under `wheels/`, and native `Kiwi.exe`/`loop.dll` compiled from this exact C source. Reusing verified previous native binaries is a candidate-only test procedure only when C source and icon are unchanged; it is not evidence that the full new source build was reproduced. For a Windows NSIS compiler, supply `/DBUILD_DIST_PATTERN=C:\\path\\dist\\*` (Windows wildcard path) instead of the Linux wildcard. Use a disposable profile with `KIWI_DATA` pointing to an empty test directory; never run installer tests over the owner's actual profile. Setup registers ordinary user shortcuts and uninstall state, so use a disposable VM/runner for actual setup/uninstall.

Model downloads are not bundled; pinned archive SHA and each extracted dependency SHA/size live in `engine.py` and `model_manifest.json`. On-disk corruption is rejected; bad bytes are retained under `.corrupt-*` during repair. This is separate from application distribution trust.

Neither this source nor a SHA256SUMS file establishes an Authenticode publisher identity. No silent auto-updater or new signing identity is provisioned in this change. The 0.3.0 release retains the existing application licensing status, third-party notices and exact-source distribution. This does not grant a new application license. Verify each exact build and review third-party terms before redistribution. See `NOTICE.md` and the included notices. Test-only changes are never published automatically.
