"""Read-only discrepancy presentation; actual edits remain explicit App actions."""
import math
from PySide6.QtCore import Qt, QSize
from PySide6.QtWidgets import (QDialog,QVBoxLayout,QHBoxLayout,QLabel,QListWidget,
    QListWidgetItem,QPlainTextEdit,QPushButton,QSizePolicy,QFrame,QScrollArea,QWidget)


REASON_LABELS={
    'number':'Число', 'numeric':'Число', 'numbers':'Число',
    'unit':'Единица', 'units':'Единица', 'name':'Имя / название',
    'proper_name':'Имя / название', 'proper_names':'Имя / название',
    'number_disagreement':'Число', 'unit_disagreement':'Единица',
    'name_disagreement':'Имя / название', 'alternate_empty':'Нет текста второй модели',
    'text_difference':'Разный текст', 'overlap':'Наложение речи',
    'responsibility':'Ответственный','task':'Действие', 'negation':'Отрицание',
}


def time_label(value):
    ticks=int(round(max(0,value)*10)); seconds=ticks//10
    return (f'{seconds//3600}:' if seconds>=3600 else '')+f'{seconds//60%60:02}:{seconds%60:02}'+(f'.{ticks%10}' if ticks%10 else '')


def reasons_label(reasons):
    def label(value):
        value=str(value).casefold()
        if value in REASON_LABELS:return REASON_LABELS[value]
        if any(x in value for x in ('number','numeric','digit','quantity')):return 'Число'
        if 'unit' in value:return 'Единица'
        if any(x in value for x in ('name','entity','proper')):return 'Имя / название'
        if 'negat' in value:return 'Отрицание'
        if any(x in value for x in ('speech','missing','empty','omission')):return 'Пропуск речи'
        if any(x in value for x in ('date','time')):return 'Дата / время'
        return 'Расхождение'
    return ' · '.join(dict.fromkeys(label(x) for x in reasons)) or 'Расхождение'


def scope_label(stats):
    if not isinstance(stats,dict):return ''
    entries=[]
    for key,label in (('total_rows','Всего реплик'),('candidate_rows','Кандидатов'),('checked_rows','Проверено реплик'),
                      ('skipped_rows','Не проверено кандидатов'),('invalid_rows','Некорректное время'),
                      ('windows_checked','Фрагментов прослушано')):
        v=stats.get(key)
        if type(v) is int and v>=0:entries.append(f'{label}: {v}')
    v=stats.get('audio_seconds')
    if type(v) in (int,float) and math.isfinite(v) and v>=0:entries.append(f'Аудио: {time_label(v)}')
    return '  ·  '.join(entries)


def checked_items(report, rows):
    """Reject corrupt local reports rather than linking arbitrary row indices."""
    if not isinstance(report,dict) or report.get('schema')!=1:
        raise ValueError('Неизвестный формат проверки')
    items=report.get('items')
    if not isinstance(items,list) or len(items)>5000:
        raise ValueError('Повреждён список расхождений')
    seen=set()
    for item in items:
        if not isinstance(item,dict) or not isinstance(item.get('id'),str) or not item['id'] or item['id'] in seen:
            raise ValueError('Повреждён идентификатор расхождения')
        seen.add(item['id'])
        indices=item.get('row_indices')
        if (not isinstance(indices,list) or not indices or
                any(type(i) is not int or i<0 or i>=len(rows) for i in indices) or len(set(indices))!=len(indices)):
            raise ValueError('Расхождение ссылается на отсутствующую реплику')
        start,end=item.get('start'),item.get('end')
        if (type(start) not in (int,float) or type(end) not in (int,float) or not math.isfinite(start)
            or not math.isfinite(end) or not 0<=start<=end or item.get('channel') not in ('mic','app')):
            raise ValueError('Повреждены границы фрагмента')
        if any(not isinstance(item.get(k),str) or len(item[k])>500000 for k in ('primary','alternate')):
            raise ValueError('Повреждён текст расхождения')
        if not isinstance(item.get('reasons'),list) or not all(isinstance(x,str) for x in item['reasons']):
            raise ValueError('Повреждена причина расхождения')
    return sorted(items,key=lambda x:(x['start'],x['end'],x['id']))


class ReviewDialog(QDialog):
    """Only diagnostic text; selecting alternate text never modifies the meeting."""
    def __init__(self,parent,items,ignored,can_play,primary,alternate,on_ignore,stats=None,*,expanded=False):
        super().__init__(parent)
        self.setWindowTitle('Сверка распознавания')
        self.setObjectName('kiwiDialog')
        self.items=items
        self.ignored=set(ignored)
        self.can_play=can_play
        self.on_ignore=on_ignore
        self.stats=stats if isinstance(stats,dict) else {}
        self.expanded=expanded is True
        skipped=self.stats.get('skipped_rows',0)
        self.can_expand=not self.expanded and type(skipped) is int and skipped>0
        self.action=None
        outer=QVBoxLayout(self);outer.setContentsMargins(18,16,18,14);outer.setSpacing(8)
        scroll=QScrollArea();scroll.setWidgetResizable(True);scroll.setFrameShape(QFrame.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        body=QWidget();layout=QVBoxLayout(body);layout.setContentsMargins(0,0,3,0);layout.setSpacing(8)
        scroll.setWidget(body);outer.addWidget(scroll,1)
        self.caption=QLabel(); self.caption.setWordWrap(True); self.caption.setObjectName('mutedSmall')
        layout.addWidget(self.caption)
        scope=QLabel(scope_label(self.stats));scope.setTextFormat(Qt.PlainText);scope.setWordWrap(True);scope.setObjectName('mutedSmall')
        if scope.text():layout.addWidget(scope)
        if self.expanded:
            limit=QLabel('Расширенная сверка: до 10 минут аудио и 128 фрагментов. '
                         +('Часть кандидатов всё ещё не проверена.' if type(skipped) is int and skipped>0 else ''))
            limit.setWordWrap(True);limit.setObjectName('mutedSmall');layout.addWidget(limit)
        intro=QLabel(f'{primary} ↔ {alternate}. Расхождения не означают ошибку; сравните с аудио. Текст сам не заменяется.')
        intro.setWordWrap(True); intro.setTextFormat(Qt.PlainText); intro.setObjectName('mutedSmall')
        layout.addWidget(intro)
        self.list=QListWidget(); self.list.setObjectName('reviewIssues')
        self.list.setAccessibleName('Фрагменты с расхождениями'); self.list.setMinimumHeight(72)
        self.list.setMaximumHeight(min(176,max(76,len(items)*34+12)))
        self.list.setSizePolicy(QSizePolicy.Expanding,QSizePolicy.Expanding)
        layout.addWidget(self.list,1)
        self.detail=QLabel(); self.detail.setTextFormat(Qt.PlainText); self.detail.setWordWrap(True)
        layout.addWidget(self.detail)
        self.primary=QPlainTextEdit(); self.alternate=QPlainTextEdit()
        for title,field in [('Исходная расшифровка',self.primary),('Другая модель · только для сравнения',self.alternate)]:
            label=QLabel(title); label.setObjectName('mutedSmall'); layout.addWidget(label)
            field.setReadOnly(True); field.setAccessibleName(title); field.setMinimumHeight(50)
            field.setMaximumHeight(96); field.setSizePolicy(QSizePolicy.Expanding,QSizePolicy.Preferred)
            layout.addWidget(field)
        action_row=QHBoxLayout(); action_row.setSpacing(6)
        self.play=self._button('К записи','secondary',lambda:self._done('play'))
        self.edit=self._button('Исправить','go',lambda:self._done('edit'))
        self.ignore=self._button('Пропустить','secondary',self._skip)
        for b in (self.play,self.edit,self.ignore): action_row.addWidget(b)
        outer.addLayout(action_row)
        footer=QHBoxLayout(); footer.setSpacing(6)
        self.repeat=self._button('Проверить больше' if self.can_expand else 'Повторить сверку','quiet',
            lambda:self._done('expand' if self.can_expand else 'repeat'))
        self.repeat.setVisible(not self.expanded)
        self.repeat.setEnabled(not self.expanded)
        close=self._button('Закрыть','secondary',self.reject)
        footer.addWidget(self.repeat); footer.addStretch(); footer.addWidget(close); outer.addLayout(footer)
        self.error=QLabel();self.error.setObjectName('mutedSmall');self.error.setWordWrap(True);outer.addWidget(self.error)
        self.list.currentRowChanged.connect(self._selection)
        self._refresh()
        screen=self.screen() or parent.screen()
        area=screen.availableGeometry()
        self.resize(min(575,max(310,area.width()-32)),min(635,max(220,area.height()-48)))

    def _button(self,text,name,slot):
        b=QPushButton(text);b.setObjectName(name);b.setCursor(Qt.PointingHandCursor)
        b.setAutoDefault(False);b.clicked.connect(lambda:slot())
        return b

    def _item(self):
        index=self.list.currentRow()
        return self.items[index] if 0<=index<len(self.items) else None

    def _refresh(self):
        index=max(0,self.list.currentRow());self.list.blockSignals(True);self.list.clear()
        for item in self.items:
            ignored=item['id'] in self.ignored
            channel='Микрофон' if item['channel']=='mic' else 'Приложение'
            label=f'{time_label(item["start"])}–{time_label(item["end"])}   ·   {reasons_label(item["reasons"])}'
            if ignored:label+='   ·   Пропущено'
            widget=QListWidgetItem(label);widget.setToolTip(channel+' · '+label);widget.setSizeHint(QSize(0,34))
            self.list.addItem(widget)
        self.list.blockSignals(False)
        self.caption.setText(f'Фрагментов: {len(self.items)}  ·  Пропущено: {len(self.ignored)}'
            if self.items else 'Расхождений по проверяемым признакам не найдено. Это не гарантия точности.')
        if self.items:self.list.setCurrentRow(min(index,len(self.items)-1))
        self._selection()

    def _selection(self,*_):
        item=self._item();enabled=item is not None
        self.play.setEnabled(enabled and self.can_play);self.edit.setEnabled(enabled);self.ignore.setEnabled(enabled)
        self.ignore.setText('Вернуть' if enabled and item['id'] in self.ignored else 'Пропустить')
        self.detail.setText(('Микрофон' if item['channel']=='mic' else 'Звук приложения')+' · '+reasons_label(item['reasons']) if enabled else '')
        self.primary.setPlainText(item['primary'] if enabled else '')
        self.alternate.setPlainText(item['alternate'] if enabled else '')
        self.error.setText('Аудиофайл для воспроизведения недоступен.' if enabled and not self.can_play else '')

    def _done(self,action):
        item=self._item()
        if action=='expand' and not self.can_expand:return
        if action=='repeat' and self.expanded:return
        if action not in ('repeat','expand') and item is None:return
        self.action=(action,item['id'] if item else None)
        self.accept()

    def _skip(self):
        item=self._item()
        if not item:return
        ignore=item['id'] not in self.ignored
        try:self.on_ignore(item['id'],ignore)
        except (OSError,ValueError,RuntimeError) as exc:self.error.setText(str(exc));return
        if ignore:self.ignored.add(item['id'])
        else:self.ignored.discard(item['id'])
        self._refresh()
