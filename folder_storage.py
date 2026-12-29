"""Virtual meeting folders: one local transactional catalogue; never touch meeting files."""
from contextlib import contextmanager, closing
from dataclasses import dataclass
from pathlib import Path
import re
import sqlite3
import unicodedata
import uuid


class FolderError(ValueError):
    pass


def _text(value, label, limit):
    if (not isinstance(value, str) or not value.strip() or len(value) > limit
            or value in {".", ".."} or any(c in '/\\:<>"|?*' or ord(c) < 32 for c in value)):
        raise FolderError("Недопустимое значение: " + label)
    return value


def _name(value):
    if not isinstance(value, str):
        raise FolderError("Введите название папки.")
    return _text(unicodedata.normalize("NFC", value.strip()), "название папки", 100)


@dataclass(frozen=True)
class Folder:
    id: str
    name: str
    parent: str | None


@dataclass
class FolderSnapshot:
    folders: dict
    assignments: dict
    selected: str | None

    def path(self, folder_id):
        parts = []
        while folder_id is not None:
            node = self.folders[folder_id]
            parts.append(node.name)
            folder_id = node.parent
        return " / ".join(reversed(parts))


class FolderStore:
    """IDs (not user names) form a virtual tree. Absent assignment means root."""
    def __init__(self, data_dir):
        self.path = Path(data_dir) / "kiwi-folders.sqlite3"

    @contextmanager
    def _transaction(self, write):
        if not self.path.exists() and not write:
            yield None
            return
        try:
            if write:
                self.path.parent.mkdir(parents=True, exist_ok=True)
            for suffix in ("", "-journal", "-wal", "-shm"):
                if Path(str(self.path) + suffix).is_symlink():
                    raise FolderError("Файл каталога не должен быть ссылкой.")
            uri = self.path.absolute().as_uri() + ("?mode=rwc" if write else "?mode=ro")
            with closing(sqlite3.connect(uri, uri=True, timeout=4)) as db, db:
                db.execute("PRAGMA trusted_schema=OFF")
                db.execute("PRAGMA foreign_keys=ON")
                db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
                version = db.execute("PRAGMA user_version").fetchone()[0]
                if not version and write and not db.execute("SELECT 1 FROM sqlite_master LIMIT 1").fetchone():
                    db.execute("CREATE TABLE folders(id TEXT PRIMARY KEY NOT NULL, name TEXT NOT NULL, parent TEXT REFERENCES folders(id))")
                    db.execute("CREATE TABLE assignments(meeting TEXT PRIMARY KEY NOT NULL, folder TEXT NOT NULL REFERENCES folders(id))")
                    db.execute("CREATE TABLE selection(slot INTEGER PRIMARY KEY CHECK(slot=1), folder TEXT REFERENCES folders(id) ON DELETE SET NULL)")
                    db.execute("PRAGMA user_version=1")
                elif version != 1:
                    raise FolderError("Неизвестный формат каталога папок. Данные не изменены.")
                if db.execute("SELECT 1 FROM sqlite_master WHERE type IN ('trigger','view') LIMIT 1").fetchone():
                    raise FolderError("Некорректная структура каталога папок.")
                yield db
        except (sqlite3.Error, OSError) as exc:
            raise FolderError("Не удалось прочитать или сохранить каталог папок: " + str(exc)) from exc

    @staticmethod
    def _read(db):
        if db is None:
            return FolderSnapshot({}, {}, None)
        folders = {i: Folder(i, n, p) for i, n, p in db.execute("SELECT id,name,parent FROM folders")}
        assignments = dict(db.execute("SELECT meeting,folder FROM assignments"))
        selections = list(db.execute("SELECT slot,folder FROM selection"))
        seen, done = set(), set()
        for i, node in folders.items():
            if (not isinstance(i,str) or not re.fullmatch("[a-f0-9]{32}",i) or _name(node.name) != node.name
                    or node.parent is not None and node.parent not in folders):
                raise FolderError("Повреждён каталог папок.")
            key = node.parent, node.name.casefold()
            if key in seen:
                raise FolderError("Повторяющиеся имена папок в каталоге.")
            seen.add(key)
            chain, p = set(), i
            while p is not None and p not in done:
                if p in chain or p not in folders:
                    raise FolderError("Нарушена иерархия папок.")
                chain.add(p)
                p = folders[p].parent
            done.update(chain)
        for k, f in assignments.items():
            _text(k, "запись", 255)
            if f not in folders:
                raise FolderError("Нарушена привязка встречи к папке.")
        if any(s != 1 or (f is not None and f not in folders) for s,f in selections):
            raise FolderError("Нарушена настройка выбранной папки.")
        return FolderSnapshot(folders, assignments, selections[0][1] if selections else None)

    def snapshot(self):
        with self._transaction(False) as db:
            return self._read(db)

    def folder_for(self, meeting_key):
        return self.snapshot().assignments.get(_text(meeting_key, "запись", 255))

    @staticmethod
    def _require(s, i):
        if i not in s.folders:
            raise FolderError("Папка не найдена.")
        return s.folders[i]

    def _target(self, s, parent, name, ignore=None):
        if parent is not None:
            self._require(s, parent)
        if any(f.id != ignore and f.parent == parent and f.name.casefold() == name.casefold() for f in s.folders.values()):
            raise FolderError("В этом месте уже есть папка с таким названием.")

    def create(self, name, parent=None):
        name = _name(name)
        i = uuid.uuid4().hex
        with self._transaction(True) as db:
            self._target(self._read(db), parent, name)
            db.execute("INSERT INTO folders VALUES(?,?,?)", (i,name,parent))
        return i

    def rename(self, folder_id, name):
        name = _name(name)
        with self._transaction(True) as db:
            s = self._read(db)
            node = self._require(s, folder_id)
            self._target(s, node.parent, name, folder_id)
            db.execute("UPDATE folders SET name=? WHERE id=?", (name,folder_id))

    def move(self, folder_id, parent):
        with self._transaction(True) as db:
            s = self._read(db)
            node = self._require(s, folder_id)
            self._target(s, parent, node.name, folder_id)
            p = parent
            while p is not None:
                if p == folder_id:
                    raise FolderError("Нельзя переместить папку в себя или в её подпапку.")
                p = s.folders[p].parent
            db.execute("UPDATE folders SET parent=? WHERE id=?", (parent,folder_id))

    def assign(self, meeting_key, folder_id):
        _text(meeting_key, "запись", 255)
        with self._transaction(True) as db:
            s = self._read(db)
            if folder_id is None:
                db.execute("DELETE FROM assignments WHERE meeting=?", (meeting_key,))
            else:
                self._require(s, folder_id)
                db.execute("INSERT OR REPLACE INTO assignments VALUES(?,?)",(meeting_key,folder_id))

    def select(self, folder_id):
        with self._transaction(True) as db:
            s = self._read(db)
            if folder_id is not None:
                self._require(s, folder_id)
            db.execute("INSERT OR REPLACE INTO selection VALUES(1,?)",(folder_id,))

    def delete(self, folder_id):
        with self._transaction(True) as db:
            s = self._read(db)
            self._require(s,folder_id)
            if any(f.parent == folder_id for f in s.folders.values()) or folder_id in s.assignments.values():
                raise FolderError("Можно удалить только пустую папку. Сначала перенесите встречи и подпапки.")
            db.execute("DELETE FROM folders WHERE id=?", (folder_id,))
