"""Native entry-point smoke in a disposable profile. Setup runs only on GitHub-hosted CI."""
import hashlib,json,os,pathlib,subprocess,sys,time,winreg
import psutil

work=pathlib.Path(sys.argv[1]).resolve()
portable=work/'verify-portable'/'Kiwi'
assert (portable/'portable').is_file()
assert (portable/'runtime'/'python.exe').resolve()==pathlib.Path(sys.executable).resolve()
portable_only=sys.argv[2:]==['--portable-only']
assert not sys.argv[2:] or portable_only
def sha(p):
    with p.open('rb') as f:return hashlib.file_digest(f,'sha256').hexdigest()
def manifest(root):
    return {p.relative_to(root).as_posix():sha(p) for p in root.rglob('*') if p.is_file()}
def launch(directory,label):
    root=work/('launch-profile-'+label)
    root.mkdir(exist_ok=False)
    meeting=root/'20261229-qa-legacy'
    meeting.mkdir()
    (meeting/'meeting.json').write_text(json.dumps({
        'title':'Synthetic legacy note','date':'2026-12-29T12:00:00',
        'rows':[[0,'Speaker','QA synthetic phrase 12 mm']],
        'notes':[[1,'Me','QA marker']],'pending':False,'duration':2,
        'summary':'Synthetic legacy protocol'},ensure_ascii=False),encoding='utf8')
    (meeting/'mic.raw').write_bytes(b'\x00\x00'*32000)
    (meeting/'app.raw').write_bytes(b'\x00\x00'*32000)
    (root/'settings.json').write_text(json.dumps({'auto':0,'remote':False,'days':0,'asr_engine':'zipformer'}),encoding='utf8')
    before=manifest(meeting)
    exe=directory/'Kiwi.exe'
    pyw=directory/'runtime'/'pythonw.exe'
    assert exe.is_file() and pyw.is_file()
    old={q.pid for q in psutil.process_iter()}
    start=time.time()
    env=dict(os.environ,KIWI_DATA=str(root),QT_QPA_PLATFORM='offscreen')
    proc=subprocess.Popen([str(exe)],cwd=directory,env=env,creationflags=subprocess.CREATE_NO_WINDOW)
    assert proc.wait(timeout=15)==0
    q=None
    try:
        until=time.monotonic()+15
        while time.monotonic()<until:
            for candidate in psutil.process_iter(['pid','exe','create_time']):
                try:
                    if candidate.pid not in old and candidate.info['exe'] and pathlib.Path(candidate.info['exe']).resolve()==pyw.resolve() and candidate.info['create_time']>=start-1:
                        assert q is None or q.pid==candidate.pid
                        q=candidate
                except (psutil.NoSuchProcess,psutil.AccessDenied):
                    continue
            if q is not None and (root/'running.lock').is_file():break
            time.sleep(.2)
        assert q is not None and (root/'running.lock').is_file()
        assert (root/'running.lock').read_text(encoding='utf8').splitlines()[0]==str(q.pid)
        time.sleep(2.5)
        assert q.is_running()
        assert manifest(meeting)==before
        assert list(root.glob('20*/meeting.json'))==[meeting/'meeting.json']
        assert not list((root/'models').glob('*'))
        settings=json.loads((root/'settings.json').read_text(encoding='utf8'))
        assert settings['asr_engine']=='zipformer'
        print(label,'actual launcher / legacy text, audio and protocol retained / no download PASS',flush=True)
    finally:
        if q is not None and q.is_running():
            q.terminate();q.wait(timeout=15)
    assert manifest(meeting)==before
launch(portable,'portable')
if not portable_only:
    assert os.environ.get('GITHUB_ACTIONS')=='true' and os.environ.get('RUNNER_ENVIRONMENT')=='github-hosted', 'Setup smoke only on a disposable GitHub-hosted Windows runner'
    assert work.parent==pathlib.Path(os.environ['RUNNER_TEMP']).resolve()
    install=work/'installed-setup'
    assert not install.exists()
    key=r'Software\Microsoft\Windows\CurrentVersion\Uninstall\Kiwi'
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER,key):raise AssertionError('Refusing to overwrite an existing installation')
    except FileNotFoundError:pass
    exe=work/'release'/'Kiwi-Setup-0.3.0.exe'
    # NSIS /D must be the final argument; it accepts unquoted paths including spaces.
    command=subprocess.list2cmdline([str(exe),'/S'])+' /D='+str(install)
    result=subprocess.run(command,check=True,timeout=180,creationflags=subprocess.CREATE_NO_WINDOW)
    assert result.returncode==0
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER,key) as k:
        assert winreg.QueryValueEx(k,'DisplayVersion')[0]=='0.3.0'
        assert pathlib.Path(winreg.QueryValueEx(k,'UninstallString')[0].strip('"')).resolve()==install/'Uninstall.exe'
    actual=manifest(install)
    assert actual.pop('Uninstall.exe')
    # Packaged tests may have generated __pycache__ in Portable, so compare with
    # pristine independently extracted NSIS payload rather than mutated test dir.
    expected=manifest(work/'verify-setup')
    assert expected.pop('Uninstall.exe')
    assert actual==expected
    launch(install,'setup')
    print('Actual isolated current-user Setup install and launch PASS',flush=True)
