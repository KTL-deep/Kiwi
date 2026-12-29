"""Pinned model bytes, safe downloads and repair of interrupted installations."""
from pathlib import Path, PurePosixPath
import hashlib
import json
import os
import shutil
import tarfile
import tempfile
import threading
import urllib.request
import uuid
import zipfile

MANIFEST = json.loads(Path(__file__).with_name('model_manifest.json').read_text('utf-8'))
_CACHE = {}
_LOCK = threading.RLock()


def expected(item):
    url, digest, names = item
    names = list(names)
    if 'llama-cli.exe' in names:
        names.extend(n for n in MANIFEST if n.lower().endswith('.dll'))
    # Fail closed if a new model is added without a reviewed byte manifest.
    if not names or len(names) != len(set(names)) or any(n not in MANIFEST for n in names):
        raise ValueError('Не зарегистрированы контрольные суммы модели')
    return {n: MANIFEST[n] for n in names}


def intact(path, info, *, force=False):
    try:
        path = Path(path)
        size, digest = info
        if path.is_symlink() or not path.is_file():
            return False
        before = path.stat()
        if before.st_size != size or size <= 0:
            return False
        key=(str(path.resolve()),before.st_size,before.st_mtime_ns,before.st_ctime_ns,before.st_ino)
        with _LOCK:
            if not force and _CACHE.get(key) == digest:
                return True
        h=hashlib.sha256()
        with path.open('rb') as f:
            while block:=f.read(1024*1024):h.update(block)
        after=path.stat()
        if (after.st_size,after.st_mtime_ns,after.st_ctime_ns,after.st_ino)!=(before.st_size,before.st_mtime_ns,before.st_ctime_ns,before.st_ino):
            return False
        if h.hexdigest()!=digest:
            return False
        with _LOCK:
            if len(_CACHE)>256:_CACHE.clear()
            _CACHE[key]=digest
        return True
    except (OSError,ValueError):
        return False


def _unexpected_dll(models, outputs):
    if 'llama-cli.exe' not in outputs:
        return False
    try:
        return any(p.name.lower().endswith('.dll') and p.name not in outputs for p in models.iterdir())
    except OSError:
        return True


def ready(models, items, *, force=False):
    models=Path(models)
    if models.is_symlink():return False
    try:
        for item in items:
            outputs=expected(item)
            if _unexpected_dll(models,outputs):return False
            if not all(intact(models/name,info,force=force) for name,info in outputs.items()):return False
        return True
    except (ValueError,OSError):
        return False


def _write_member(source, dest, length):
    """Never extract unknown paths or exceed a pinned output size."""
    with dest.open('xb') as f:
        remaining=length
        while remaining:
            b=source.read(min(1024*1024,remaining))
            if not b:raise ValueError('Модель повреждена: неполный файл')
            f.write(b);remaining-=len(b)
        if source.read(1):raise ValueError('Модель повреждена: неверный размер')
        f.flush();os.fsync(f.fileno())


def _stage(archive, directory, item, outputs):
    url, digest, names=item
    seen=set()
    if url.endswith('.bz2'):
        with tarfile.open(archive,'r:bz2') as arc:
            for m in arc:
                name=PurePosixPath(m.name).name
                if name not in outputs:continue
                if not m.isfile() or name in seen or m.size!=outputs[name][0]:
                    raise ValueError('Неверная структура архива модели')
                seen.add(name)
                with arc.extractfile(m) as src:_write_member(src,directory/name,m.size)
    elif url.endswith('.zip'):
        with zipfile.ZipFile(archive) as z:
            for m in z.infolist():
                name=PurePosixPath(m.filename).name
                if name not in outputs:continue
                if m.is_dir() or name in seen or m.file_size!=outputs[name][0]:
                    raise ValueError('Неверная структура архива модели')
                seen.add(name)
                with z.open(m) as src:_write_member(src,directory/name,m.file_size)
    else:
        if len(outputs)!=1:raise ValueError('Неверный формат модели')
        name=next(iter(outputs));seen.add(name);os.replace(archive,directory/name)
    if seen!=set(outputs) or not all(intact(directory/n,info,force=True) for n,info in outputs.items()):
        raise ValueError('Не совпали контрольные суммы компонентов модели')


def download(models, items, progress, *, opener=urllib.request.urlopen):
    models=Path(models)
    models.mkdir(parents=True,exist_ok=True)
    if models.is_symlink():raise OSError('Каталог моделей не должен быть ссылкой')
    for i,item in enumerate(items):
        url,digest,names=item;outputs=expected(item)
        if _unexpected_dll(models,outputs) and (models/'llama-cli.exe').exists():
            raise ValueError('Неизвестные DLL в каталоге моделей. Проверьте каталог перед запуском локального саммари.')
        if ready(models,[item],force=True):continue
        # Worst-case space for the archive + verified expanded payload. Direct
        # downloads are renamed, not duplicated. Preserve previous bad files
        # rather than silently deleting them (repair files are user-visible).
        expanded=sum(v[0] for v in outputs.values())
        required=expanded*(2 if url.endswith(('.bz2','.zip')) else 1)+64*1024**2
        if shutil.disk_usage(models).free<required:
            raise OSError('Недостаточно места для безопасной загрузки и проверки модели')
        with tempfile.TemporaryDirectory(dir=models,prefix='.kiwi-download-') as td:
            directory=Path(td);archive=directory/'download.bin';h=hashlib.sha256()
            with opener(url,timeout=90) as r, archive.open('xb') as out:
                # No credentials are sent to the model host. URLs and hashes
                # are fixed in the application; corrupted/truncated responses
                # are never installed.
                while b:=r.read(1024**2):
                    h.update(b);out.write(b)
                    if out.tell()>expanded*2+32*1024**2:
                        raise ValueError('Слишком большой файл модели')
                    progress(f'Загрузка {i+1}/{len(items)} · {out.tell()//1048576} МБ')
                out.flush();os.fsync(out.fileno())
            if h.hexdigest()!=digest:
                raise ValueError('Не совпала контрольная сумма '+names[0])
            _stage(archive,directory,item,outputs)
            for name,info in outputs.items():
                dest=models/name
                if dest.is_symlink() or (dest.exists() and not dest.is_file()):
                    raise OSError('Небезопасный путь файла модели')
                if intact(dest,info,force=True):continue
                bad=None
                if dest.exists():
                    bad=dest.with_name(name+'.corrupt-'+uuid.uuid4().hex[:12])
                    os.replace(dest,bad)
                try:
                    os.replace(directory/name,dest)
                except OSError:
                    if bad is not None and not dest.exists():os.replace(bad,dest)
                    raise
            if not ready(models,[item],force=True):raise ValueError('Модель не прошла итоговую проверку')
