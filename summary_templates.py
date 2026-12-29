"""Locally saved summary-selection preferences. Nothing here reads meeting data."""
from copy import deepcopy
import json
from pathlib import Path
import re
import stat
import unicodedata
import uuid

from storage import _atomic_bytes

MAX_NAME_CHARS = 80
MAX_INSTRUCTION_CHARS = 512
MAX_CUSTOM_TEMPLATES = 128
_MAX_STORE_BYTES = 1024 * 1024
_SCHEMA = 1

BUILTIN_NAMES = (
    "Краткое содержание",
    "Подробный конспект",
    "Протокол совещания",
    "Задачи, ответственные и сроки",
    "Принятые решения",
    "Открытые вопросы",
    "Риски",
)
AD_HOC_NAME = "Разовая инструкция"
_RESERVED = frozenset(n.casefold() for n in (*BUILTIN_NAMES, "Свой шаблон", AD_HOC_NAME))
_FIELDS = frozenset(("id", "name", "instruction", "revision", "builtin"))


class TemplateCorrupt(ValueError):
    """Invalid generation; a valid previous generation may still be read."""


class TemplateUnsupported(ValueError):
    """Do not downgrade a store created by a future schema."""


def _text(x, label, maximum, multiline):
    if not isinstance(x, str):
        raise ValueError(f"{label}: требуется текст.")
    x = unicodedata.normalize("NFC", x.replace("\r\n", "\n").replace("\r", "\n")).strip()
    if not x or len(x) > maximum:
        raise ValueError(f"{label}: от 1 до {maximum} символов.")
    for ch in x:
        # Reject invisible format/bidi controls and malformed surrogates.
        # Instruction line breaks and tabs are valid ordinary text.
        if (ch in "\n\t" and multiline):
            continue
        if unicodedata.category(ch).startswith("C") or ch in "\n\t\u2028\u2029":
            raise ValueError(f"{label}: недопустимый управляющий символ.")
    return x


def _name(x):
    v = _text(x, "Название шаблона", MAX_NAME_CHARS, False)
    if v.casefold() in _RESERVED:
        raise ValueError("Название встроенного шаблона зарезервировано.")
    return v


def _instruction(x):
    return _text(x, "Инструкция", MAX_INSTRUCTION_CHARS, True)


def builtin_templates():
    """Fresh immutable-in-practice copies; callers may edit a copy, not the catalog."""
    return [
        dict(id=f"builtin:{i}", name=name, instruction=name, revision=1, builtin=True)
        for i, name in enumerate(BUILTIN_NAMES)
    ]


def ad_hoc_snapshot(instruction):
    return dict(id="adhoc:" + uuid.uuid4().hex, name=AD_HOC_NAME,
                instruction=_instruction(instruction), revision=1, builtin=False)


def checked_snapshot(snapshot):
    """Validate a saved snapshot, independent of the current template catalog."""
    if type(snapshot) is not dict or set(snapshot) != _FIELDS:
        raise ValueError("Некорректный шаблон саммари.")
    ident = snapshot["id"]
    revision = snapshot["revision"]
    builtin = snapshot["builtin"]
    if not isinstance(ident, str) or type(revision) is not int or revision < 1 or revision > 2**31 - 1 or type(builtin) is not bool:
        raise ValueError("Некорректный идентификатор или версия шаблона.")
    if builtin:
        for record in builtin_templates():
            if record["id"] == ident and record == snapshot:
                return record
        raise ValueError("Встроенный шаблон не может быть изменён.")
    if re.fullmatch(r"adhoc:[0-9a-f]{32}", ident):
        expected = dict(id=ident, name=AD_HOC_NAME, instruction=_instruction(snapshot["instruction"]),
                        revision=1, builtin=False)
    elif re.fullmatch(r"custom:[0-9a-f]{32}", ident):
        expected = dict(id=ident, name=_name(snapshot["name"]), instruction=_instruction(snapshot["instruction"]),
                        revision=revision, builtin=False)
    else:
        raise ValueError("Некорректный идентификатор пользовательского шаблона.")
    if expected != snapshot:
        raise ValueError("Некорректные данные шаблона.")
    return expected


def _pairs(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise TemplateCorrupt("Повторяющийся ключ в файле шаблонов.")
        result[key] = value
    return result


def _validate_store(doc):
    if type(doc) is not dict or "schema" not in doc or type(doc["schema"]) is not int:
        raise TemplateCorrupt("Неизвестный формат файла шаблонов.")
    if doc["schema"] != _SCHEMA:
        raise TemplateUnsupported("Файл шаблонов создан другой версией Kiwi. Он оставлен без изменений.")
    if set(doc) != {"schema", "templates"} or type(doc["templates"]) is not list or len(doc["templates"]) > MAX_CUSTOM_TEMPLATES:
        raise TemplateCorrupt("Некорректный список пользовательских шаблонов.")
    records = []
    ids = set()
    names = set()
    for rec in doc["templates"]:
        try:
            checked = checked_snapshot(rec)
        except (ValueError, TypeError) as exc:
            raise TemplateCorrupt("Некорректные данные пользовательского шаблона.") from exc
        if checked["builtin"] or not checked["id"].startswith("custom:"):
            raise TemplateCorrupt("В файле пользовательских шаблонов обнаружен встроенный или разовый шаблон.")
        name = checked["name"].casefold()
        if checked["id"] in ids or name in names:
            raise TemplateCorrupt("В файле шаблонов повторяются идентификаторы или названия.")
        records.append(checked)
        ids.add(checked["id"])
        names.add(name)
    return dict(schema=_SCHEMA, templates=records)


def _file_info(path):
    try:
        s = path.lstat()
    except FileNotFoundError:
        return None
    if not stat.S_ISREG(s.st_mode) or getattr(s, "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400):
        raise OSError("Файл шаблонов не является обычным локальным файлом.")
    return s


def _generation(path):
    info = _file_info(path)
    if info is None:
        return None
    if info.st_size > _MAX_STORE_BYTES:
        raise TemplateCorrupt("Файл шаблонов превышает допустимый объём.")
    raw = path.read_bytes()
    if len(raw) > _MAX_STORE_BYTES:
        raise TemplateCorrupt("Файл шаблонов превышает допустимый объём.")
    try:
        doc = json.loads(raw.decode("utf-8-sig"), object_pairs_hook=_pairs,
                         parse_constant=lambda value: (_ for _ in ()).throw(TemplateCorrupt("Недопустимое число.")))
    except (UnicodeError, ValueError, RecursionError) as exc:
        raise TemplateCorrupt("Файл шаблонов повреждён.") from exc
    return _validate_store(doc), raw


def _encoded(records):
    doc = _validate_store(dict(schema=_SCHEMA, templates=records))
    raw = json.dumps(doc, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode("utf-8")
    if len(raw) > _MAX_STORE_BYTES:
        raise ValueError("Достигнут лимит объёма пользовательских шаблонов.")
    return raw


class TemplateStore:
    """Atomic independent catalog; no automatic recovery writes on read.

    The Kiwi app already locks its data directory for a single active instance.
    Store instances always re-read the current generation for CRUD. Optional
    revision checks reject stale editor actions.
    """

    def __init__(self, root):
        self.root = Path(root)
        self.path = self.root / "summary_templates.json"
        self.backup = self.root / "summary_templates.json.bak"
        self.warning = ""

    def _state(self):
        self.warning = ""
        broken = False
        try:
            primary = _generation(self.path)
        except TemplateCorrupt:
            primary = None
            broken = True
        if primary is not None:
            return primary[0]["templates"], primary[1], "primary"
        try:
            previous = _generation(self.backup)
        except TemplateCorrupt as exc:
            raise TemplateCorrupt("Сохранённые шаблоны и резервная копия недоступны. Файлы оставлены без изменений.") from exc
        if previous is not None:
            self.warning = ("Использована предыдущая копия шаблонов. "
                            "При сохранении повреждённый файл будет отдельно сохранён.")
            return previous[0]["templates"], previous[1], "broken" if broken else "backup"
        if broken:
            raise TemplateCorrupt("Файл шаблонов повреждён, действительной резервной копии нет. Файл оставлен без изменений.")
        return [], None, "empty"

    def list_custom(self):
        records, _, _ = self._state()
        return deepcopy(records)

    def get(self, template_id):
        for rec in builtin_templates():
            if template_id == rec["id"]:
                return rec
        for rec in self.list_custom():
            if template_id == rec["id"]:
                return rec
        raise ValueError("Шаблон не найден.")

    @staticmethod
    def _find(records, template_id, expected_revision):
        if not isinstance(template_id, str) or not re.fullmatch(r"custom:[0-9a-f]{32}", template_id):
            raise ValueError("Встроенный или разовый шаблон нельзя изменить либо удалить.")
        for i, rec in enumerate(records):
            if rec["id"] == template_id:
                if expected_revision is not None and (type(expected_revision) is not int or rec["revision"] != expected_revision):
                    raise ValueError("Шаблон уже изменён. Откройте его заново.")
                return i
        raise ValueError("Шаблон не найден.")

    @staticmethod
    def _unique(records, name, except_id=None):
        if any(rec["id"] != except_id and rec["name"].casefold() == name.casefold() for rec in records):
            raise ValueError("Шаблон с таким названием уже существует.")

    def _save(self, records, old_raw, origin):
        raw = _encoded(records)
        if not self.root.is_dir():
            raise OSError("Папка локальных данных недоступна.")
        # Validate both paths before any writes. A dangling link is unsafe too.
        primary_info = _file_info(self.path)
        _file_info(self.backup)
        if origin == "primary":
            if primary_info is None or self.path.read_bytes() != old_raw:
                raise ValueError("Файл шаблонов изменился. Откройте каталог заново.")
            _atomic_bytes(self.backup, old_raw)
        elif origin == "broken":
            if primary_info is None or primary_info.st_size > _MAX_STORE_BYTES:
                raise ValueError("Повреждённый файл слишком большой или изменился. Он оставлен без изменений.")
            # Keep damaged original and the known-good backup. Never replace
            # that backup with a syntactically valid but schema-invalid object.
            damaged = self.path.read_bytes()
            if len(damaged) > _MAX_STORE_BYTES:
                raise ValueError("Повреждённый файл слишком большой. Он оставлен без изменений.")
            saved = self.root / ("summary_templates.json.corrupt-" + uuid.uuid4().hex)
            _atomic_bytes(saved, damaged)
        elif primary_info is not None:
            raise ValueError("Файл шаблонов изменился. Откройте каталог заново.")
        _atomic_bytes(self.path, raw)
        self.warning = ""

    def create(self, name, instruction):
        name, instruction = _name(name), _instruction(instruction)
        records, raw, origin = self._state()
        if len(records) >= MAX_CUSTOM_TEMPLATES:
            raise ValueError(f"Достигнут лимит: {MAX_CUSTOM_TEMPLATES} шаблонов.")
        self._unique(records, name)
        rec = dict(id="custom:" + uuid.uuid4().hex, name=name, instruction=instruction,
                   revision=1, builtin=False)
        records.append(rec)
        self._save(records, raw, origin)
        return deepcopy(rec)

    def update(self, template_id, name, instruction, expected_revision=None):
        name, instruction = _name(name), _instruction(instruction)
        records, raw, origin = self._state()
        i = self._find(records, template_id, expected_revision)
        before = records[i]
        self._unique(records, name, except_id=template_id)
        if name == before["name"] and instruction == before["instruction"]:
            return deepcopy(before)
        rec = dict(before, name=name, instruction=instruction, revision=before["revision"] + 1)
        records[i] = rec
        self._save(records, raw, origin)
        return deepcopy(rec)

    def delete(self, template_id, expected_revision=None):
        records, raw, origin = self._state()
        rec = records.pop(self._find(records, template_id, expected_revision))
        self._save(records, raw, origin)
        return deepcopy(rec)
