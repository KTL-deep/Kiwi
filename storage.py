"""Durable local recording metadata, deterministic recovery and safe settings."""
from datetime import datetime
from pathlib import Path
import json
import math
import os
import re
import stat
import uuid

ACTIVE = {'starting', 'recording', 'stopping', 'processing'}
RECOVERABLE = ACTIVE | {'pending', 'error'}
RAW_FILES = ('mic.raw', 'app.raw')


class OperationCancelled(Exception):
    """Cooperative job cancellation, never a forced audio-capture stop."""


def _atomic_bytes(path, data):
    path = Path(path)
    if path.is_symlink():
        raise OSError('Refusing to overwrite a symbolic link')
    tmp = path.with_name('.'+path.name+'.'+uuid.uuid4().hex+'.tmp')
    try:
        with tmp.open('xb') as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
        # POSIX directory durability; on Windows fsync of the newly written
        # file plus atomic replace protects against process crashes. Never
        # fall back to truncating the destination file in-place.
        if os.name != 'nt':
            flags = os.O_RDONLY | getattr(os, 'O_DIRECTORY', 0)
            fd = os.open(path.parent, flags)
            try:
                os.fsync(fd)
            finally:
                os.close(fd)
    finally:
        if tmp.exists():
            tmp.unlink()


def read(path):
    p = Path(path)
    if p.is_symlink():
        raise OSError('Refusing to read a symbolic link')
    if not p.exists():
        return {}
    value = json.loads(p.read_bytes().decode('utf-8-sig'))
    if not isinstance(value, dict):
        raise ValueError(f'Некорректный формат {p.name}')
    return value


def _backup_path(path):
    return path.with_name(path.name + '.bak')


def preserve_corrupt(path):
    path = Path(path)
    if path.is_symlink():
        raise OSError('Refusing to read a symbolic link')
    if not path.is_file():
        return None
    dest = path.with_name(path.name + '.corrupt-' + uuid.uuid4().hex[:12])
    _atomic_bytes(dest, path.read_bytes())
    return dest


def write(path, data, *, backup=True):
    """Atomic durable JSON; previous parseable generation stays as .bak.

    If the old generation is corrupt, preserve its bytes rather than making it
    the good backup. Unique temp names avoid collision on interrupted writes.
    """
    path = Path(path)
    if not isinstance(data, dict):
        raise ValueError('JSON record must be an object')
    encoded = json.dumps(data, ensure_ascii=False, allow_nan=False).encode('utf-8')
    if backup and path.is_file():
        try:
            read(path)
        except (ValueError, UnicodeError):
            preserve_corrupt(path)
        else:
            _atomic_bytes(_backup_path(path), path.read_bytes())
    _atomic_bytes(path, encoded)


_SETTINGS_VALIDATORS = {
    'theme': lambda x: type(x) is int and 0 <= x <= 2,
    'auto': lambda x: type(x) is int and 0 <= x <= 2,
    'days': lambda x: type(x) is int and 0 <= x <= 3650,
    'speakers': lambda x: type(x) is int and -1 <= x <= 14,
    'dict': lambda x: isinstance(x, str) and len(x) <= 200_000,
    'color': lambda x: isinstance(x, str) and re.fullmatch(r'#[0-9A-Fa-f]{6}', x) is not None,
    'remote': lambda x: type(x) is bool,
    'url': lambda x: isinstance(x, str) and len(x) <= 2048,
    'model': lambda x: isinstance(x, str) and len(x) <= 250,
    'asr_engine': lambda x: isinstance(x, str) and x in ('zipformer','gigaam_v3'),
}


def _validate_settings(d):
    if not isinstance(d, dict):
        return {}, True
    out = dict(d)
    invalid = False
    for k, check in _SETTINGS_VALIDATORS.items():
        if k in out and not check(out[k]):
            out.pop(k)
            invalid = True
    if out.get('speakers') == 0:
        out['speakers'] = -1
    # Cloud summary is archived. Valid old settings are not rewritten during
    # load; these obsolete provider fields are removed from active memory and
    # will not be carried forward into a later explicit settings save.
    out['remote'] = False
    for field in ('url', 'model', 'key', 'api_key', 'token', 'bearer', 'provider'):
        out.pop(field, None)
    return out, invalid


def load_settings(root):
    """Recover preferences while disabling risky automatic actions on damage.

    Returns (settings, visible warning). A valid backup is used only as a
    recovery source; old bytes remain available. Lack of write permission does
    not prevent opening the local library in the safe default mode.
    """
    path = Path(root) / 'settings.json'
    if not path.exists():
        return {}, ''
    damaged = False
    former_cloud = False
    try:
        raw = read(path)
        former_cloud = raw.get('remote') is True
        data, damaged = _validate_settings(raw)
    except (OSError, ValueError, UnicodeError):
        data, damaged = {}, True
        try:
            data, _ = _validate_settings(read(_backup_path(path)))
        except (OSError, ValueError, UnicodeError):
            pass
    if not damaged:
        return data, ('Облачное саммари временно отключено. Используется локальная модель.' if former_cloud else '')
    data.update(auto=0, remote=False, days=0)
    warning = 'Настройки повреждены. Автозапись и автоудаление отключены; саммари работает локально. Проверьте настройки.'
    try:
        preserve_corrupt(path)
        write(path, data, backup=False)
    except OSError:
        warning += ' Не удалось сохранить восстановленные настройки.'
    return data, warning


def raw_duration(folder):
    """Never modify an incomplete PCM stream; ignore a final half sample."""
    n = 0
    for name in RAW_FILES:
        p = Path(folder) / name
        try:
            if p.is_file() and not p.is_symlink():
                n = max(n, p.stat().st_size // 2)
        except OSError:
            continue
    return n / 16000


def has_raw(folder, *, nonempty=True):
    for name in RAW_FILES:
        p=Path(folder)/name
        try:
            if p.is_file() and not p.is_symlink() and (not nonempty or p.stat().st_size >= 2):
                return True
        except OSError:
            pass
    return False


def _valid_meeting(d):
    if not isinstance(d, dict) or not isinstance(d.get('title'), str) or not isinstance(d.get('date'), str):
        return False
    try:
        datetime.fromisoformat(d['date'])
    except ValueError:
        return False
    for k in ('rows', 'notes'):
        if not isinstance(d.get(k), list):
            return False
        for row in d[k]:
            if not isinstance(row,(list,tuple)) or len(row)!=3 or type(row[0]) not in (int,float) or not math.isfinite(row[0]) or row[0]<0 or not isinstance(row[1],str) or not isinstance(row[2],str):
                return False
    if 'duration' in d and (type(d['duration']) not in (int,float) or not math.isfinite(d['duration']) or d['duration']<0):
        return False
    return True


def _recover_generation(path):
    candidates = [_backup_path(path), path.with_suffix('.tmp')]
    candidates.extend(path.parent.glob('.'+path.name+'.*.tmp'))
    valid = []
    for candidate in candidates:
        if not candidate.is_file() or candidate.is_symlink():
            continue
        try:
            d = read(candidate)
            if _valid_meeting(d):
                valid.append((candidate.stat().st_mtime_ns, d))
        except (OSError, ValueError, UnicodeError):
            continue
    return max(valid, key=lambda x:x[0])[1] if valid else None


def _recording_date(folder):
    try:
        return datetime.strptime(folder.name[:15], '%Y%m%d-%H%M%S').isoformat()
    except ValueError:
        try:
            return datetime.strptime(folder.name[:8], '%Y%m%d').isoformat()
        except ValueError:
            return datetime.fromtimestamp(folder.stat().st_ctime).isoformat()


def reconcile_recordings(root):
    """Call only before opening a recording on the single-instance lock.

    Older orphan raw files and interrupted manifests become visible pending
    meetings. Existing tracks are never renamed, padded, truncated or deleted.
    A second scan is idempotent and completed meetings are untouched.
    """
    root = Path(root)
    restored = 0
    issues = 0
    for folder in sorted(root.glob('20*')):
        try:
            if not folder.is_dir() or folder.is_symlink() or folder.resolve().parent != root.resolve():
                continue
            if not re.match(r'^20\d{6}', folder.name):
                continue
            path = folder / 'meeting.json'
            if not path.is_file() and not has_raw(folder, nonempty=False) and not _backup_path(path).is_file() and not path.with_suffix('.tmp').is_file():
                continue
            corrupted = False
            try:
                d = read(path)
                if not _valid_meeting(d):
                    raise ValueError('invalid meeting')
            except (OSError, ValueError, UnicodeError):
                corrupted = True
                d = _recover_generation(path)
                if path.is_file():
                    preserve_corrupt(path)
                if d is None:
                    d = {'title':'Восстановленная запись', 'date':_recording_date(folder), 'rows':[], 'notes':[]}
            state = d.get('recording_state')
            if not corrupted and state not in ACTIVE:
                # Legacy completed or pending meetings keep exact state; only
                # set missing duration when resuming via App.open_item.
                continue
            d['duration'] = max(d.get('duration',0), raw_duration(folder))
            d['recording_state'] = 'pending' if has_raw(folder) else 'error'
            d['pending'] = True
            d['recovery_error'] = ('Обнаружена прерванная запись; исходные дорожки сохранены.' if has_raw(folder)
                                   else 'Запись была прервана до появления аудио.')
            write(path,d,backup=not corrupted)
            restored += 1
        except (OSError, ValueError, UnicodeError):
            issues += 1
    return restored, issues


def save_revision(folder, data):
    """Retain previous transcript+summary without duplicating raw audio."""
    if not data.get('rows') and not data.get('summary'):
        return None
    revisions = Path(folder) / 'revisions'
    revisions.mkdir(exist_ok=True)
    dest = revisions / (datetime.now().strftime('%Y%m%d-%H%M%S-')+uuid.uuid4().hex[:8]+'.json')
    write(dest, data, backup=False)
    return dest.name


TRASH_DIR = '.kiwi-trash'


def is_completed_meeting(data):
    """Only a validated completed meeting may leave the archive."""
    if not _valid_meeting(data) or data.get('pending') is True:
        return False
    state = data.get('recording_state')
    if state == 'completed':
        return data.get('pending') is False
    # Older versions did not write the explicit recording state.
    return state is None and data.get('pending') is False and 'duration' in data


def _not_reparse(path):
    info=path.lstat()
    if stat.S_ISLNK(info.st_mode) or getattr(info,'st_file_attributes',0) & getattr(stat,'FILE_ATTRIBUTE_REPARSE_POINT',0x400):
        raise OSError('Символическая ссылка или точка повторной обработки недопустима')
    return info


def _direct_recording(parent, folder):
    parent=Path(parent).resolve(strict=True)
    folder=Path(folder)
    if folder.parent.resolve(strict=True)!=parent or not re.match(r'^20\d{6}(?:$|[-_])',folder.name):
        raise ValueError('Выберите запись из локального архива Kiwi')
    candidate=parent/folder.name
    if not stat.S_ISDIR(_not_reparse(candidate).st_mode) or candidate.resolve(strict=True).parent!=parent:
        raise OSError('Недопустимый каталог записи')
    metadata=candidate/'meeting.json'
    if not stat.S_ISREG(_not_reparse(metadata).st_mode):
        raise OSError('Недопустимый файл встречи')
    data=read(metadata)
    if not is_completed_meeting(data):raise ValueError('Можно перемещать только завершённые записи')
    return candidate,data


def completed_recording(root,folder):
    return _direct_recording(Path(root).resolve(strict=True),folder)[1]


def _trash_root(root,*,create=False):
    root=Path(root).resolve(strict=True)
    trash=root/TRASH_DIR
    if not os.path.lexists(trash):
        if not create:return None
        trash.mkdir()
    if not stat.S_ISDIR(_not_reparse(trash).st_mode) or trash.resolve(strict=True).parent!=root:
        raise OSError('Недопустимый каталог корзины')
    return trash


def move_recording_to_trash(root,folder):
    """Rename one validated directory on the same volume; never delete audio.

    The archive and trash are beneath the single-instance local data root. A
    pre-existing destination (including a broken symlink) is never overwritten.
    No copy/delete fallbacks: a locked directory or rename failure leaves the
    original meeting untouched.
    """
    root=Path(root).resolve(strict=True)
    original,_=_direct_recording(root,folder)
    trash=_trash_root(root,create=True)
    dest=trash/original.name
    if os.path.lexists(dest):raise FileExistsError('Такая запись уже находится в корзине')
    os.rename(original,dest)
    return dest


def trashed_recordings(root):
    trash=_trash_root(root)
    if trash is None:return []
    meetings=[]
    for folder in sorted(trash.iterdir(),reverse=True):
        try:meetings.append(_direct_recording(trash,folder))
        except (OSError,ValueError,TypeError,UnicodeError):continue
    return meetings


def restore_recording(root,folder):
    root=Path(root).resolve(strict=True)
    trash=_trash_root(root)
    if trash is None:raise ValueError('Корзина пуста')
    original,_=_direct_recording(trash,folder)
    dest=root/original.name
    if os.path.lexists(dest):raise FileExistsError('Запись с таким именем уже есть в архиве. Данные не изменены.')
    os.rename(original,dest)
    return dest
