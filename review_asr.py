"""Read-only, bounded second-model review. A disagreement is not a correction."""
from pathlib import Path
import hashlib
import json
import math
import re
import stat
from decimal import Decimal, InvalidOperation, localcontext
from difflib import SequenceMatcher
import engine
from storage import OperationCancelled

SCHEMA = 1
MAX_WINDOW = 16.5
MAX_AUDIO = 180.0
MAX_WINDOWS = 48
CHANNELS = ('app', 'mic')

class ReviewCancelled(OperationCancelled):
    pass

_NUM = {
    'ноль':0,'нуль':0,'нуля':0,'нулевой':0,'нулевая':0,'нулевое':0,'нулевым':0,'нулевые':0, 'один':1,'одна':1,'одно':1,'одного':1,'одной':1,
    'два':2,'две':2,'двух':2,'три':3,'трех':3,'четыре':4,'четырех':4,'пять':5,'пяти':5,
    'шесть':6,'шести':6,'семь':7,'семи':7,'восемь':8,'восьми':8,'девять':9,'девяти':9,
    'десять':10,'десяти':10,'одиннадцать':11,'одиннадцати':11,'двенадцать':12,'двенадцати':12,
    'тринадцать':13,'тринадцати':13,'четырнадцать':14,'четырнадцати':14,'пятнадцать':15,'пятнадцати':15,
    'шестнадцать':16,'шестнадцати':16,'семнадцать':17,'семнадцати':17,'восемнадцать':18,'восемнадцати':18,
    'девятнадцать':19,'девятнадцати':19,'двадцать':20,'двадцати':20,'тридцать':30,'тридцати':30,
    'сорок':40,'сорока':40,'пятьдесят':50,'пятидесяти':50,'шестьдесят':60,'шестидесяти':60,
    'семьдесят':70,'семидесяти':70,'восемьдесят':80,'восьмидесяти':80,'девяносто':90,'девяноста':90,
    'сто':100,'ста':100,'двести':200,'двухсот':200,'триста':300,'трехсот':300,'четыреста':400,'четырехсот':400,
    'пятьсот':500,'пятисот':500,'шестьсот':600,'шестисот':600,'семьсот':700,'семисот':700,
    'восемьсот':800,'восьмисот':800,'девятьсот':900,'девятисот':900,
}
_SCALE={'тысяча':1000,'тысячи':1000,'тысяч':1000,'тысячу':1000,'тысячах':1000,
        'миллион':1000000,'миллиона':1000000,'миллионов':1000000}
_FRACTION={'десятая':10,'десятых':10,'десятую':10,'сотая':100,'сотых':100,'сотую':100,
           'тысячная':1000,'тысячных':1000,'тысячную':1000,'четверть':4,'четверти':4,'четвертей':4}
_WHOLE={'целая','целых','целое','целую'}
_UNIT_ALIASES={
    '%':('%', 'процент'), 'мм':('мм','миллиметр'), 'см':('см','сантиметр'),
    'м':('м','метр'), 'км':('км','километр'), 'м2':('м2','м²','квадратный метр','квадратных метров','квадратного метра'),
    'м3':('м3','м³','кубический метр','кубических метров','кубического метра'),
    'ампер':('ампер',),'квт':('квт','киловатт'), 'вт':('вт','ватт'), 'вольт':('вольт',),
    'кпа':('кпа','килопаскал'), 'мпа':('мпа','мегапаскал'), 'па':('па','паскал'),
    'кг':('кг','килограмм'), 'г':('грамм',), 'л':('литр',), 'сек':('секунд',),
    'мин':('минут',), 'ч':('час',), 'руб':('рубль','рубля','рублей','₽'), 'гц':('гц','герц'),
    'шт':('шт','штук'), 'бар':('бар',), 'дюйм':('дюйм',), 'градус':('градус','°'),
}
# Exact abbreviations only; short roots such as Russian preposition "в" are
# not units unless their original uppercase spelling and immediate context support it.
_UNIT_ROOTS={}
for canonical,aliases in _UNIT_ALIASES.items():
    for alias in aliases:
        if ' ' not in alias:_UNIT_ROOTS[alias]=canonical
_MULTI_UNITS={alias:canonical for canonical,aliases in _UNIT_ALIASES.items() for alias in aliases if ' ' in alias}
_NEG={'не','нет','ни','без','нельзя','запрещено','запрещен','запрещена','отмена','отменить','отклонено','отклонен','отклонить'}
_ROLE={'ответствен','руководител','координатор','инженер','проектировщ','проверяющ','согласующ','заказчик','подрядчик','поставщик','исполнител','специалист','директор','начальник','менеджер'}
_TASK={'провер','подготов','отправ','соглас','утверж','обнов','принят','приним','отклон','отмен','назнач','переда','передат','предостав','размест','закаж','заказ','сохрани','сохран','уточн','заверш','выполн','сдела','поруч','необход','долж','срок','решен','решил','планир','пятниц','понедельн','вторник','среда','среду','среды','четверг','суббот','воскресен','дедлайн'}
# Lexicon of common Russian first names and ordinary inflection roots only;
# unknown names cannot safely be inferred from speech without capitalization.
_NAME_ROOTS={
    'алексей':('алексей','алексея','алексею','алексеем'), 'александр':('александр',), 'анастасия':('анастаси',),
    'андрей':('андрей','андрея','андрею','андреем'), 'анна':('анна','анны','анне','анну','анной'), 'антон':('антон',),
    'артем':('артем',), 'борис':('борис',), 'вадим':('вадим',), 'валерия':('валери',), 'василий':('васили',),
    'вероника':('вероник',), 'виктор':('виктор',), 'владимир':('владимир',), 'галина':('галин',),
    'денис':('денис',), 'дмитрий':('дмитри',), 'евгений':('евгени',), 'екатерина':('екатерин',), 'елена':('елена','елены','елене','елену','еленой'),
    'иван':('иван',), 'игорь':('игор',), 'илья':('илья','ильи','илье','илью'), 'ирина':('ирина','ирины','ирине','ирину','ириной'),
    'кирилл':('кирилл',), 'константин':('константин',), 'ксения':('ксени',), 'лариса':('ларис',), 'леонид':('леонид',),
    'максим':('максим',), 'мария':('мария','марии','марию'), 'марина':('марин',), 'михаил':('михаил',),
    'наталья':('наталь',), 'никита':('никита','никиты','никите','никиту','никитой'), 'николай':('никола',),
    'олег':('олег',), 'ольга':('ольга','ольги','ольге','ольгу','ольгой'), 'павел':('павел','павла','павлу','павлом'),
    'петр':('петр',), 'роман':('роман',), 'руслан':('руслан',), 'сергей':('сергей','сергея','сергею','сергеем'),
    'софия':('софия','софии','софию','софье','софья','софьи'),'светлана':('светлан',), 'станислав':('станислав',), 'татьяна':('татьян',), 'тимур':('тимур',), 'юлия':('юлия','юлии','юлию'),
}
_TOKEN=re.compile(r'[Øø⌀]\d+|[+-]?\d+(?:[.,:]\d+)*(?:/\d+)?|[A-Za-zА-Яа-яЁё]+[²³]?\d*|[Øø⌀]|<=|>=|[<>≤≥±=%°₽]',re.UNICODE)
_DIGIT=re.compile(r'^[+-]?\d+(?:[.,:]\d+)*(?:/\d+)?$')

def _tokens(text):
    raw=_TOKEN.findall(text)
    return raw,[v.lower().replace('ё','е') for v in raw]

def _number_text(v):
    try:
        d=Decimal(str(v).replace(',','.'))
        if not d.is_finite():return str(v)
        value=format(d,'f')
        if '.' in value:value=value.rstrip('0').rstrip('.')
        return '0' if value in ('-0','+0') else value
    except InvalidOperation:return str(v)

def _integer(ts,i):
    """Strict descending place values; adjacent standalone digits stay separate."""
    if i>=len(ts):return None,i
    if _DIGIT.fullmatch(ts[i]) and re.fullmatch(r'\d{1,32}',ts[i]):return int(ts[i]),i+1
    total=0;part=0;last=1000;scale=10**9;j=i;seen=False;part_seen=False
    while j<len(ts):
        token=ts[j]
        if token in _SCALE:
            sc=_SCALE[token]
            if sc>=scale:break
            if not part_seen and token not in ('тысяча','тысячу','миллион'):break
            total+=(part if part_seen else 1)*sc;part=0;part_seen=False;last=1000;scale=sc;seen=True;j+=1;continue
        n=_NUM.get(token)
        if n is None:break
        if part_seen and part==0 and n==0:break
        # Standard Russian cardinal grammar: a tens word may have only
        # a following unit (<10), not a teen or another tens word.
        if n>=last or last<20 or (20<=last<100 and n>=10):break
        part+=n;last=n;seen=True;part_seen=True;j+=1
        if n==0 and (j>=len(ts) or ts[j] not in _SCALE):break
    return (total+part,j) if seen else (None,i)

def _number(ts,i):
    token=ts[i]; sign=-1 if token=='минус' else 1
    j=i+1 if token in ('минус','плюс') else i
    if j>=len(ts):return None,i
    token=ts[j]
    if token in ('полтора','полторы'):
        return _number_text(Decimal('1.5')*sign),j+1
    if _DIGIT.fullmatch(token):
        if len(token)>32:return ('-' if sign<0 else '')+token,j+1
        # Dates/times/fraction identifiers are preserved literally, not guessed.
        if ':' in token or '/' in token or token.count('.')+token.count(',')>1:
            return ('-' if sign<0 else '')+token,j+1
        # Integer literals can begin an explicitly spoken decimal.
        if '.' in token or ',' in token or token.startswith(('+','-')):
            value=Decimal(token.replace(',','.'))
            return _number_text(value.copy_negate() if sign<0 else value),j+1
    n,k=_integer(ts,j)
    if n is None:return None,i
    if k<len(ts) and ts[k] in _WHOLE:
        m=k+1
        if m<len(ts) and ts[m]=='и':m+=1
        f,z=_integer(ts,m)
        if f is not None and z<len(ts) and ts[z] in _FRACTION:
            den=_FRACTION[ts[z]]
            if 0<=f<den:
                with localcontext() as ctx:
                    ctx.prec=max(36,len(str(n))+8)
                    return _number_text((Decimal(n)+Decimal(f)/den)*sign),z+1
    if k<len(ts) and ts[k] in _FRACTION:
        den=_FRACTION[ts[k]]
        if 0<=n<den:return _number_text(Decimal(n)/den*sign),k+1
    return _number_text(n*sign),k

def _unit(raw,ts,i):
    if i>=len(ts):return '',i
    for n in (3,2):
        s=' '.join(ts[i:i+n])
        if s in _MULTI_UNITS:return _MULTI_UNITS[s],i+n
    t=ts[i]
    if t in _UNIT_ROOTS:return _UNIT_ROOTS[t],i+1
    if raw[i] in ('В','V'):return 'вольт',i+1
    if raw[i] in ('А','A'):return 'ампер',i+1
    if raw[i] in ('М','m'):return 'м',i+1
    for root,unit in _UNIT_ROOTS.items():
        if len(root)>=4 and t.startswith(root) and t[len(root):] in ('а','ов','у','ом','е','ы','и','ам','ами','ах','о','ей'):
            return unit,i+1
    return '',i

_ID_PREFIX={'dn','du','ду','ди','ei','rei','re','r','ø','⌀','ф'}
_BOUND_PHRASES={('не','менее'):'min',('не','меньше'):'min',('не','более'):'max',('не','больше'):'max',
                ('плюс','минус'):'plusminus',('не','превышать'):'max',('не','превышает'):'max'}
_BOUND_EXACT={'<':'lt','>':'gt','<=':'max','≥':'min','>=':'min','≤':'max','±':'plusminus','=':'equals',
              'менее':'lt','меньше':'lt','более':'gt','больше':'gt','минимум':'min','максимум':'max'}
_CONTEXT_ROOTS={'current':('текущ','действующ','правильн','верн'), 'previous':('предыдущ','прежн','стар','ошибочн','исходн'), 'new':('нов','исправлен','уточнен')}

def _name(token):
    for name,roots in _NAME_ROOTS.items():
        if any(token==r or (len(r)>=5 and token.startswith(r) and token[len(r):] in ('а','у','е','ы','и','я','ю','й','ем','ом','ой','ою','ей')) for r in roots):return name
    return None


def _facts(text):
    raw,ts=_tokens(text);numbers=[];identifiers=[];norm=[];bounds=[];context=[];i=0
    while i<len(ts):
        token=ts[i]
        # Exact technical identifiers, not guessed diameter conversions.
        if (re.fullmatch(r'[a-zа-яø⌀]+\d+',token) and token not in _UNIT_ROOTS):
            v=token.replace('⌀','ø');identifiers.append(v);norm.append('id:'+v);i+=1;continue
        if token in _ID_PREFIX and i+1<len(ts) and re.fullmatch(r'\d+',ts[i+1]):
            v=token.replace('⌀','ø')+ts[i+1];identifiers.append(v);norm.append('id:'+v);i+=2;continue
        phrase=tuple(ts[i:i+2]);bound=_BOUND_PHRASES.get(phrase)
        if bound:
            bounds.append(bound);norm.append('bound:'+bound);i+=2;continue
        bound=_BOUND_EXACT.get(token)
        if bound is None and token.startswith('минималь'):bound='min'
        if bound is None and token.startswith('максималь'):bound='max'
        if bound is None and token in ('до','от') and i+1<len(ts) and _number(ts,i+1)[0] is not None:bound=token
        if bound:
            bounds.append(bound);norm.append('bound:'+bound);i+=1;continue
        for key,roots in _CONTEXT_ROOTS.items():
            if any(token.startswith(root) for root in roots):context.append(key);break
        number,j=_number(ts,i)
        if number is not None and j>i:
            unit,k=_unit(raw,ts,j)
            numbers.append((number,unit));norm.append('#'+number)
            if unit:norm.append('@'+unit)
            i=k;continue
        norm.append(ts[i]);i+=1
    names={name for t in ts for name in [_name(t)] if name}
    roles={r for r in _ROLE if any(t.startswith(r) for t in ts)}
    tasks={r for r in _TASK if any(t.startswith(r) for t in ts)}
    neg=[]
    for i,t in enumerate(norm):
        if t in _NEG:
            # Keep nearby lexical anchors: equal counts alone cannot detect
            # negation moving to a different decision in one sentence.
            anchors=[x[:5] for x in norm[i+1:i+4] if x not in ('и','а','но','в','на','к','по')]
            neg.append((t,anchors))
    return dict(numbers=numbers,identifiers=identifiers,bounds=bounds,context=context,norm=norm,neg=neg,names=names,roles=roles,tasks=tasks)

def cues(text,overlap=False):
    f=_facts(text);out=[]
    if f['numbers']:out.append('numeric')
    if f['identifiers']:out.append('identifier')
    if f['bounds']:out.append('numeric_bound')
    if any(u for _,u in f['numbers']):out.append('unit')
    if f['neg']:out.append('negation')
    if f['names']:out.append('name')
    if f['roles']:out.append('responsibility')
    if f['tasks']:out.append('task')
    if overlap:out.append('overlap')
    return out

def _neg_equivalent(a,b):
    if len(a)!=len(b):return False
    for (x,aa),(y,bb) in zip(a,b):
        if x!=y:return False
        if aa!=bb:return False
    return True

def disagreements(primary,alternate,reasons=()):
    """Only candidate disagreements; same output is not evidence of correctness."""
    a,b=_facts(primary),_facts(alternate);flags=[]
    if [v for v,_ in a['numbers']] != [v for v,_ in b['numbers']]:flags.append('numeric_difference')
    if a['identifiers']!=b['identifiers']:flags.append('identifier_difference')
    if a['bounds']!=b['bounds'] or (a['numbers'] and b['numbers'] and a['context']!=b['context']):flags.append('numeric_bound_difference')
    if [u for _,u in a['numbers'] if u] != [u for _,u in b['numbers'] if u] or (a['numbers']!=b['numbers'] and [v for v,_ in a['numbers']]==[v for v,_ in b['numbers']]):flags.append('unit_difference')
    if not _neg_equivalent(a['neg'],b['neg']):flags.append('negation_difference')
    if a['names']!=b['names']:flags.append('name_difference')
    if a['roles']!=b['roles']:flags.append('responsibility_difference')
    if a['tasks']!=b['tasks']:flags.append('task_difference')
    # Compare conservative prefix signatures only as a review cue, never
    # rewrite morphology or pretend exact lexical agreement.
    def lexical(x):
        if x.startswith(('#','@','id:','bound:')):return x
        name=_name(x)
        return 'name:'+name if name else x[:5]
    aa=[lexical(x) for x in a['norm']]
    bb=[lexical(x) for x in b['norm']]
    ratio=SequenceMatcher(None,aa,bb,autojunk=False).ratio()
    if ('overlap' in reasons or 'task' in reasons or 'responsibility' in reasons or 'name' in reasons) and ratio<.70 and max(len(aa),len(bb))>=3:
        flags.append('text_difference')
    if not alternate.strip() and primary.strip():flags.append('alternate_empty')
    return list(dict.fromkeys(flags))


def alternate_engine(data):
    primary=data.get('asr_engine',engine.ASR_STANDARD)
    if primary not in (engine.ASR_STANDARD,engine.ASR_GIGA):raise ValueError('Unknown primary ASR engine')
    return engine.ASR_STANDARD if primary==engine.ASR_GIGA else engine.ASR_GIGA


def _unsafe_path(p):
    if p.is_symlink():return True
    try:return bool(getattr(p.lstat(),'st_file_attributes',0)&getattr(stat,'FILE_ATTRIBUTE_REPARSE_POINT',0))
    except FileNotFoundError:return False


def _safe_stat(folder):
    folder=Path(folder)
    if _unsafe_path(folder) or not folder.is_dir():raise ValueError('Invalid recording folder')
    stats={}
    for ch in CHANNELS:
        p=folder/(ch+'.raw')
        if _unsafe_path(p):raise ValueError('Unsafe audio source')
        if not p.exists():stats[ch]=None;continue
        if not p.is_file():raise ValueError('Invalid audio source')
        q=p.stat()
        stats[ch]=[q.st_size,q.st_mtime_ns,q.st_ctime_ns]
    return stats


def _signature(data,stats):
    # Canonical JSON digest, including manually edited text or new timing.
    value={'rows':data.get('rows'), 'row_timing':data.get('row_timing'),
           'primary_engine':data.get('asr_engine',engine.ASR_STANDARD),'raw_stat':stats}
    return hashlib.sha256(json.dumps(value,ensure_ascii=False,sort_keys=True,separators=(',',':'),allow_nan=False).encode('utf-8')).hexdigest()


def review_valid(folder,data,report):
    try:
        if not isinstance(report,dict) or report.get('schema')!=SCHEMA:return False
        stats=_safe_stat(folder);sha=report.get('raw_sha256')
        if not isinstance(sha,dict) or set(sha)!=set(ch for ch in CHANNELS if stats[ch] is not None):return False
        if any(not isinstance(h,str) or not re.fullmatch('[a-f0-9]{64}',h) for h in sha.values()):return False
        if (report.get('source_signature')!=_signature(data,stats) or
                report.get('alternate_engine')!=alternate_engine(data) or
                report.get('primary_engine')!=data.get('asr_engine',engine.ASR_STANDARD)):
            return False
        rows=data.get('rows');items=report.get('items');counts=report.get('stats')
        if not isinstance(rows,list) or not isinstance(items,list) or not isinstance(counts,dict):return False
        if len(items)>MAX_WINDOWS*3:return False
        seen_indices=set();seen_ids=set()
        for item in items:
            if not isinstance(item,dict):return False
            indices=item.get('row_indices');ch=item.get('channel');a=item.get('start');b=item.get('end')
            if (not isinstance(indices,list) or not indices or any(not isinstance(i,int) or isinstance(i,bool) or i<0 or i>=len(rows) for i in indices) or
                    len(set(indices))!=len(indices) or seen_indices.intersection(indices) or ch not in CHANNELS or stats[ch] is None or
                    not _finite(a) or not _finite(b) or not 0<=a<b<=stats[ch][0]//2/16000+.003):return False
            expected=hashlib.sha256((report['source_signature']+ch+str(indices)).encode()).hexdigest()[:16]
            if item.get('id')!=expected or expected in seen_ids:return False
            if item.get('primary')!=' '.join(rows[i][2] for i in indices) or not isinstance(item.get('alternate'),str):return False
            if not isinstance(item.get('reasons'),list) or not all(isinstance(reason,str) for reason in item['reasons']):return False
            seen_ids.add(expected);seen_indices.update(indices)
        return True
    except (OSError,ValueError,TypeError,KeyError,IndexError):return False


def _finite(x):return isinstance(x,(int,float)) and not isinstance(x,bool) and math.isfinite(x)


def plan_review(data,track_durations,*,max_audio_seconds=MAX_AUDIO,max_windows=MAX_WINDOWS):
    rows=data.get('rows');timing=data.get('row_timing')
    if not isinstance(rows,list) or not isinstance(timing,list) or len(rows)!=len(timing):
        raise ValueError('Missing or inconsistent transcript timing')
    if not _finite(max_audio_seconds) or max_audio_seconds<=0 or max_audio_seconds>600:raise ValueError('Invalid review audio bound')
    if not isinstance(max_windows,int) or isinstance(max_windows,bool) or not 1<=max_windows<=128:raise ValueError('Invalid review window bound')
    valid=[];invalid=0;candidates=set()
    for i,(r,t) in enumerate(zip(rows,timing)):
        if not isinstance(r,(list,tuple)) or len(r)!=3 or not isinstance(t,dict):invalid+=1;continue
        start,end,ch=t.get('start'),t.get('end'),t.get('channel')
        if (not _finite(start) or not _finite(end) or not _finite(r[0]) or abs(r[0]-start)>.03 or
            not isinstance(r[1],str) or not isinstance(r[2],str) or not r[2].strip() or
            r[1]!=t.get('speaker') or r[2]!=t.get('text') or ch not in CHANNELS or
            not 0<=start<end<=track_durations.get(ch,0)+.03):invalid+=1;continue
        end=min(end,track_durations[ch])
        if end<=start:invalid+=1;continue
        reasons=cues(r[2],bool(t.get('overlap')))
        valid.append(dict(i=i,start=start,end=end,channel=ch,text=r[2],reasons=reasons))
        if reasons:candidates.add(i)
    if rows and not valid:raise ValueError('No valid transcript intervals for review')
    windows=[]
    for ch in CHANNELS:
        chrows=sorted((r for r in valid if r['channel']==ch),key=lambda r:(r['start'],r['end'],r['i']))
        # Candidate intervals only; longer/overlapping ranges that cannot be
        # safely combined within the bound are skipped, not decoded twice.
        groups=[]
        for r in chrows:
            if not r['reasons']:continue
            a=max(0.,r['start']-.12);b=min(track_durations[ch],r['end']+.18)
            if b-a>MAX_WINDOW:continue
            if groups and a<=groups[-1]['end']+.35:
                g=groups[-1]
                if max(g['end'],b)-g['start']<=MAX_WINDOW:
                    g['end']=max(g['end'],b);g['candidate'].add(r['i']);continue
                if a<g['end']:continue
            groups.append(dict(channel=ch,start=a,end=b,candidate={r['i']}))
        for g in groups:
            # Include complete primary rows intersecting the *core* interval,
            # expanding only while within the bounded decode. Padding alone
            # must not accidentally pull part of a neighbouring caption into
            # the comparison. If a truly overlapping row is too long, skip
            # this ambiguous window instead of manufacturing disagreement.
            seeds=[r for r in chrows if r['i'] in g['candidate']]
            core_a=min(r['start'] for r in seeds);core_b=max(r['end'] for r in seeds)
            while True:
                related=[r for r in chrows if r['i'] in g['candidate'] or min(core_b,r['end'])-max(core_a,r['start'])>.03]
                lo=min(r['start'] for r in related);hi=max(r['end'] for r in related)
                if (lo,hi)==(core_a,core_b):break
                core_a,core_b=lo,hi
            if core_b-core_a>MAX_WINDOW:continue
            other=[r for r in chrows if r not in related]
            before=max((r['end'] for r in other if r['end']<=core_a+.03),default=0.)
            after=min((r['start'] for r in other if r['start']>=core_b-.03),default=track_durations[ch])
            g['start']=max(0., core_a-.12, min(core_a,(before+core_a)/2))
            g['end']=min(track_durations[ch],core_b+.18,max(core_b,(after+core_b)/2))
            if g['end']-g['start']>MAX_WINDOW:continue
            g['row_indices']=[r['i'] for r in related]
            g['candidate'].update(r['i'] for r in related if r['reasons'])
            g['primary']=' '.join(r['text'] for r in related)
            g['reasons']=list(dict.fromkeys(c for r in related for c in r['reasons']))
            g['priority']=5*bool({'identifier','numeric_bound'}&set(g['reasons']))+4*bool('unit' in g['reasons'])+3*bool('negation' in g['reasons'])+2*bool('numeric' in g['reasons'])+bool('overlap' in g['reasons'])+bool({'name','responsibility','task'}&set(g['reasons']))
            windows.append(g)
    # Within each priority tier, round-robin temporal thirds instead of
    # exhausting the budget on the beginning of a long meeting.
    horizon=max(track_durations.values(),default=1.) or 1.
    ordered=[]
    for priority in sorted({g['priority'] for g in windows},reverse=True):
        bins=[[] for _ in range(3)]
        for g in sorted((g for g in windows if g['priority']==priority),key=lambda x:(x['start'],x['channel'])):
            bins[min(2,int(3*g['start']/horizon))].append(g)
        for i in range(max(map(len,bins),default=0)):
            ordered.extend(b[i] for b in bins if len(b)>i)
    selected=[];seconds=0.;checked=set()
    for g in ordered:
        duration=g['end']-g['start']
        if len(selected)>=max_windows or seconds+duration>max_audio_seconds:continue
        # Rows that touch two separate review windows cannot appear twice.
        if any(set(g['row_indices'])&set(h['row_indices']) or (g['channel']==h['channel'] and min(g['end'],h['end'])>max(g['start'],h['start'])) for h in selected):continue
        selected.append(g);seconds+=duration;checked.update(g['candidate'])
    selected.sort(key=lambda g:(g['start'],g['channel']))
    return selected,dict(candidate_rows=len(candidates),checked_rows=len(checked),skipped_rows=len(candidates-checked),invalid_rows=invalid,windows_checked=len(selected),audio_seconds=round(seconds,3),total_rows=len(rows))


def _hash_audio(folder,stats,cancelled):
    result={}
    for ch in CHANNELS:
        if stats[ch] is None:continue
        p=Path(folder)/(ch+'.raw');h=hashlib.sha256()
        with p.open('rb') as f:
            for block in iter(lambda:f.read(1024*1024),b''):
                if cancelled():raise ReviewCancelled()
                h.update(block)
        result[ch]=h.hexdigest()
    if _safe_stat(folder)!=stats:raise ValueError('Audio changed during review')
    return result


def run_review(folder,data,progress=None,*,cancelled=None,max_audio_seconds=MAX_AUDIO,max_windows=MAX_WINDOWS):
    """Review selected windows with the other verified *local* model only.

    No writes/downloads, no replacement of the primary transcript. The
    second model can make the same mistakes, especially in overlapping speech.
    """
    progress=progress or (lambda _:None);cancelled=cancelled or (lambda:False)
    def check():
        if cancelled():raise ReviewCancelled()
    folder=Path(folder);check();stats=_safe_stat(folder);signature=_signature(data,stats)
    primary=data.get('asr_engine',engine.ASR_STANDARD);alternate=alternate_engine(data)
    durations={ch:stats[ch][0]//2/16000 if stats[ch] is not None else 0. for ch in CHANNELS}
    windows,counts=plan_review(data,durations,max_audio_seconds=max_audio_seconds,max_windows=max_windows)
    progress('Проверка исходной аудиозаписи');raw_sha=_hash_audio(folder,stats,cancelled);check();items=[]
    if windows:
        # Both factories verify exact pinned file hashes and never fetch.
        asr=engine.giga_model() if alternate==engine.ASR_GIGA else engine.model(True)
        tracks={ch:engine._RawTrack(folder/(ch+'.raw')) for ch in CHANNELS if stats[ch] is not None}
        try:
            for n,g in enumerate(windows,1):
                check();progress(f'{n}/{len(windows)}: {engine.stamp(g["start"])}');check()
                ch=g['channel'];a=g['start'];b=g['end'];x=tracks[ch][round(a*16000):round(b*16000)]
                res=engine._asr_result(asr,x);check()
                alt=engine.clean(res.text,'') if res is not None else ''
                flags=disagreements(g['primary'],alt,g['reasons'])
                if not flags:continue
                evidence=[]
                if res is not None:
                    for word,lo,hi in engine._token_words(res,len(x)/16000):
                        evidence.append(dict(text=word,start=round(a+lo,3),end=round(a+hi,3)))
                item_id=hashlib.sha256((signature+ch+str(g['row_indices'])).encode()).hexdigest()[:16]
                items.append(dict(id=item_id,row_indices=g['row_indices'],start=round(a,3),end=round(b,3),channel=ch,
                                  primary=g['primary'],alternate=alt,reasons=list(dict.fromkeys(g['reasons']+flags)),flags=flags,cues=g['reasons'],alternate_words=evidence))
        finally:
            tracks.clear()
    check();progress('Проверка неизменности источника');after=_hash_audio(folder,stats,cancelled);check()
    if after!=raw_sha or _signature(data,_safe_stat(folder))!=signature:raise ValueError('Source changed during review')
    counts['disagreement_windows']=len(items)
    return dict(schema=SCHEMA,primary_engine=primary,alternate_engine=alternate,source_signature=signature,raw_sha256=raw_sha,items=items,stats=counts)
