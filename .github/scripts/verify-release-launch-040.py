"""Native entry-point and real 0.3.0→0.4.0 Setup upgrade on disposable CI."""
import hashlib,json,os,pathlib,re,subprocess,sys,time,winreg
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


def verify_payload_hashes(actual,expected):
    """Compare every shipped hash, including .pyc already present in wheels.

    An in-place upgrade can leave ordinary interpreter-generated caches from
    the earlier launch. Allow only *additional* CPython 3.11 cache files whose
    exact source path is shipped. Never remove a shipped path from comparison.
    """
    missing=set(expected)-set(actual)
    changed={name for name in set(expected)&set(actual) if expected[name]!=actual[name]}
    assert not missing and not changed,(sorted(missing),sorted(changed))
    extras=set(actual)-set(expected)
    for name in extras:
        path=pathlib.PurePosixPath(name)
        match=re.fullmatch(r'(.+)\.cpython-311(?:\.opt-[12])?\.pyc',path.name)
        assert path.parts[0]=='runtime' and path.parent.name=='__pycache__' and match,name
        source=(path.parent.parent/(match.group(1)+'.py')).as_posix()
        assert source in expected,('Unexpected cache for absent source',name)
    return len(expected),len(extras)


def prepare(root):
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
    # Legacy enabled provider must be harmless in 0.4.0. No user secret/URL.
    (root/'settings.json').write_text(json.dumps({'auto':0,'remote':True,'days':0,
        'url':'https://example.test/never-send','model':'synthetic-legacy',
        'asr_engine':'zipformer'}),encoding='utf8')
    return meeting


def launch(directory,root,meeting,version, *, use_default_portable=False):
    before=manifest(meeting)
    settings=(root/'settings.json').read_bytes()
    exe=directory/'Kiwi.exe'
    pyw=directory/'runtime'/'pythonw.exe'
    assert exe.is_file() and pyw.is_file()
    assert f'VERSION = "{version}"' in (directory/'runtime'/'main.py').read_text('utf8')
    old={q.pid for q in psutil.process_iter()}
    start=time.time()
    env=dict(os.environ,KIWI_DATA=str(root),QT_QPA_PLATFORM='offscreen')
    if use_default_portable:
        assert root==directory/'Data' and (directory/'portable').is_file()
        env.pop('KIWI_DATA',None)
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
            if q is not None and (root/'running.lock').is_file():
                if (root/'running.lock').read_text(encoding='utf8').splitlines()[0]==str(q.pid):
                    break
            time.sleep(.2)
        assert q is not None and (root/'running.lock').is_file()
        assert (root/'running.lock').read_text(encoding='utf8').splitlines()[0]==str(q.pid)
        time.sleep(2.5)
        assert q.is_running()
        assert manifest(meeting)==before
        assert list(root.glob('20*/meeting.json'))==[meeting/'meeting.json']
        assert not list((root/'models').glob('*'))
        # Valid legacy file remains on disk; active settings are sanitized by
        # storage.load_settings (independent no-network regression).
        assert (root/'settings.json').read_bytes()==settings
        print(version,'actual launcher / legacy text, audio, settings and protocol retained / no download PASS',flush=True)
    finally:
        if q is not None and q.is_running():
            q.terminate();q.wait(timeout=15)
    assert manifest(meeting)==before


p_root=portable/'Data'
p_meeting=prepare(p_root)
launch(portable,p_root,p_meeting,'0.4.0',use_default_portable=True)


if not portable_only:
    assert os.environ.get('GITHUB_ACTIONS')=='true' and os.environ.get('RUNNER_ENVIRONMENT')=='github-hosted', 'Setup smoke only on a disposable GitHub-hosted Windows runner'
    assert work.parent==pathlib.Path(os.environ['RUNNER_TEMP']).resolve()
    install=work/'installed-setup'
    assert not install.exists()
    key=r'Software\Microsoft\Windows\CurrentVersion\Uninstall\Kiwi'
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER,key):raise AssertionError('Refusing to overwrite an existing installation')
    except FileNotFoundError:pass

    def install_setup(exe,version):
        # NSIS /D must be the final argument; it accepts unquoted paths including spaces.
        command=subprocess.list2cmdline([str(exe),'/S'])+' /D='+str(install)
        result=subprocess.run(command,check=True,timeout=180,creationflags=subprocess.CREATE_NO_WINDOW)
        assert result.returncode==0
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER,key) as k:
            assert winreg.QueryValueEx(k,'DisplayVersion')[0]==version
            assert pathlib.Path(winreg.QueryValueEx(k,'UninstallString')[0].strip('"')).resolve()==install/'Uninstall.exe'

    prior=work/'previous-setup.exe'
    assert sha(prior)=='08a15437b3f86e6f965db637b92a0a58ae95c5d5ef27636e7206d12bde194cb5'
    install_setup(prior,'0.3.0')
    root=work/'launch-profile-setup-upgrade'
    meeting=prepare(root)
    preserved=manifest(meeting)
    old_settings=(root/'settings.json').read_bytes()
    launch(install,root,meeting,'0.3.0')
    install_setup(work/'release'/'Kiwi-Setup-0.4.0.exe','0.4.0')
    actual=manifest(install)
    assert actual.pop('Uninstall.exe')
    expected=manifest(work/'verify-setup')
    assert expected.pop('Uninstall.exe')
    print('Upgrade payload:',verify_payload_hashes(actual,expected),'shipped files / generated caches',flush=True)
    assert manifest(meeting)==preserved and (root/'settings.json').read_bytes()==old_settings
    launch(install,root,meeting,'0.4.0')
    launch(install,root,meeting,'0.4.0')
    assert manifest(meeting)==preserved and (root/'settings.json').read_bytes()==old_settings
    print('Actual isolated 0.3.0 -> 0.4.0 Setup update and repeat launch PASS',flush=True)
