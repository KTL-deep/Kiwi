"""Conservative transcript-evidence names, never voice/biometric identification.

Automatic labels require explicit self-introduction in an aligned, isolated
application-speaker segment, a known Russian given-name token, and no competing
candidate or existing named label. Address/reply and ambiguous attribution only
produce review suggestions. A report never mutates a meeting or name history.
"""
from copy import deepcopy
import hashlib
import json
import math
import re
import unicodedata

_GENERIC = re.compile(r"Спикер [1-9]\d{0,2}\Z")
_TOKEN = r"[А-ЯЁа-яё]{2,24}"
# Finite, deliberately conservative common given names. No network lexicon,
# fuzzy matching, identity inference, or expansion of diminutives.
_GIVEN = frozenset("""
Александр Александра Алексей Алёна Алена Алина Алиса Алла Анастасия Андрей Анна
Антон Антонина Аркадий Артём Артем Артур Борис Валентин Валентина Валерий Валерия
Вадим Варвара Василий Василиса Вера Вероника Виктор Виктория Виталий Владимир
Владислав Владислава Всеволод Вячеслав Галина Геннадий Георгий Глеб Григорий
Даниил Данила Дарья Денис Диана Дмитрий Евгений Евгения Екатерина Елена
Елизавета Егор Есения Жанна Захар Зинаида Зоя Иван Игорь Илья Инга Инна Ирина
Камилла Карина Кирилл Клавдия Константин Кристина Ксения Лариса Лев Леонид
Лилия Любовь Людмила Максим Маргарита Марина Мария Матвей Михаил Надежда
Наталья Наталия Никита Николай Нина Оксана Олег Ольга Павел Пётр Петр
Полина Прасковья Раиса Регина Роман Руслан Светлана Семён Семен Сергей
София Софья Станислав Степан Таисия Тамара Татьяна Тимофей Тимур
Фёдор Федор Филипп Юлия Юрий Яна Ярослав Ярослава
""".split())
def _key(value):
    return unicodedata.normalize("NFC", value).casefold().replace("ё", "е")
_GIVEN_KEYS = frozenset(_key(n) for n in _GIVEN)

_GREETING = r"(?:(?:добрый\s+(?:день|вечер)|доброе\s+утро|здравствуйте|всем\s+привет|привет|коллеги|да)\s*[,!.:—-]*\s*){0,3}"
_SELF = re.compile(r"^\s*"+_GREETING+r"меня\s+зовут\s+(?P<name>"+_TOKEN+r")(?P<tail>.*)$", re.I|re.S)
_I_AM = re.compile(r"^\s*"+_GREETING+r"я\s+(?P<name>"+_TOKEN+r")\s*[.!]?\s*$", re.I)
_THIS_IS = re.compile(r"^\s*(?:это\s+(?P<a>"+_TOKEN+r")(?:\s*[,—-]?\s+на\s+связи)?|(?P<b>"+_TOKEN+r")\s+на\s+связи)\s*[.!]?\s*$", re.I)
_ADDRESS = re.compile(r"^\s*(?P<name>"+_TOKEN+r")\s*(?P<punct>[,!:—-]?)\s+(?P<tail>.+)$", re.I|re.S)
_DIRECT = re.compile(r"^(?:скажи(?:те)?|подтверди(?:те)?|проверь(?:те)?|уточни(?:те)?|поясни(?:те)?|ответь(?:те)?|посмотри(?:те)?|прокомментируй(?:те)?|можешь|можете|ты|вы|у\s+вас|у\s+тебя)\b", re.I)
_QUESTION = re.compile(r"^(?:как|когда|что|где|можно\s+ли)\b", re.I)
_REPLY = re.compile(r"^\s*(?:да|нет|хорошо|принято|понял[аи]?|подтверждаю|уточню|проверю|сообщу|конечно|сейчас|я|у\s+нас|могу|сделаю|верно|правильно)\b", re.I)
_CORRECTION = re.compile(r"^\s*[,.;—-]*\s*(?:не\b|нет\b|точнее\b|вернее\b|поправ|извините\b|ошиб|на\s+самом\s+деле\b|так\s+(?:он|она)\s+сказал|цитат|сказал\b|сказала\b|говорит\b|по\s+словам\b|произнёс\b|произнес\b)",re.I)
_SELF_MENTION = re.compile(r"\bменя\s+зовут\s+("+_TOKEN+r")\b|[.!?]\s*я\s+("+_TOKEN+r")(?=\s*[.!?]|\s*$)",re.I)
_TRAILING_SELF = re.compile(r"^\s*(?:[.!?,;:]|(?:я|работаю|представляю|из|отвечаю|руковожу|здесь|буду|на\s+связи|и\s+я)\b)", re.I)
_MAX_ROW_CHARS = 10000
_MAX_ROWS = 100000


def _number(x):
    return type(x) in (int,float) and math.isfinite(x) and x >= 0


def _aligned(rows, timing):
    if type(rows) is not list or type(timing) is not list or len(rows) != len(timing) or len(rows) > _MAX_ROWS:
        return None
    aligned=[]
    for i, (row, t) in enumerate(zip(rows, timing)):
        if not isinstance(row,(tuple,list)) or len(row)!=3 or type(t) is not dict:
            return None
        start,speaker,text=row
        if not _number(start) or not isinstance(speaker,str) or not isinstance(text,str):
            return None
        if not _number(t.get("start")) or abs(t["start"]-start)>1e-6 or not _number(t.get("end")) or t["end"]<start:
            return None
        if t.get("speaker")!=speaker or t.get("text")!=text or t.get("channel") not in ("app","mic") or type(t.get("overlap")) is not bool:
            return None
        aligned.append(dict(row_index=i,start=float(start),end=float(t["end"]),speaker=speaker,
                            quote=text,channel=t["channel"],overlap=t["overlap"]))
    return aligned


def _signature(aligned):
    raw=json.dumps(aligned,ensure_ascii=False,allow_nan=False,sort_keys=True,separators=(",",":")).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def _possible_known(names):
    result=set()
    if not isinstance(names,(list,tuple,set,frozenset)):
        return result
    for n in list(names)[:100]:
        if isinstance(n,str) and re.fullmatch(_TOKEN,n.strip()):
            result.add(_key(n.strip()))
    return result


def _valid_name(token, known):
    if not isinstance(token,str) or not re.fullmatch(_TOKEN,token):
        return None
    k=_key(token)
    if k not in _GIVEN_KEYS and k not in known:
        return None
    # Retain exact recognized spelling (including е/ё); normalize only case.
    return token[0].upper()+token[1:].lower()


def _eligible(row):
    return row["channel"]=="app" and _GENERIC.fullmatch(row["speaker"]) is not None


def _cross_overlap(aligned):
    """Sweep query end times; retain two greatest ends of distinct groups.

    For a row [a,b], overlapping another group by > epsilon requires
    other.start < b-epsilon and other.end > a+epsilon, and both intervals
    longer than epsilon. Queries include contained intervals as well.
    """
    epsilon=0.15
    intervals=[(r["start"],r["end"],r["row_index"],(r["speaker"],r["channel"]))
               for r in aligned if r["end"]-r["start"]>epsilon]
    by_start=sorted(intervals,key=lambda i:(i[0],i[2]))
    by_end=sorted(intervals,key=lambda i:(i[1],i[2]))
    blocked=set()
    top=[]
    cursor=0
    for start,end,index,group in by_end:
        while cursor<len(by_start) and by_start[cursor][0]<end-epsilon:
            _,other_end,_,other_group=by_start[cursor]
            updated={g:previous for previous,g in top}
            updated[other_group]=max(other_end,updated.get(other_group,other_end))
            top=sorted(((previous,g) for g,previous in updated.items()),reverse=True)[:2]
            cursor+=1
        if any(g!=group and previous>start+epsilon for previous,g in top):
            blocked.add(index)
    return blocked


def _evidence(row, kind):
    return dict(row_index=row["row_index"],start=row["start"],end=row["end"],
                speaker=row["speaker"],quote=row["quote"],kind=kind)


def analyze(rows, timing, known_names=(), *, allow_auto=True):
    """Return a fresh report; evidence uses exact original text and timestamps.

    Existing named labels and mic «Вы» never become naming targets. Unknown
    names in user history can help proposals, but never drive automatic names.
    Invalid/missing alignment produces no actionable items.
    """
    aligned=_aligned(rows,timing)
    if aligned is None:
        return dict(schema=1,source_signature=None,allow_auto=False,items=[],
                    warning="Нет проверяемых таймкодов реплик; имена не назначены.")
    try:
        fingerprint=_signature(aligned)
    except (UnicodeError,ValueError,TypeError):
        return dict(schema=1,source_signature=None,allow_auto=False,items=[],
                    warning="Некорректная расшифровка; имена не назначены.")
    known=_possible_known(known_names)
    # candidates[(generic speaker, case-insensitive name)] has exact evidences.
    candidates={}
    overlap_indices=_cross_overlap(aligned)
    def clean(row):
        return not row["overlap"] and row["row_index"] not in overlap_indices and row["end"]-row["start"]>=0.25
    def add(target,name,kind,evidence,strong=False):
        if not _eligible(target) or not name:
            return
        k=(target["speaker"],_key(name))
        rec=candidates.setdefault(k,dict(speaker=target["speaker"],name=name,strong=False,
                                        evidence=[],target_row_index=target["row_index"]))
        if strong and not rec["strong"]:
            rec["name"]=name
            rec["target_row_index"]=target["row_index"]
        rec["strong"]=rec["strong"] or strong
        existing={(e["row_index"],e["kind"]) for e in rec["evidence"]}
        for e in evidence:
            if (e["row_index"],e["kind"]) not in existing:
                rec["evidence"].append(e)
    chronological=sorted(aligned,key=lambda row:(row["start"],row["row_index"]))
    for pos,row in enumerate(chronological):
        quote=row["quote"]
        if len(quote)>_MAX_ROW_CHARS:
            continue
        q=quote.strip()
        if _eligible(row):
            m=_SELF.fullmatch(q)
            if m:
                tail=m["tail"]
                # A word after the given name must be clearly separated or
                # continue the self-description; not e.g. «зовут роман читать».
                if not tail.strip() or _TRAILING_SELF.search(tail):
                    token=m["name"]; name=_valid_name(token,known)
                    if name:
                        # Repeated/corrected/quoted introductions in a single
                        # ASR segment must not choose one identity automatically.
                        mentions=[n for m in _SELF_MENTION.finditer(q) for n in m.groups() if n]
                        names=[_valid_name(n,known) for n in mentions]
                        distinct={_key(v) for v in names if v}
                        correction=bool(_CORRECTION.search(tail) or tail.lstrip().startswith("?"))
                        strong=_key(token) in _GIVEN_KEYS and clean(row) and not correction and len(distinct)<=1
                        kind="self-introduction" if strong or clean(row) and not correction else "uncertain-self-introduction"
                        add(row,name,kind,[_evidence(row,kind)],strong)
                        for other in names:
                            if other and _key(other)!=_key(name):
                                add(row,other,"conflicting-self-introduction",[_evidence(row,"conflicting-self-introduction")])
            else:
                m=_I_AM.fullmatch(q)
                if m:
                    token=m["name"];name=_valid_name(token,known)
                    if name:
                        strong=clean(row) and _key(token) in _GIVEN_KEYS
                        kind="self-introduction" if clean(row) else "uncertain-self-introduction"
                        add(row,name,kind,[_evidence(row,kind)],strong)
                else:
                    m=_THIS_IS.fullmatch(q)
                    if m:
                        name=_valid_name(m["a"] or m["b"],known)
                        if name and clean(row):
                            add(row,name,"ambiguous-attribution",[_evidence(row,"ambiguous-attribution")])
        # A direct address concerns the responder, never its author. Require
        # chronological next turn, isolated segments and explicit answer cue.
        m=_ADDRESS.fullmatch(q)
        if not m or pos+1>=len(chronological):
            continue
        name=_valid_name(m["name"],known)
        tail=m["tail"].lstrip()
        if not name or not (_DIRECT.match(tail) or m["punct"] and "?" in tail and _QUESTION.match(tail)):
            continue
        target=chronological[pos+1]
        if target["speaker"]==row["speaker"] or not _eligible(target):
            continue
        gap=target["start"]-row["end"]
        if gap<0 or gap>8 or not _REPLY.match(target["quote"]) or not clean(row) or not clean(target):
            continue
        add(target,name,"address-reply",[_evidence(row,"direct-address"),_evidence(target,"reply")])
    labels={row["speaker"] for row in aligned}
    existing={_key(s) for s in labels if not _GENERIC.fullmatch(s) and s!="Вы"}
    existing.update(_key(s.split()[0]) for s in labels if s.split() and not _GENERIC.fullmatch(s) and s!="Вы" and _key(s.split()[0]) in _GIVEN_KEYS)
    non_app_labels={row["speaker"] for row in aligned if row["channel"]!="app"}
    per_speaker={}
    per_name={}
    for speaker,k in candidates:
        per_speaker.setdefault(speaker,set()).add(k)
        per_name.setdefault(k,set()).add(speaker)
    output=[]
    for (speaker,k),rec in candidates.items():
        evidence=sorted(rec["evidence"],key=lambda e:(e["start"],e["row_index"],e["kind"]))
        conflicting=(len(per_speaker[speaker])>1 or len(per_name[k])>1 or k in existing or speaker in non_app_labels)
        if conflicting:
            status="conflict"
            reason="Противоречивое имя или совпадение имён разных спикеров. Нужна ручная проверка."
        elif rec["strong"] and allow_auto is True:
            status="automatic"
            reason="Явное представление себя в отдельной реплике."
        elif rec["strong"]:
            status="suggestion"
            reason="Явное представление себя; уже обработанная запись требует ручного подтверждения."
        elif any(e["kind"]=="direct-address" for e in evidence):
            status="suggestion"
            reason="Обращение по имени и следующая реплика; адресат не доказан."
        elif any(e["kind"] in ("uncertain-self-introduction","conflicting-self-introduction") for e in evidence):
            status="suggestion"
            reason="Представление себя в неоднозначной или перекрывающейся реплике; подтвердите вручную."
        elif any(e["kind"]=="self-introduction" for e in evidence):
            status="suggestion"
            reason="Представление себя с именем из локального списка; подтвердите вручную."
        else:
            status="suggestion"
            reason="Фраза может обозначать другого человека. Подтвердите вручную."
        output.append(dict(speaker=speaker,name=rec["name"],status=status,reason=reason,
                           evidence=evidence,target_row_index=rec["target_row_index"]))
    output.sort(key=lambda i:(i["evidence"][0]["start"],i["speaker"],_key(i["name"])))
    return dict(schema=1,source_signature=fingerprint,allow_auto=allow_auto is True,items=output,warning="")


def apply_automatic(rows, timing, report):
    """Apply only freshly re-derived automatic decisions; never mutate inputs."""
    if type(report) is not dict or report.get("schema")!=1 or report.get("allow_auto") is not True:
        raise ValueError("Автоматическое назначение имён недоступно.")
    fresh=analyze(rows,timing,allow_auto=True)
    if fresh["source_signature"] is None or report.get("source_signature")!=fresh["source_signature"]:
        raise ValueError("Расшифровка или таймкоды изменились; имена не назначены.")
    if type(report.get("items")) is not list or any(type(i) is not dict for i in report["items"]):
        raise ValueError("Некорректный отчёт имён.")
    proposed=[i for i in report["items"] if i.get("status")=="automatic"]
    expected=[i for i in fresh["items"] if i["status"]=="automatic"]
    # Optional history can add review suggestions, but cannot create or bypass
    # an automatic decision. A history-induced conflict safely blocks automatic
    # application rather than silently ignoring an inconsistent report.
    if proposed!=expected:
        raise ValueError("Предложения имён изменились; подтвердите вручную.")
    mapping={i["speaker"]:i["name"] for i in expected}
    new_rows=[list(row) for row in rows]
    new_timing=deepcopy(timing)
    for row,t in zip(new_rows,new_timing):
        if t["channel"]=="app" and row[1] in mapping:
            row[1]=mapping[row[1]]
            t["speaker"]=row[1]
    return new_rows,new_timing,deepcopy(expected)
