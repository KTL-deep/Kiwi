"""A local history of names explicitly chosen by the user, not speaker identities."""
import json
from pathlib import Path
import uuid

from storage import _atomic_bytes
from summary_templates import (_file_info, _pairs, _text, TemplateCorrupt, TemplateUnsupported)

MAX_NAMES = 100
MAX_NAME_CHARS = 80
_MAX_BYTES = 64 * 1024


def _name(value):
    return _text(value, "Имя спикера", MAX_NAME_CHARS, False)


def _read(path):
    info = _file_info(path)
    if info is None:
        return None
    if info.st_size > _MAX_BYTES:
        raise TemplateCorrupt("Список имён слишком большой.")
    raw = path.read_bytes()
    if len(raw) > _MAX_BYTES:
        raise TemplateCorrupt("Список имён слишком большой.")
    try:
        doc = json.loads(raw.decode("utf-8-sig"), object_pairs_hook=_pairs)
    except (UnicodeError, ValueError, RecursionError) as exc:
        raise TemplateCorrupt("Список имён повреждён.") from exc
    if type(doc) is not dict or type(doc.get("schema")) is not int:
        raise TemplateCorrupt("Неизвестный формат списка имён.")
    if doc["schema"] != 1:
        raise TemplateUnsupported("Список имён создан другой версией Kiwi. Файл оставлен без изменений.")
    if set(doc) != {"schema", "names"} or type(doc["names"]) is not list or len(doc["names"]) > MAX_NAMES:
        raise TemplateCorrupt("Некорректный список имён.")
    names = []
    seen = set()
    for value in doc["names"]:
        try:
            n = _name(value)
        except ValueError as exc:
            raise TemplateCorrupt("Некорректное имя в списке.") from exc
        if n != value or n.casefold() in seen:
            raise TemplateCorrupt("Некорректный или дублированный список имён.")
        names.append(n)
        seen.add(n.casefold())
    return names, raw


class SpeakerNames:
    """Most recently explicitly used names; never inferred from audio or meetings."""

    def __init__(self, root):
        self.root = Path(root)
        self.path = self.root / "speaker_names.json"
        self.backup = self.root / "speaker_names.json.bak"
        self.warning = ""

    def _state(self):
        self.warning = ""
        broken = False
        try:
            primary = _read(self.path)
        except TemplateCorrupt:
            primary = None
            broken = True
        if primary is not None:
            return primary[0], primary[1], "primary"
        try:
            previous = _read(self.backup)
        except TemplateCorrupt as exc:
            raise ValueError("Список имён и резервная копия повреждены. Файлы оставлены без изменений.") from exc
        if previous is not None:
            self.warning = "Использована предыдущая копия списка имён."
            return previous[0], previous[1], "broken" if broken else "backup"
        if broken:
            raise ValueError("Список имён повреждён. Файл оставлен без изменений.")
        return [], None, "empty"

    def list_names(self):
        names, _, _ = self._state()
        return list(names)

    def remember(self, name):
        name = _name(name)
        names, old_raw, origin = self._state()
        updated = [name, *(n for n in names if n.casefold() != name.casefold())][:MAX_NAMES]
        if updated == names:
            return
        if not self.root.is_dir():
            raise OSError("Папка локальных данных недоступна.")
        raw = json.dumps(dict(schema=1, names=updated), ensure_ascii=False,
                         allow_nan=False, separators=(",", ":")).encode("utf-8")
        if len(raw) > _MAX_BYTES:
            raise ValueError("Достигнут лимит объёма списка имён.")
        p = _file_info(self.path)
        _file_info(self.backup)
        if origin == "primary":
            if p is None or self.path.read_bytes() != old_raw:
                raise ValueError("Список имён изменился. Откройте редактор заново.")
            _atomic_bytes(self.backup, old_raw)
        elif origin == "broken":
            if p is None or p.st_size > _MAX_BYTES:
                raise ValueError("Повреждённый список слишком большой или изменился. Он оставлен без изменений.")
            damaged = self.path.read_bytes()
            if len(damaged) > _MAX_BYTES:
                raise ValueError("Повреждённый список слишком большой. Он оставлен без изменений.")
            _atomic_bytes(self.root / ("speaker_names.json.corrupt-" + uuid.uuid4().hex), damaged)
        elif p is not None:
            raise ValueError("Список имён изменился. Откройте редактор заново.")
        _atomic_bytes(self.path, raw)
        self.warning = ""
