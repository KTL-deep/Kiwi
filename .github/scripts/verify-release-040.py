import hashlib,pathlib,subprocess,sys,zipfile
work=pathlib.Path(sys.argv[1]); commit=sys.argv[2]; release=work/'release'
version='0.4.0'
names={f'Kiwi-Portable-{version}.zip', f'Kiwi-Setup-{version}.exe', f'Kiwi-Source-{version}.zip'}
def digest(p):
    with p.open('rb') as f:return hashlib.file_digest(f,'sha256').hexdigest()
assert {p.name for p in release.iterdir() if p.is_file()}==names|{'SHA256SUMS.txt'}
hashes=dict((name,h) for h,name in (line.split() for line in (release/'SHA256SUMS.txt').read_text('ascii').splitlines()))
assert set(hashes)==names and all(digest(release/n)==h for n,h in hashes.items())
with zipfile.ZipFile(release/f'Kiwi-Source-{version}.zip') as z:
    assert z.testzip() is None and z.comment.decode()==commit
    tracked=subprocess.check_output(['git','ls-tree','-r','--name-only',commit],text=True).splitlines()
    actual={x.filename for x in z.infolist() if not x.is_dir()}
    assert actual=={f'Kiwi-{version}/{p}' for p in tracked}
    for path in tracked:
        assert z.read(f'Kiwi-{version}/{path}')==subprocess.check_output(['git','show',f'{commit}:{path}'])
with zipfile.ZipFile(release/f'Kiwi-Portable-{version}.zip') as z:
    assert z.testzip() is None
    for x in z.infolist():
        p=pathlib.PurePosixPath(x.filename);assert p.parts[0]=='Kiwi' and '..' not in p.parts and not p.is_absolute() and '\\' not in x.filename
        assert not any(part.lower() in {'models','.env','settings.json','running.lock','meeting.json','summary_templates.json','speaker_names.json','folders.json','kiwidata','qa-asr'} for part in p.parts)
        if any(part.lower()=='data' for part in p.parts):
            assert p.parts[:5]==('Kiwi','runtime','sherpa_onnx_core-1.12.29.data','data','Scripts') and p.name in {'onnxruntime.dll','sherpa-onnx-c-api.dll','sherpa-onnx-cxx-api.dll'}
    z.extractall(work/'verify-portable')
portable=work/'verify-portable'/'Kiwi'; setup=work/'verify-setup'
def manifest(root):return {p.relative_to(root).as_posix():digest(p) for p in root.rglob('*') if p.is_file()}
p=manifest(portable);s=manifest(setup)
assert p.pop('portable')==hashlib.sha256(b'').hexdigest()
assert s.pop('Uninstall.exe')
assert p==s, (set(p)-set(s),set(s)-set(p))
assert not any(n.lower().endswith(('.raw','.wav','.onnx','.gguf','.pem','.key','.pfx','.p12')) for n in p)
assert len(p)>500 and all(n in p for n in ('Kiwi.exe','runtime/loop.dll','runtime/main.py','runtime/review_asr.py','runtime/review_ui.py','runtime/summary_templates.py','runtime/speaker_names.py','runtime/speaker_identity.py','runtime/folder_storage.py','runtime/folder_ui.py','runtime/model_manifest.json','runtime/licenses/gigaam-v3-MIT.txt','runtime/NOTICE.md','runtime/LGPL-3','runtime/GPL-3','runtime/control-chevron-down-dark.svg'))
assert 'VERSION = "0.4.0"' in (portable/'runtime'/'main.py').read_text('utf8')
# Fail closed if retired provider requests/credentials were accidentally restored
# or if packaging copied stale source. Model download code is a separate module.
active=(portable/'runtime'/'main.py').read_text('utf8')+(portable/'runtime'/'engine.py').read_text('utf8')
assert all(token not in active for token in ('_summary_remote_select','_summary_remote_config','/chat/completions','Authorization','Bearer '))
print(f'Verified {len(p)} payload files, CRC, exact source and 3 checksums')
