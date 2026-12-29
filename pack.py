"""Package the locked Windows runtime without modifying the source checkout."""
from pathlib import Path, PurePosixPath
import argparse
import hashlib
import json
import re
import shutil
import struct
import zipfile

ROOT=Path(__file__).resolve().parent
PYTHON_SHA='009d6bf7e3b2ddca3d784fa09f90fe54336d5b60f0e0f305c37f400bf83cfd3b'
QT_FILES={'__init__.py','QtCore.pyd','QtGui.pyd','QtWidgets.pyd','QtSvg.pyd','Qt6Core.dll','Qt6Gui.dll','Qt6Widgets.dll','Qt6Svg.dll','pyside6.abi3.dll','qwindows.dll','qoffscreen.dll','qsvg.dll','qico.dll','qsvgicon.dll','qmodernwindowsstyle.dll','qt.conf'}
APP_FILES=['main.py','engine.py','audio.py','storage.py','model_integrity.py','model_manifest.json','review_asr.py','review_ui.py','summary_templates.py','speaker_names.py','speaker_identity.py','folder_storage.py','folder_ui.py','kiwi.ico','logo.svg','README.md','RESEARCH.md','NOTICE.md','LGPL-3','GPL-3','requirements-win-lock.txt','wheel-manifest.json','BUILD.md','control-check-dark.svg','control-check-light.svg','control-chevron-down-dark.svg','control-chevron-down-light.svg','control-chevron-up-dark.svg','control-chevron-up-light.svg']


def digest(path):
    with path.open('rb') as f:return hashlib.file_digest(f,'sha256').hexdigest()


def check_input(work):
    entries=json.loads((ROOT/'wheel-manifest.json').read_text('utf8'))
    expected={entry['filename']:entry for entry in entries}
    paths={p.name:p for p in (work/'wheels').glob('*.whl')}
    if set(expected)!=set(paths):raise ValueError('wheel closure differs from lock manifest')
    for name,p in paths.items():
        entry=expected[name]
        if p.stat().st_size!=entry['size'] or digest(p)!=entry['sha256']:raise ValueError('wheel hash mismatch: '+name)
    python=work/'python.zip'
    if digest(python)!=PYTHON_SHA:raise ValueError('embedded Python hash mismatch')
    return [python,*[paths[n] for n in sorted(paths)]]


def should_include(name):
    if name.startswith('PySide6/'):
        n=PurePosixPath(name).name
        if not (n in QT_FILES or n.upper().startswith(('LICENSE','COPYING','NOTICE','THIRDPARTY')) or n.lower().startswith(('msvcp','vcruntime','concrt','pyside6.','libcrypto','libssl')) or name.startswith('PySide6/support')):return False
    if 'portaudio-binaries/' in name and not (name.endswith('64bit.dll') or PurePosixPath(name).name.upper().startswith(('LICENSE','NOTICE','COPYING'))):return False
    return '/tests/' not in name and not name.endswith(('.lib','.h','.pyi'))


def extract(path, runtime):
    with zipfile.ZipFile(path) as z:
        for info in z.infolist():
            name=info.filename
            rel=PurePosixPath(name)
            if rel.is_absolute() or '..' in rel.parts or '\\' in name or ':' in name or ((info.external_attr>>16)&0o170000)==0o120000:raise ValueError('unsafe package member: '+name)
            if info.is_dir() or not should_include(name):continue
            target=runtime.joinpath(*rel.parts);target.parent.mkdir(parents=True,exist_ok=True)
            if target.exists():
                # No ambiguous wheel overwrite; identical files may be shared.
                h=hashlib.sha256()
                with z.open(info) as inp:
                    while b:=inp.read(1024*1024):h.update(b)
                if target.stat().st_size!=info.file_size or digest(target)!=h.hexdigest():raise ValueError('conflicting package member: '+name)
                continue
            with z.open(info) as inp,target.open('xb') as out:shutil.copyfileobj(inp,out)


def package(work,release,version):
    work,release=Path(work).resolve(),Path(release).resolve()
    if not re.fullmatch(r'\d+\.\d+\.\d+(?:-[A-Za-z0-9.-]+)?',version):raise ValueError('invalid version')
    runtime=work/'dist'/'runtime';release.mkdir(parents=True,exist_ok=True)
    portable=release/f'Kiwi-Portable-{version}.zip'
    if runtime.exists() or portable.exists():raise FileExistsError('Refusing to overwrite an existing payload or archive')
    inputs=check_input(work);runtime.mkdir(parents=True)
    for path in inputs:extract(path,runtime)
    for f in (runtime/'PySide6').glob('*.dll'):
        if f.name.lower().startswith(('msvcp','concrt','vcruntime')):
            dest=runtime/f.name
            if not dest.exists():shutil.copy2(f,dest)
    shutil.copy2(work/'loop.dll',runtime/'loop.dll')
    shutil.copy2(work/'Kiwi.exe',runtime.parent/'Kiwi.exe')
    for f in APP_FILES:shutil.copy2(ROOT/f,runtime/f)
    shutil.copytree(ROOT/'licenses',runtime/'licenses')
    # Native GUI subsystem; compiled launcher input is left untouched.
    exe=runtime.parent/'Kiwi.exe'
    with exe.open('r+b') as out:
        out.seek(60);offset=struct.unpack('<I',out.read(4))[0];out.seek(offset+24+68);out.write(struct.pack('<H',2))
    def info(name):
        x=zipfile.ZipInfo(name,(1980,1,1,0,0,0));x.compress_type=zipfile.ZIP_DEFLATED;x.external_attr=0o644<<16;return x
    with zipfile.ZipFile(portable,'x',zipfile.ZIP_DEFLATED,compresslevel=5) as z:
        z.writestr(info('Kiwi/portable'),b'')
        for path in sorted(runtime.parent.rglob('*')):
            if path.is_file():
                with path.open('rb') as inp,z.open(info('Kiwi/'+path.relative_to(runtime.parent).as_posix()),'w',force_zip64=True) as out:shutil.copyfileobj(inp,out)
    with zipfile.ZipFile(portable) as z:
        if z.testzip() is not None:raise ValueError('package CRC failed')
    print(portable)


if __name__=='__main__':
    parser=argparse.ArgumentParser();parser.add_argument('--workdir',type=Path,required=True);parser.add_argument('--release-dir',type=Path,required=True);parser.add_argument('--version',required=True);args=parser.parse_args();package(args.workdir,args.release_dir,args.version)
