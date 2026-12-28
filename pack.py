from pathlib import Path
import zipfile, shutil, sys, os

root = Path("/tmp/dist/runtime")
root.mkdir(parents=True, exist_ok=True)
for f in [Path("/tmp/python.zip"), *Path("/tmp/w").glob("*.whl")]:
    if "process_audio" in f.name:
        continue
    with zipfile.ZipFile(f) as z:
        for m in z.namelist():
            if m.startswith("PySide6/"):
                n = m.split("/")[-1]
                if not (
                    n
                    in [
                        "__init__.py",
                        "QtCore.pyd",
                        "QtGui.pyd",
                        "QtWidgets.pyd",
                        "QtSvg.pyd",
                        "Qt6Core.dll",
                        "Qt6Gui.dll",
                        "Qt6Widgets.dll",
                        "Qt6Svg.dll",
                        "pyside6.abi3.dll",
                        "qwindows.dll",
                        "qsvg.dll",
                        "qico.dll",
                        "qsvgicon.dll",
                        "qmodernwindowsstyle.dll",
                        "qt.conf",
                    ]
                    or n.lower().startswith(
                        (
                            "msvcp",
                            "vcruntime",
                            "concrt",
                            "pyside6.",
                            "libcrypto",
                            "libssl",
                        )
                    )
                    or m.startswith("PySide6/support")
                ):
                    continue
            if "portaudio-binaries/" in m and not m.endswith("64bit.dll"):
                continue
            if "/tests/" in m or m.endswith((".lib", ".h", ".pyi")):
                continue
            z.extract(m, root)
for f in (root / "PySide6").glob("*.dll"):
    if f.name.lower().startswith(("msvcp", "concrt", "vcruntime")):
        shutil.copy(f, root)
shutil.copy("/tmp/loop.dll", root)
shutil.copy("/tmp/Kiwi.exe", root.parent)
for f in ["main.py", "engine.py", "audio.py", "kiwi.ico", "logo.svg"]:
    shutil.copy(f, root)
import struct

# Build the Windows GUI subsystem launcher, without a console window.
exe = root.parent / "Kiwi.exe"
with exe.open("r+b") as out:
    out.seek(60)
    offset = struct.unpack("<I", out.read(4))[0]
    out.seek(offset + 24 + 68)
    out.write(struct.pack("<H", 2))
for f in ["README.md", "NOTICE.md", "LGPL-3", "GPL-3"]:
    shutil.copy(f, root)
with zipfile.ZipFile(
    "../release/Kiwi-Portable-0.1.0.zip", "w", zipfile.ZIP_DEFLATED, compresslevel=5
) as z:
    z.writestr("Kiwi/portable", "")
    for f in root.parent.rglob("*"):
        if f.is_file():
            z.write(f, "Kiwi/" + str(f.relative_to(root.parent)))
