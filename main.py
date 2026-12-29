import os, sys, traceback, threading, math, datetime, html, uuid, re
from collections import deque
from pathlib import Path
from copy import deepcopy
from storage import (load_settings, reconcile_recordings, raw_duration, has_raw, save_revision, RECOVERABLE, OperationCancelled,
                     is_completed_meeting, completed_recording, move_recording_to_trash, trashed_recordings, restore_recording)

if sys.platform == "win32":
    import ctypes

    def failure(t, e, tb):
        ctypes.windll.user32.MessageBoxW(
            None, "".join(traceback.format_exception(t, e, tb))[-1600:], "Kiwi", 16
        )

    sys.excepthook = failure
    libs = [
        os.add_dll_directory(str(Path(__file__).parent.resolve() / p))
        for p in ["PySide6", "sherpa_onnx/lib"]
        if (Path(__file__).parent / p).is_dir()
    ]
from PySide6.QtWidgets import *
from PySide6.QtGui import *
from PySide6.QtCore import *
from engine import *
from audio import Recorder, Player, windows, is_call, MIC_DISABLED
from review_ui import ReviewDialog, checked_items, time_label
from folder_storage import FolderStore, FolderError
from folder_ui import FolderPanel

VERSION = "0.4.0"


def button(text, slot, name=""):
    w = QPushButton(text)
    w.setObjectName(name)
    w.setCursor(Qt.PointingHandCursor)
    w.clicked.connect(lambda: slot())
    return w


def row(*items):
    layout = QHBoxLayout()
    layout.setSpacing(10)
    for it in items:
        if it is None:
            layout.addStretch()
        elif isinstance(it, tuple):
            layout.addWidget(*it)
        else:
            layout.addWidget(it)
    return layout


def combo(items):
    w = QComboBox()
    w.addItems(items)
    return w


def dialog(title, parent):
    """Scrollable forms keep actions reachable at 125–200% Windows scaling."""
    d = QDialog(parent)
    d.setWindowTitle(title)
    d.setObjectName("kiwiDialog")
    outer = QVBoxLayout(d)
    outer.setContentsMargins(18, 18, 18, 16)
    outer.setSpacing(12)
    scroll = QScrollArea(d)
    scroll.setWidgetResizable(True)
    scroll.setFrameShape(QFrame.NoFrame)
    scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
    content = QWidget()
    l = QFormLayout(content)
    l.setSpacing(10)
    l.setContentsMargins(3, 3, 3, 3)
    l.setFieldGrowthPolicy(QFormLayout.AllNonFixedFieldsGrow)
    l.setRowWrapPolicy(QFormLayout.WrapLongRows)
    scroll.setWidget(content)
    outer.addWidget(scroll, 1)
    d._form_outer, d._form_scroll, d._form_content = outer, scroll, content
    return d, l


def accept(d, l, text):
    cancel = button("Отмена", d.reject, "secondary")
    confirm = button(text, d.accept, "go")
    confirm.setDefault(True)
    d._form_outer.addLayout(row(None, cancel, confirm))
    d._form_content.adjustSize()
    screen = d.screen() or QApplication.primaryScreen()
    available = screen.availableGeometry()
    width = max(240, min(520, available.width() - 38))
    if available.width() < 650:
        l.setRowWrapPolicy(QFormLayout.WrapAllRows)
    d.resize(width, min(max(180, d._form_content.sizeHint().height() + 76),
                        max(180, available.height() - 68)))
    return d.exec() == QDialog.Accepted


class PlaybackSlider(QSlider):
    """Stock slider geometry/keyboard behavior, with a single completed seek."""
    seekRequested = Signal(int)

    def __init__(self,parent=None):
        super().__init__(Qt.Horizontal,parent)
        self._pointer_active=False
        self.actionTriggered.connect(self._action)
        self.sliderReleased.connect(self._release_without_pointer)

    def _action(self,_):
        if not self._pointer_active and not self.isSliderDown():
            self.seekRequested.emit(self.sliderPosition())

    def _release_without_pointer(self):
        if not self._pointer_active:
            self.seekRequested.emit(self.sliderPosition())

    def mousePressEvent(self,event):
        if event.button()==Qt.LeftButton:
            self._pointer_active=True
        super().mousePressEvent(event)
        if not event.isAccepted():
            self._pointer_active=False

    def mouseReleaseEvent(self,event):
        active=self._pointer_active and event.button()==Qt.LeftButton
        super().mouseReleaseEvent(event)
        if active:
            self._pointer_active=False
            self.seekRequested.emit(self.sliderPosition())

    def hideEvent(self,event):
        self._pointer_active=False
        super().hideEvent(event)

    def changeEvent(self,event):
        if event.type()==QEvent.EnabledChange and not self.isEnabled():
            self._pointer_active=False
        super().changeEvent(event)


class Dots(QWidget):
    """Only sample the measured level supplied by the recorder. Silence is flat."""
    def __init__(self, parent=None):
        super().__init__(parent)
        self.samples = deque([0.0] * 72, maxlen=72)
        self.setObjectName("levelWave")
        self.setMinimumHeight(18)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)

    def push(self, level):
        level = float(level)
        self.samples.append(max(0.0, min(1.0, level)) if math.isfinite(level) else 0.0)
        self.update()

    def clear(self):
        self.samples = deque([0.0] * 72, maxlen=72)
        self.update()

    def paintEvent(self, e):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(self.window().property("accent") or "#13552b"))
        n = max(1, min(len(self.samples), int(self.width() / 4)))
        samples = list(self.samples)[-n:]
        step = self.width() / n
        diameter = max(1.4, min(2.6, step / 2))
        middle = self.height() / 2
        for i, sample in enumerate(samples):
            height = diameter + sample * max(0, self.height() - diameter - 4)
            x = i * step + step / 2 - diameter / 2
            p.drawRoundedRect(QRectF(x, middle - height / 2, diameter, height),
                              diameter / 2, diameter / 2)


class Floating(QWidget):
    """Minimal mini recorder: measured waveform, draft note and Stop only."""
    def __init__(self,parent):
        super().__init__(parent)
        self.setWindowFlags(Qt.Tool|Qt.FramelessWindowHint|Qt.WindowStaysOnTopHint)
        self.setObjectName("floatingPanel");self.setAttribute(Qt.WA_StyledBackground,True)
        self.setAccessibleName("Мини-режим записи Kiwi")
        self.resize(430,54);self.setMinimumSize(300,54);self.setMaximumHeight(54)
        layout=QHBoxLayout(self);layout.setContentsMargins(8,7,8,7);layout.setSpacing(8)
        self.wave=Dots(self);self.wave.setMinimumWidth(75);self.wave.setMaximumWidth(110)
        self.wave.setFixedHeight(31);self.wave.setAccessibleName("Уровень звука записи")
        self.wave.setToolTip("Двойной щелчок — открыть основное окно")
        self.wave.installEventFilter(self)
        self.entry=QLineEdit();self.entry.setPlaceholderText("Заметка · Enter")
        self.entry.setAccessibleName("Быстрая заметка в мини-режиме")
        self.entry.returnPressed.connect(parent.note)
        self.stopBtn=button("",parent.stop,"go");self.stopBtn.setObjectName("miniStop")
        self.stopBtn.setAccessibleName("Завершить запись");self.stopBtn.setToolTip("Завершить запись")
        self.stopBtn.setFixedSize(38,36)
        layout.addWidget(self.wave);layout.addWidget(self.entry,1);layout.addWidget(self.stopBtn)
        self._drag_origin=None

    @property
    def samples(self):return self.wave.samples
    def push(self,level):self.wave.push(level)
    def clear(self):self.wave.clear()

    def eventFilter(self,obj,event):
        if obj is self.wave:
            if event.type()==QEvent.MouseButtonDblClick and event.button()==Qt.LeftButton:
                self._drag_origin=None;self.parent().restore();return True
            if event.type()==QEvent.MouseButtonPress and event.button()==Qt.LeftButton:
                self._drag_origin=event.globalPosition();return True
            if event.type()==QEvent.MouseMove and self._drag_origin is not None and event.buttons() & Qt.LeftButton:
                if (event.globalPosition()-self._drag_origin).manhattanLength()>QApplication.startDragDistance():
                    self._drag_origin=None
                    if self.windowHandle():self.windowHandle().startSystemMove()
                return True
            if event.type()==QEvent.MouseButtonRelease:self._drag_origin=None;return True
        return super().eventFilter(obj,event)

    def closeEvent(self,event):
        event.ignore();self.parent().restore()


def measured_levels(rec):
    """Recorder already reports peak PCM. Do not retain a stale peak on silence."""
    if rec.paused:
        return (0.0, 0.0)
    elapsed = rec.elapsed()
    out = []
    for i in range(2):
        peak = float(rec.level[i])
        if not math.isfinite(peak) or elapsed - rec.last[i] > 1.0:
            peak = 0.0
        # A gentle square-root response makes quiet speech visible while still
        # reporting exact silence and saturating only at a high level.
        out.append(math.sqrt(max(0.0, min(1.0, peak))))
    return tuple(out)


def _gear_path():
    # Symmetric six-tooth outline, centered on the same 24 px grid as all icons.
    points=[]
    for tooth in range(6):
        for offset,radius in ((-30,7.6),(-16,7.6),(-12,10.0),(12,10.0),(16,7.6)):
            angle=math.radians(tooth*60+offset-90)
            points.append(f'{12+radius*math.cos(angle):.3f},{12+radius*math.sin(angle):.3f}')
    return '<path d="M'+' L'.join(points)+'Z"/><circle cx="12" cy="12" r="3.15"/>'


def accent_swatch(color,border):
    pix=QPixmap(44,44);pix.setDevicePixelRatio(2);pix.fill(Qt.transparent)
    p=QPainter(pix);p.setRenderHint(QPainter.Antialiasing)
    p.setBrush(QColor(color));p.setPen(QPen(QColor(border),1.0));p.drawRoundedRect(QRectF(2,2,18,18),4,4);p.end()
    return QIcon(pix)


def ui_icon(name, color):
    paths = {
        "search": '<circle cx="10.5" cy="10.5" r="6.5"/><path d="m16 16 4 4"/>',
        "plus": '<path d="M12 5v14M5 12h14"/>',
        "settings": _gear_path(),
        "trash": '<path d="M3 6h18M9 6V3h6v3M5 6l1 14h12l1-14M10 10v6m4-6v6"/>',
        "edit": '<path d="m4 20 4-.8L20 7l-4-4L4 15zM13 6l4 4"/>',
        "mini": '<rect x="3" y="4" width="18" height="16" rx="2"/><rect x="12" y="12" width="7" height="5" rx="1"/>',
        "download": '<path d="M12 3v12m-5-5 5 5 5-5M4 17v4h16v-4"/>',
        "pause": '<rect x="6" y="4" width="4" height="16" rx="1.6" fill="currentColor" stroke="none"/><rect x="14" y="4" width="4" height="16" rx="1.6" fill="currentColor" stroke="none"/>',
        "stop": '<rect x="5" y="5" width="14" height="14" rx="2" fill="currentColor"/>',
        "play": '<path d="m7 4 14 8-14 8z" fill="currentColor"/>',
        "down": '<path d="M12 4v13m-5-5 5 5 5-5M4 21h16"/>',
        "bookmark": '<path d="M6 4h12v17l-6-4-6 4z"/>',
        "send": '<path d="m3 4 19 8-19 8 4-8zM7 12h15"/>',
        "refresh": '<path d="M3 12a9 9 0 1 1 3 6M3 5v7h7"/>',
    }
    raw = ('<svg xmlns="http://www.w3.org/2000/svg" width="32" height="32" '
           f'viewBox="0 0 24 24" color="{color}" fill="none" stroke="{color}" '
           'stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round">'
           +paths[name].replace("currentColor",color)+"</svg>").encode("utf-8")
    pix=QPixmap()
    pix.loadFromData(raw,"SVG")
    return QIcon(pix)


SPEAKER_LIGHT=("#126b54","#244ea3","#a63a48","#7544a5","#8c5a09","#0b637a","#7c5639","#8b386e","#365c30","#355d8f","#955021","#544293","#0f686a","#74443e","#485a63")
SPEAKER_DARK=("#74c9a6","#9bb8f4","#f2a0a7","#c9a7f2","#e9c681","#85d2e4","#d1ad8d","#e9a9d0","#a9c88a","#adc8e6","#f0b080","#b9b0f4","#78cacb","#dda39d","#b7c7d0")


def speaker_ids(data):
    """Stable per-row speaker identities; names are mutable presentation only.

    Legacy meetings derive IDs by first occurrence, and save them only on an
    actual edit. Fresh ASR stores grouped identities before automatic naming.
    """
    rows=data.get('rows',[]);timing=data.get('row_timing',[]);old=data.get('speaker_ids')
    if isinstance(old,list) and len(old)==len(rows) and all(isinstance(x,str) and re.fullmatch(r's[1-9]\d{0,6}',x) for x in old):return list(old)
    groups={};result=[]
    for i,row in enumerate(rows):
        name=str(row[1]);meta=timing[i] if isinstance(timing,list) and i<len(timing) and isinstance(timing[i],dict) else {}
        key=(meta.get('channel') or ('mic' if name=='Вы' else 'app'),name)
        if key not in groups:groups[key]='s'+str(len(groups)+1)
        result.append(groups[key])
    return result


def search_terms(query):
    return tuple(dict.fromkeys(x for x in query.casefold().split() if x))


def search_pattern(query):
    terms=search_terms(query)
    return re.compile('|'.join(re.escape(x) for x in sorted(terms,key=len,reverse=True)),re.IGNORECASE) if terms else None


def highlighted_text(value,pattern,bg,fg):
    text=str(value)
    def escape(x):return html.escape(x).replace('\n','<br>')
    if pattern is None:return escape(text)
    out=[];end=0
    for hit in pattern.finditer(text):
        out.append(escape(text[end:hit.start()]))
        out.append(f'<span style="background-color:{bg};color:{fg}">{escape(hit.group())}</span>')
        end=hit.end()
    out.append(escape(text[end:]));return ''.join(out)


def archive_records(root,query='',cancel=None):
    """Read/search local meeting metadata only. Called off-GUI for a query."""
    terms=search_terms(query);pattern=search_pattern(query);result=[]
    for p in sorted(Path(root).glob('20*/meeting.json'),reverse=True):
        if cancel is not None and cancel.is_set():return None
        try:
            if p.parent.is_symlink() or p.parent.resolve().parent!=Path(root).resolve():continue
            d=read(p);dt=datetime.datetime.fromisoformat(d['date'])
        except (OSError,ValueError,UnicodeError,KeyError,TypeError):continue
        title=d.get('title')
        if not isinstance(title,str):continue
        snippet='';section='title'
        if terms:
            misses=set(terms)
            title_fold=title.casefold();misses={x for x in misses if x not in title_fold}
            # Search fields separately to avoid allocating one enormous string.
            # Prefer a matching transcript/notes/summary snippet even when title matches.
            def fields():
                for key in ('rows','notes'):
                    seq=d.get(key,[])
                    for row in seq if isinstance(seq,list) else []:
                        if isinstance(row,(list,tuple)) and len(row)>=3:
                            yield key,str(row[1])+': '+str(row[2])
                if isinstance(d.get('summary'),str):yield 'summary',d['summary']
            for field,value in fields():
                if cancel is not None and cancel.is_set():return None
                folded=value.casefold();misses={x for x in misses if x not in folded}
                if not snippet:
                    hit=pattern.search(value)
                    if hit:
                        lo=max(0,hit.start()-28);hi=min(len(value),max(hit.end()+60,lo+100))
                        snippet=('…' if lo else '')+value[lo:hi].replace('\n',' ')+('…' if hi<len(value) else '')
                        section=field
                if not misses and snippet:break
            if misses:continue
        result.append((p.parent,title,dt,d.get('duration'),d.get('pending'),d.get('recording_state'),snippet,section))
    return result


class MeetingTitle(QLabel):
    activated=Signal()
    def mouseDoubleClickEvent(self,event):
        if event.button()==Qt.LeftButton:self.activated.emit();event.accept()
        else:super().mouseDoubleClickEvent(event)
    def keyPressEvent(self,event):
        if event.key() in (Qt.Key_F2,Qt.Key_Return,Qt.Key_Enter):self.activated.emit();event.accept()
        else:super().keyPressEvent(event)


class TranscriptBrowser(QTextBrowser):
    speakerActivated=Signal(QUrl)
    def __init__(self,parent=None):
        super().__init__(parent);self.keyboard_activation=False
    def mouseDoubleClickEvent(self,event):
        href=self.anchorAt(event.position().toPoint())
        if event.button()==Qt.LeftButton and href.startswith(('speaker:','text:')):
            action='rename-speaker:' if href.startswith('speaker:') else 'edit:'
            self.speakerActivated.emit(QUrl(action+href.split(':',1)[1]));event.accept();return
        super().mouseDoubleClickEvent(event)
    def keyPressEvent(self,event):
        self.keyboard_activation=event.key() in (Qt.Key_Return,Qt.Key_Enter)
        try:super().keyPressEvent(event)
        finally:self.keyboard_activation=False
    def contextMenuEvent(self,event):
        href=self.anchorAt(event.pos());menu=self.createStandardContextMenu(event.pos())
        rename=None
        if href.startswith(('speaker:','text:')):
            menu.addSeparator();rename=menu.addAction('Переименовать участника' if href.startswith('speaker:') else 'Изменить текст')
        chosen=menu.exec(event.globalPos())
        if rename is not None and chosen==rename:
            self.speakerActivated.emit(QUrl(('rename-speaker:' if href.startswith('speaker:') else 'edit:')+href.split(':',1)[1]))
        menu.deleteLater()


class MeetingDelegate(QStyledItemDelegate):
    """Compact dated archive. Keep the existing QListWidget data/selection."""
    def __init__(self, owner):
        super().__init__(owner.list)
        self.owner = owner

    def sizeHint(self, option, index):
        return QSize(1,29 if not index.data(Qt.UserRole) else 88 if index.data(Qt.UserRole+2) else 58)

    def paint(self, painter, option, index):
        owner = self.owner
        painter.save()
        painter.setRenderHint(QPainter.Antialiasing)
        rect = option.rect.adjusted(1, 1, -1, -1)
        if not index.data(Qt.UserRole):
            painter.setFont(QFont("Segoe UI", 9, QFont.DemiBold))
            painter.setPen(QColor(owner.muted))
            painter.drawText(rect.adjusted(6, 0, -6, 0), Qt.AlignVCenter, index.data())
            painter.restore()
            return
        selected = bool(option.state & QStyle.State_Selected)
        hover = bool(option.state & QStyle.State_MouseOver)
        if selected or hover:
            painter.setPen(Qt.NoPen)
            painter.setBrush(QColor(owner.soft if selected else owner.hover))
            painter.drawRoundedRect(rect, 6, 6)
        if selected:
            painter.setBrush(QColor(owner.accent))
            painter.drawRoundedRect(QRectF(rect.x(), rect.y()+7, 3, rect.height()-14), 2, 2)
        title, clock, duration = index.data(Qt.UserRole+1) or (index.data(), "", "")
        pen=QPen(QColor(owner.accentText),1.25)
        pen.setCapStyle(Qt.RoundCap)
        painter.setPen(pen)
        painter.setBrush(Qt.NoBrush)
        x,y=rect.x()+13,rect.y()+10
        painter.drawRoundedRect(QRectF(x-2.5,y,5,8),2.5,2.5)
        painter.drawArc(QRectF(x-5,y+2,10,11),180*16,180*16)
        painter.drawLine(QPointF(x,y+13),QPointF(x,y+16))
        painter.drawLine(QPointF(x-3,y+16),QPointF(x+3,y+16))
        content = rect.adjusted(27, 6, -8, -5)
        small = QFont("Segoe UI", 8)
        painter.setFont(small)
        painter.setPen(QColor(owner.muted))
        metric = QFontMetrics(small)
        clock_width = metric.horizontalAdvance(clock) + 7
        painter.drawText(QRect(content.right()-clock_width+1, content.top(),
                               clock_width, 18), Qt.AlignRight | Qt.AlignVCenter, clock)
        painter.drawText(QRect(content.left(), content.bottom()-13, content.width(), 15),
                         Qt.AlignLeft | Qt.AlignVCenter, duration)
        snippet=index.data(Qt.UserRole+2) or ""
        title_rect = QRect(content.left(), content.top(), max(15, content.width()-clock_width-2),
                           30 if snippet else content.height()-15)
        painter.setPen(QColor(owner.fg))
        painter.setFont(QFont("Segoe UI", 9, QFont.DemiBold if selected else QFont.Normal))
        painter.save()
        painter.setClipRect(title_rect)
        pattern=owner._search_pattern
        if pattern:
            def rich(text,rect,font,color):
                doc=QTextDocument();doc.setDefaultFont(font);doc.setDocumentMargin(0)
                doc.setHtml(f'<span style="color:{color}">'+highlighted_text(text,pattern,owner.match_bg,owner.match_fg)+'</span>')
                doc.setTextWidth(rect.width());painter.save();painter.setClipRect(rect)
                painter.translate(rect.topLeft());doc.drawContents(painter,QRectF(0,0,rect.width(),rect.height()));painter.restore()
            rich(title,title_rect,QFont("Segoe UI",9,QFont.DemiBold if selected else QFont.Normal),owner.fg)
        else:painter.drawText(title_rect, Qt.TextWordWrap | Qt.AlignTop, title)
        painter.restore()
        if snippet and pattern:
            sr=QRect(content.left(),content.top()+31,content.width(),max(18,content.height()-47))
            rich(snippet,sr,small,owner.muted)
        painter.restore()


class App(QWidget):
    result = Signal(object, object)
    status = Signal(str)
    searchResult = Signal(int,object)

    def __init__(self, startup_settings=None, recovered=None):
        super().__init__()
        self.setWindowTitle("Kiwi")
        self.resize(1200, 750)
        self.setMinimumSize(650, 430)
        self.conf, self.startup_warning = startup_settings if startup_settings is not None else load_settings(ROOT)
        restored, issues = recovered if recovered is not None else reconcile_recordings(ROOT)
        if restored or issues:
            self.startup_warning += (" " if self.startup_warning else "") + f"Восстановлено записей: {restored}; недоступно: {issues}. Проверьте историю."
        self.rec = None
        self.player = Player()
        self.busy = False
        self._cancel_event = None
        self.folder = None
        self.data = {}
        self.seen = set()
        self.live = False
        self.tickcount = 0
        self.result.connect(lambda f, x: f(x), Qt.QueuedConnection)
        self.status.connect(self.message)
        self.floating = Floating(self)
        self.tray = QSystemTrayIcon(self.windowIcon(), self)
        menu = QMenu(self)
        menu.addAction("Открыть Kiwi", self.restore)
        menu.addAction("Закладка", self.mark)
        menu.addAction("Завершить запись", self.stop)
        menu.addAction("Выйти", self.close)
        self.tray.setContextMenu(menu)
        self.tray.activated.connect(lambda _: self.restore())
        if self.tray.isSystemTrayAvailable():
            self.tray.show()
        self._source_name = ""
        self._microphone_name = "По умолчанию"
        self._render_context = None
        self._compact_layout = False
        self._active_play_index = None
        self._search_generation=0;self._search_cancel=None;self._search_pattern=None;self._search_pending=False
        self._search_timer=QTimer(self);self._search_timer.setSingleShot(True)
        self._search_timer.timeout.connect(self._start_search)
        self.searchResult.connect(self._finish_search,Qt.QueuedConnection)
        root_layout = QHBoxLayout(self)
        root_layout.setContentsMargins(0, 0, 0, 0)
        root_layout.setSpacing(0)
        self.side = QFrame()
        self.side.setObjectName("side")
        self.side.setFixedWidth(252)
        left = QVBoxLayout(self.side)
        left.setContentsMargins(14, 18, 14, 14)
        left.setSpacing(11)
        logo = QLabel()
        logo.setPixmap(QIcon(str(BASE / "logo.svg")).pixmap(34, 34))
        word = QLabel("Kiwi")
        word.setObjectName("brand")
        left.addLayout(row(logo, word, None))
        left.addSpacing(6)
        self.find = QLineEdit()
        self.find.setPlaceholderText("Поиск встреч")
        self.find.setAccessibleName("Поиск встреч")
        self.find.setMaxLength(512)
        self.findIcon=self.find.addAction(QIcon(),QLineEdit.LeadingPosition)
        self.find.setToolTip("Поиск по названию, расшифровке и заметкам · Ctrl+K")
        self.find.textChanged.connect(self._search_changed)
        left.addWidget(self.find)
        self.newBtn = button("Новая запись", self.new, "go")
        left.addWidget(self.newBtn)
        self.folderStore=FolderStore(ROOT)
        self.folderPanel=FolderPanel(self.folderStore,self.side)
        self.folderPanel.selected.connect(lambda *_:self.history())
        left.addWidget(self.folderPanel)
        self.list = QListWidget()
        self.list.setObjectName("history")
        self.list.setMouseTracking(True)
        self.list.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.list.setVerticalScrollMode(QAbstractItemView.ScrollPerPixel)
        self.list.setItemDelegate(MeetingDelegate(self))
        self.list.itemClicked.connect(self.open_item)
        self.list.itemActivated.connect(self.open_item)
        self.list.itemDoubleClicked.connect(self.archive_double_click)
        self.list.setContextMenuPolicy(Qt.CustomContextMenu)
        self.list.customContextMenuRequested.connect(self.archive_menu)
        self.list.setAccessibleName("История встреч")
        left.addWidget(self.list, 1)
        self.trashBtn=button("Корзина",self.show_trash,"quiet")
        self.trashBtn.setAccessibleName("Корзина записей")
        self.trashBtn.setToolTip("Восстановить встречи из локальной корзины")
        left.addWidget(self.trashBtn)
        self.settingsBtn = button("Настройки", self.settings, "quiet")
        self.settingsBtn.setAccessibleName("Настройки")
        left.addWidget(self.settingsBtn)
        self.localLabel = QLabel("●  Данные на этом компьютере")
        self.localLabel.setObjectName("mutedSmall")
        self.localLabel.setWordWrap(True)
        left.addWidget(self.localLabel)
        root_layout.addWidget(self.side)
        right = QWidget()
        root_layout.addWidget(right, 1)
        self.rightLayout = QVBoxLayout(right)
        v = self.rightLayout
        v.setContentsMargins(26, 22, 26, 19)
        v.setSpacing(11)

        self.kicker = QLabel("НОВАЯ ВСТРЕЧА")
        self.kicker.setObjectName("kicker")
        self.kicker.setAccessibleName("Состояние встречи")
        v.addWidget(self.kicker)
        self.title=MeetingTitle("Новая встреча")
        self.title.activated.connect(self.rename)
        self.title.setFocusPolicy(Qt.StrongFocus)
        self.title.setObjectName("heading")
        self.title.setTextFormat(Qt.PlainText)
        self.title.setWordWrap(True)
        self.title.setAccessibleName("Название встречи")
        self.title.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.title.setMinimumHeight(36)
        self.renameBtn = button("", self.rename, "quiet")
        self.renameBtn.setAccessibleName("Переименовать встречу")
        self.renameBtn.setToolTip("Переименовать встречу")
        self.exportBtn = button("Экспорт", self.export, "secondary")
        self.reprocessBtn = button("Повторить обработку",
                                   lambda: self.reprocess(), "secondary")
        self.reprocessBtn.setAccessibleName("Повторная обработка аудио")
        self.reprocessBtn.setToolTip("Повторная обработка сохранённой записи")
        self.mini = button("Мини-режим", self.compact, "secondary")
        self.mini.setToolTip("Компактный режим")
        self.deleteBtn=button("",lambda:self.delete_recording(),"quiet")
        self.deleteBtn.setAccessibleName("Переместить запись в корзину")
        self.deleteBtn.setToolTip("Переместить запись в корзину")
        self.headingRow = row((self.title, 1), self.renameBtn, self.mini, self.reprocessBtn, self.exportBtn,self.deleteBtn)
        v.addLayout(self.headingRow)
        self.meta = QLabel()
        self.meta.setObjectName("mutedSmall")
        self.meta.setWordWrap(True)
        self.meta.setTextFormat(Qt.PlainText)
        v.addWidget(self.meta)
        self.info = QLabel()
        self.info.setWordWrap(True)
        self.info.setTextFormat(Qt.PlainText)
        self.info.setAccessibleName("Состояние и ошибки записи")
        self.info.hide()
        self.info.setObjectName("info")
        self.cancelBtn=button('Отменить обработку',self.cancel_current)
        self.cancelBtn.setAccessibleName('Отменить после текущего шага')
        self.cancelBtn.setToolTip('Остановка после текущего безопасного шага. Запись и предыдущий результат сохраняются.')
        self.cancelBtn.hide()
        v.addLayout(row((self.info,1),self.cancelBtn))

        self.recordBar = QFrame()
        self.recordBar.setObjectName("recordBar")
        self.recordLayout = QGridLayout(self.recordBar)
        self.recordLayout.setContentsMargins(14, 11, 14, 11)
        self.recordLayout.setHorizontalSpacing(14)
        self.recordLayout.setVerticalSpacing(4)
        self.recStatus = QLabel("●  Запись идёт")
        self.recStatus.setObjectName("recordingStatus")
        self.recStatus.setAccessibleName("Состояние записи")
        self.clock = QLabel("00:00")
        self.clock.setObjectName("recordClock")
        self.clock.setAccessibleName("Длительность записи")
        self.trackHint = QLabel("Две отдельные дорожки")
        self.trackHint.setObjectName("mutedSmall")
        self.trackHint.setWordWrap(True)
        self.recordStatusWidget = QWidget()
        self.recordStatusWidget.setObjectName("recordInner")
        timer_layout = QVBoxLayout(self.recordStatusWidget)
        timer_layout.setContentsMargins(0,0,0,0)
        timer_layout.setSpacing(2)
        timer_layout.addWidget(self.recStatus)
        timer_layout.addWidget(self.clock)
        timer_layout.addWidget(self.trackHint)

        self.channelsWidget = QWidget()
        self.channelsWidget.setObjectName("recordInner")
        channel_layout = QGridLayout(self.channelsWidget)
        channel_layout.setContentsMargins(0,0,0,0)
        channel_layout.setHorizontalSpacing(8)
        channel_layout.setVerticalSpacing(6)
        self.micLabel = QLabel("Микрофон · Вы")
        self.appLabel = QLabel("Звук приложения")
        for label in (self.micLabel,self.appLabel):
            label.setObjectName("channelLabel")
            label.setWordWrap(True)
            label.setMaximumWidth(145)
        self.wave = Dots()
        self.wave.setFixedHeight(24)
        self.wave.setAccessibleName("Измеренный уровень микрофона")
        self.waveApp = Dots()
        self.waveApp.setFixedHeight(24)
        self.waveApp.setAccessibleName("Измеренный уровень приложения")
        channel_layout.addWidget(self.micLabel,0,0)
        channel_layout.addWidget(self.wave,0,1)
        channel_layout.addWidget(self.appLabel,1,0)
        channel_layout.addWidget(self.waveApp,1,1)
        channel_layout.setColumnStretch(1,1)

        self.pauseBtn = button("", self.pause, "secondary")
        self.pauseBtn.setAccessibleName("Пауза записи")
        self.pauseBtn.setToolTip("Пауза записи")
        self.stopBtn = button("Завершить", self.stop, "go")
        self.stopBtn.setAccessibleName("Завершить запись")
        self.recordActions = QWidget()
        self.recordActions.setObjectName("recordInner")
        ctl = row(self.pauseBtn,self.stopBtn)
        ctl.setContentsMargins(0,0,0,0)
        ctl.setSpacing(6)
        self.recordActions.setLayout(ctl)
        self.recordLayout.addWidget(self.recordStatusWidget,0,0)
        self.recordLayout.addWidget(self.channelsWidget,0,1)
        self.recordLayout.addWidget(self.recordActions,0,2)
        self.recordLayout.setColumnStretch(1,1)
        v.addWidget(self.recordBar)

        self.tabs = QTabBar()
        self.tabs.setObjectName("meetingTabs")
        self.tabs.setExpanding(False)
        self.tabs.setDrawBase(False)
        self.tabs.setAccessibleName("Раздел встречи")
        for t in ["Расшифровка", "Саммари", "Закладки"]:
            self.tabs.addTab(t)
        self.jumpBtn = button("К последней реплике", self.jump_to_last, "quiet")
        self.jumpBtn.setAccessibleName("К последней реплике")
        self.jumpBtn.setToolTip("Прокрутить к последней реплике")
        self.reviewBtn=button("Сверить речь",self.review_recording,"quiet")
        self.reviewBtn.setAccessibleName("Сверка распознавания")
        self.reviewBtn.setToolTip("Сравнить расшифровку с другой локальной моделью")
        v.addLayout(row(self.tabs,None,self.reviewBtn,self.jumpBtn))
        line=QFrame()
        line.setObjectName("divider")
        line.setFixedHeight(1)
        v.addWidget(line)

        self.tools = QWidget()
        self.kind=QComboBox();self.kind.setAccessibleName("Шаблон саммари")
        self.kind.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.kind.setMinimumContentsLength(12)
        self.kind.setMaximumWidth(360)
        self.templateBtn=button("Шаблоны",self.manage_templates,"secondary")
        self.templateBtn.setAccessibleName("Управление пользовательскими шаблонами саммари")
        self.templateBtn.setToolTip("Создать, изменить или удалить пользовательский шаблон")
        self.summaryBtn = button("Создать саммари", self.summarize, "go")
        self.tools.setLayout(row((self.kind,1),self.templateBtn,self.summaryBtn,None))
        self.reload_summary_templates()
        v.addWidget(self.tools)
        self.view=TranscriptBrowser()
        self.view.speakerActivated.connect(self.link)
        self.view.setObjectName("transcript")
        self.view.setAccessibleName("Расшифровка встречи")
        self.view.setOpenLinks(False)
        self.view.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.view.anchorClicked.connect(self.link)
        v.addWidget(self.view, 1)

        self.playBar = QFrame()
        self.playBar.setObjectName("player")
        self.slider = PlaybackSlider()
        self.slider.setAccessibleName("Позиция записи")
        self.slider.seekRequested.connect(lambda value: self.seek(value))
        self.position = QLabel()
        self.position.setObjectName("mutedSmall")
        self.position.setAccessibleName("Текущее время и длительность")
        self.playBtn = button("", self.play, "go")
        self.playBtn.setAccessibleName("Воспроизвести или приостановить")
        self.rate = combo(["1×", "1.25×", "1.5×", "2×"])
        self.rate.setObjectName("playbackRate")
        self.rate.setAccessibleName("Скорость воспроизведения")
        self.rate.currentIndexChanged.connect(
            lambda i: setattr(self.player, "speed", [1, 1.25, 1.5, 2][i])
        )
        self.rate.currentIndexChanged.connect(self._rate_width)
        self.playBar.setLayout(row(self.playBtn,self.position,(self.slider,1),self.rate))
        v.addWidget(self.playBar)

        self.noteBar = QFrame()
        self.noteBar.setObjectName("composer")
        self.entry = QLineEdit()
        self.entry.setPlaceholderText("Записать важное…")
        self.entry.setAccessibleName("Быстрая заметка")
        self.entry.returnPressed.connect(self.note)
        self.entry.textChanged.connect(self.floating.entry.setText)
        self.floating.entry.textChanged.connect(self.entry.setText)
        self.noteTime = QLabel("00:00")
        self.noteTime.setObjectName("timeChip")
        mark = button("", self.mark, "secondary")
        self.markBtn = mark
        mark.setAccessibleName("Поставить закладку")
        mark.setToolTip("Закладка · Ctrl+Alt+B")
        self.noteButton = button("Добавить", self.note, "go")
        self.noteBar.setLayout(row(self.noteTime,(self.entry,1),mark,self.noteButton))
        v.addWidget(self.noteBar)
        self.searchShortcut = QShortcut(QKeySequence("Ctrl+K"), self)
        self.searchShortcut.activated.connect(lambda: self.find.setFocus())
        self.renameShortcut=QShortcut(QKeySequence("F2"),self)
        self.renameShortcut.activated.connect(self.rename)
        self.tabs.currentChanged.connect(self.render)
        self.list.setTextElideMode(Qt.ElideRight)
        self.theme()
        self.history()
        self.render()
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.tick)
        self.timer.start(100)
        self.hotkeys = []
        if sys.platform == "win32":
            for i, key in enumerate("RB", 1):
                if ctypes.windll.user32.RegisterHotKey(
                    int(self.winId()), i, 0x4003, ord(key)
                ):
                    self.hotkeys.append(i)
        if not ready():
            QTimer.singleShot(100, self.setup)
        elif self.list.count() > 1:
            self.open_item(self.list.item(1))
        if self.startup_warning:
            self.message(self.startup_warning)

    def nativeEvent(self, kind, ptr):
        if sys.platform == "win32":
            from ctypes.wintypes import MSG

            m = MSG.from_address(int(ptr))
            if m.message == 0x312:
                QTimer.singleShot(
                    0,
                    (
                        self.mark
                        if m.wParam == 2
                        else (self.stop if self.rec else self.new)
                    ),
                )
                return True, 0
        return False, 0

    def _responsive(self):
        if not hasattr(self, "recordLayout"):
            return
        compact = self.width() < 930
        self.side.setFixedWidth(174 if self.width() < 810 else 218 if compact else 252)
        self.rightLayout.setContentsMargins(*( (15, 15, 15, 12) if compact else (26,22,26,19) ))
        self.recordStatusWidget.setMinimumWidth(132 if compact else 154)
        for label in (self.micLabel,self.appLabel):
            label.setFixedWidth(112 if compact else 132)
        self.jumpBtn.setText("Конец" if compact else "К последней реплике")
        self.reviewBtn.setText("Сверка" if compact else "Сверить речь")
        self.templateBtn.setText('' if compact else 'Шаблоны')
        self.mini.setText("" if compact else "Мини-режим")
        self.reprocessBtn.setText("" if compact else "Повторить обработку")
        if compact != self._compact_layout:
            self._compact_layout = compact
            for w in (self.recordStatusWidget,self.channelsWidget,self.recordActions):
                self.recordLayout.removeWidget(w)
            self.recordLayout.addWidget(self.recordStatusWidget,0,0)
            if compact:
                self.recordLayout.addWidget(self.recordActions,0,1,Qt.AlignRight)
                self.recordLayout.addWidget(self.channelsWidget,1,0,1,2)
            else:
                self.recordLayout.addWidget(self.channelsWidget,0,1)
                self.recordLayout.addWidget(self.recordActions,0,2)
            self.recordLayout.setColumnStretch(0,0)
            self.recordLayout.setColumnStretch(1,1)
            self.recordLayout.setColumnStretch(2,0)
            if hasattr(self,"fg"):
                self.render()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._responsive()

    def _rate_width(self,*_):
        fm=self.rate.fontMetrics()
        self.rate.setFixedWidth(fm.horizontalAdvance(self.rate.currentText())+42)
        self.rate.view().setMinimumWidth(max(fm.horizontalAdvance(self.rate.itemText(i)) for i in range(self.rate.count()))+42)

    def jump_to_last(self):
        bar = self.view.verticalScrollBar()
        bar.setValue(bar.maximum())

    def theme(self):
        t = self.conf.get("theme", 0)
        dark = t == 2 or (
            t == 0 and QApplication.styleHints().colorScheme() == Qt.ColorScheme.Dark
        )
        bg, side, fg, stroke, soft, muted, hover, subtle = (
            ("#171918", "#202321", "#f4f4ef", "#484b47", "#313f35",
             "#b3b9b1", "#2a302a", "#242924")
            if dark else
            ("#ffffff", "#f5f4f2", "#151715", "#dededb", "#e6eee3",
             "#60665e", "#ebede8", "#f7f8f5")
        )
        default = "#a7cc8e" if dark else "#13552b"
        chosen = QColor(self.conf.get("color",default))
        self.accent = chosen.name() if chosen.isValid() else default

        def luminance(c):
            color = QColor(c)
            channels = [color.redF(), color.greenF(), color.blueF()]
            channels = [v/12.92 if v<=.04045 else ((v+.055)/1.055)**2.4 for v in channels]
            return sum(a*b for a,b in zip(channels,(.2126,.7152,.0722)))

        def contrast(a,b):
            high,low = sorted((luminance(a),luminance(b)),reverse=True)
            return (high+.05)/(low+.05)

        ink = max(("#121712","#ffffff"),key=lambda x:contrast(x,self.accent))
        self.accentText = self.accent if min(contrast(self.accent,bg),
                               contrast(self.accent,soft)) >= 4.5 else fg
        self.fg, self.soft, self.muted, self.hover, self.subtle = fg,soft,muted,hover,subtle
        self.bg, self.stroke = bg,stroke
        self.match_bg="#e8cb75" if dark else "#f6df9e"
        self.match_fg="#211c11"
        self.speaker_palette=SPEAKER_DARK if dark else SPEAKER_LIGHT
        self.setProperty("accent", self.accent)
        self.floating.setProperty("accent", self.accent)
        self._icon_ink=ink
        self.floating.stopBtn.setIcon(ui_icon("stop",ink))
        self.floating.stopBtn.setIconSize(QSize(16,16))
        self.findIcon.setIcon(ui_icon("search",muted))
        for widget,name,color in (
            (self.newBtn,"plus",ink),(self.settingsBtn,"settings",muted),
            (self.trashBtn,"trash",muted),(self.deleteBtn,"trash",muted),(self.templateBtn,"settings",muted),
            (self.renameBtn,"edit",muted),(self.exportBtn,"download",fg),
            (self.mini,"mini",fg),(self.reprocessBtn,"refresh",fg),
            (self.pauseBtn,"play" if self.rec and self.rec.paused else "pause",fg),
            (self.stopBtn,"stop",ink),(self.jumpBtn,"down",muted),
            (self.playBtn,"pause" if self.player.stream else "play",ink),
            (self.markBtn,"bookmark",fg),(self.noteButton,"send",ink),
        ):
            widget.setIcon(ui_icon(name,color))
            widget.setIconSize(QSize(16,16))
        red = "#f08b7c" if dark else "#b72f28"
        control_accent = self.accent if contrast(self.accent,bg) >= 3 else fg
        # Qt QSS uses bundled SVG paths rather than old Windows native arrows.
        # The normal and disabled glyph remain legible on either surface.
        arrow_theme = "dark" if dark else "light"
        down_arrow = (BASE / f"control-chevron-down-{arrow_theme}.svg").as_posix()
        up_arrow = (BASE / f"control-chevron-up-{arrow_theme}.svg").as_posix()
        check_arrow = (BASE / ("control-check-dark.svg" if ink == "#121712" else "control-check-light.svg")).as_posix()
        control_border = "#6e786f" if dark else "#8c9789"
        track = "#454c46" if dark else "#c5cec2"
        thumb = "#747f75" if dark else "#8a9686"
        self.setStyleSheet(f"""
            QWidget{{background:{bg};color:{fg};font:14px "Segoe UI","DejaVu Sans"}}
            QFrame#side{{background:{side};border-right:1px solid {stroke}}}
            QFrame#side QLabel,QFrame#side QListWidget,QFrame#side QPushButton#quiet{{background:{side}}}
            QFrame#side QPushButton#go,QFrame#side QPushButton#quiet{{text-align:left;padding-left:9px}}
            QLabel#brand{{font-size:25px;font-weight:650}}
            QLabel#heading{{font-size:27px;font-weight:650}}
            QLabel#kicker{{font-size:11px;font-weight:600;color:{muted}}}
            QLabel#mutedSmall{{font-size:12px;color:{muted};background:transparent}}
            QLabel#channelLabel{{font-size:12px;color:{muted};background:transparent}}
            QLabel#recordingStatus{{font-size:12px;font-weight:600;color:{red};background:transparent}}
            QLabel#recordClock{{font-size:27px;font-weight:650;background:transparent}}
            QLabel#timeChip{{background:{soft};color:{self.accentText};font-size:12px;font-weight:650;
                             padding:6px 8px;border-radius:4px}}
            QLabel#info{{background:{soft};color:{fg};padding:8px;border-radius:6px;font-size:13px}}
            QLabel#infoError{{background:{subtle};color:{fg};padding:8px;border-left:3px solid {red};
                              border-radius:4px;font-size:13px}}
            QPushButton,QComboBox,QSpinBox,QCheckBox,QTabBar,QListWidget,QMenu,QLineEdit,QPlainTextEdit,QTextBrowser,QLabel{{outline:0}}
            QPushButton{{border:1px solid transparent;border-radius:7px;padding:8px 11px;font-weight:500;
                         min-height:18px}}
            QPushButton:hover{{background:{hover}}}
            QPushButton#quiet{{color:{muted};padding:5px 7px}}
            QPushButton#go,QFrame#side QPushButton#go{{background:{self.accent};color:{ink};font-weight:600}}
            QPushButton#go:hover{{border:1px solid {fg}}}
            QPushButton#secondary,QPushButton#accentSwatch{{background:{bg};border:1px solid {stroke}}}
            QPushButton#accentSwatch{{text-align:left;padding:5px 9px}}
            QPushButton#accentSwatch:hover{{background:{subtle}}}
            QPushButton:disabled{{color:{muted};background:{subtle}}}
            QPushButton:focus,QLineEdit:focus,QPlainTextEdit:focus{{border:1px solid {control_accent}}}
            QLineEdit,QPlainTextEdit{{border:1px solid {stroke};border-radius:7px;padding:7px}}
            QComboBox,QSpinBox{{background:{bg};color:{fg};border:1px solid {control_border};
                              border-radius:7px;padding:6px 29px 6px 9px;min-height:18px;
                              selection-background-color:{soft};selection-color:{fg}}}
            QComboBox:hover,QSpinBox:hover{{background:{subtle}}}
            QComboBox:focus,QComboBox:on,QSpinBox:focus{{border:1px solid {control_accent}}}
            QComboBox:disabled,QSpinBox:disabled{{background:{subtle};color:{muted};border-color:{stroke}}}
            QComboBox::drop-down{{subcontrol-origin:padding;subcontrol-position:top right;
                                 width:27px;border:none;background:transparent}}
            QComboBox::down-arrow{{image:url("{down_arrow}");width:14px;height:14px}}
            QComboBox#playbackRate{{padding:6px 6px 6px 8px}}
            QComboBox#playbackRate::drop-down{{width:21px}}
            QComboBox QAbstractItemView{{background:{bg};color:{fg};outline:none;
                                        border:1px solid {control_border};border-radius:6px;padding:4px;
                                        selection-background-color:{soft};selection-color:{self.accentText}}}
            QComboBox QAbstractItemView::item{{min-height:28px;padding:3px 7px;border-radius:4px}}
            QComboBox QAbstractItemView::item:hover{{background:{hover}}}
            QComboBox QAbstractItemView::item:selected{{background:{soft};color:{self.accentText}}}
            QSpinBox::up-button,QSpinBox::down-button{{subcontrol-origin:border;width:24px;
                     height:15px;margin-right:3px;background:transparent;border:0;border-radius:4px}}
            QSpinBox::up-button{{subcontrol-position:top right;margin-top:3px}}
            QSpinBox::down-button{{subcontrol-position:bottom right;margin-bottom:3px}}
            QSpinBox::up-button:hover,QSpinBox::down-button:hover{{background:{hover}}}
            QSpinBox::up-button:pressed,QSpinBox::down-button:pressed{{background:{soft}}}
            QSpinBox::up-arrow{{image:url("{up_arrow}");width:11px;height:11px}}
            QSpinBox::down-arrow{{image:url("{down_arrow}");width:11px;height:11px}}
            QCheckBox{{spacing:8px;min-height:24px}}
            QCheckBox::indicator{{width:16px;height:16px;border:1px solid {control_border};
                                  border-radius:4px;background:{bg}}}
            QCheckBox::indicator:hover,QCheckBox::indicator:focus{{border-color:{control_accent}}}
            QCheckBox::indicator:checked{{background:{self.accent};border-color:{control_accent};
                                          image:url("{check_arrow}")}}
            QCheckBox::indicator:disabled{{background:{subtle};border-color:{stroke}}}
            QLineEdit{{background:{bg}}}
            QFrame#composer QLineEdit{{border:none;background:transparent;padding:5px}}
            QFrame#composer QLineEdit:focus{{border-bottom:1px solid {self.accent}}}
            QListWidget,QTextBrowser{{border:none;outline:none}}
            QListWidget::item{{padding:0px}}
            QListWidget#reviewIssues{{background:{bg};border:1px solid {stroke};border-radius:7px;padding:4px}}
            QListWidget#reviewIssues::item{{padding:5px 8px;border-radius:4px}}
            QListWidget#reviewIssues::item:hover{{background:{hover}}}
            QListWidget#reviewIssues::item:selected{{background:{soft};color:{self.accentText}}}
            QTabBar::tab{{outline:0;padding:8px 12px;border-bottom:2px solid transparent;
                         font-size:14px;color:{muted}}}
            QTabBar::tab:selected{{color:{self.accentText};border-bottom:2px solid {self.accent};font-weight:600}}
            QTabBar::tab:selected:focus{{border-bottom:2px solid {control_accent};outline:0}}
            QCheckBox:focus{{border:1px solid {control_accent};border-radius:5px}}
            QMenu::item:selected{{background:{soft};color:{self.accentText}}}
            QToolButton{{background:{bg};color:{fg};border:1px solid {stroke};border-radius:7px;padding:5px 8px;outline:0}}
            QToolButton:hover{{background:{hover}}}
            QToolButton:focus{{border:1px solid {control_accent}}}
            QToolButton::menu-indicator{{image:none;width:0px}}
            QFrame#divider{{background:{stroke}}}
            QFrame#recordBar,QFrame#player{{background:{subtle};border:1px solid {stroke};border-radius:9px}}
            QWidget#recordInner,QWidget#levelWave,QFrame#player QLabel{{background:transparent}}
            QFrame#composer{{background:{bg};border:1px solid {stroke};border-radius:9px}}
            QWidget#floatingPanel{{background:{bg};border:1px solid {stroke};border-radius:9px}}
            QWidget#floatingPanel QWidget#levelWave{{background:transparent;border:none}}
            QWidget#floatingPanel QLineEdit{{padding:6px 8px;min-height:18px}}
            QPushButton#miniStop{{background:{self.accent};color:{ink};padding:0px;border:1px solid transparent;border-radius:7px}}
            QPushButton#miniStop:hover{{border:1px solid {fg}}}
            QSlider:horizontal{{background:transparent;min-height:26px}}
            QSlider:vertical{{background:transparent;min-width:26px}}
            QSlider::groove:horizontal{{height:4px;background:{track};border-radius:2px}}
            QSlider::groove:vertical{{width:4px;background:{track};border-radius:2px}}
            QSlider::sub-page:horizontal,QSlider::add-page:vertical{{background:{control_accent};border-radius:2px}}
            QSlider::add-page:horizontal,QSlider::sub-page:vertical{{background:{track};border-radius:2px}}
            QSlider::handle:horizontal{{width:16px;margin:-6px 0;border-radius:8px;background:{control_accent}}}
            QSlider::handle:vertical{{height:16px;margin:0 -6px;border-radius:8px;background:{control_accent}}}
            QSlider::handle:hover{{border:2px solid {bg}}}
            QSlider::handle:focus,QSlider::handle:pressed{{border:2px solid {fg}}}
            QSlider::handle:disabled,QSlider::sub-page:horizontal:disabled,
            QSlider::add-page:vertical:disabled{{background:{thumb}}}
            QScrollBar:vertical{{width:9px;margin:2px;background:transparent;border:none}}
            QScrollBar:horizontal{{height:9px;margin:2px;background:transparent;border:none}}
            QScrollBar::handle:vertical{{background:{thumb};border-radius:4px;min-height:24px}}
            QScrollBar::handle:horizontal{{background:{thumb};border-radius:4px;min-width:24px}}
            QScrollBar::handle:hover,QScrollBar::handle:pressed{{background:{control_accent}}}
            QScrollBar::add-line:vertical,QScrollBar::sub-line:vertical{{height:0;border:none}}
            QScrollBar::add-line:horizontal,QScrollBar::sub-line:horizontal{{width:0;border:none}}
            QScrollBar::add-page,QScrollBar::sub-page{{background:transparent;border:none}}
            QScrollArea{{border:none;background:{bg}}}
        """)
        self.floating.setStyleSheet(self.styleSheet())
        self._rate_width()
        self.view.document().setDefaultStyleSheet(
            f"body {{ color:{fg}; font-family:'Segoe UI'; font-size:15px; }} "
            f"a {{ color:{self.accentText}; text-decoration:none; }} "
        )
        self.list.viewport().update()
        self._responsive()

    def message(self, s=""):
        if getattr(self,'busy',False) and self._cancel_event is not None and self._cancel_event.is_set():
            s='Отмена запрошена · дождитесь завершения текущего безопасного шага'
        s = str(s)
        lowered=s.lower()
        warning = any(word in lowered for word in (
            "ошибка","не началась","не удалось","нет сигнала","отключён",
            "источник закрыт","речь не обнаружена","wasapi"))
        name="infoError" if warning else "info"
        if self.info.objectName()!=name:
            self.info.setObjectName(name)
            self.info.style().unpolish(self.info)
            self.info.style().polish(self.info)
        self.info.setText(s)
        self.info.setVisible(bool(s))

    def job_progress(self, message):
        event=self._cancel_event
        if event is not None and event.is_set():raise OperationCancelled()
        if message:self.status.emit(message)

    def cancel_current(self):
        if not self.busy or self._cancel_event is None:return
        self._cancel_event.set()
        self.cancelBtn.setEnabled(False)
        self.message('Отмена запрошена · дождитесь завершения текущего безопасного шага')

    def worker(self, job, finish, on_error=None):
        if self.busy:return
        self.busy=True
        event=threading.Event()
        self._cancel_event=event
        self.cancelBtn.setEnabled(True);self.cancelBtn.show()
        self.render()

        def fail(exc):
            if on_error:
                try:on_error(exc)
                except Exception as journal_error:
                    self.message('Ошибка обработки и сохранения журнала · '+str(journal_error))
                    self.render();return
            if isinstance(exc,OperationCancelled):
                self.message('Обработка отменена. Данные и предыдущий результат сохранены.')
            else:self.message('Ошибка · '+str(exc))
            self.render()

        def done(x):
            self.busy=False;self._cancel_event=None;self.cancelBtn.hide()
            self.message()
            if event.is_set() and not isinstance(x,Exception):x=OperationCancelled()
            if isinstance(x,Exception):fail(x);return
            try:finish(x);self.render()
            except Exception as exc:fail(exc)

        def run():
            try:
                if event.is_set():raise OperationCancelled()
                x=job()
                if event.is_set():raise OperationCancelled()
            except Exception as exc:x=exc
            self.result.emit(done,x)

        threading.Thread(target=run,daemon=True).start()

    def setup(self):
        if self.busy:
            return
        if (
            QMessageBox.question(
                self,
                "Kiwi · первый запуск",
                f"Доступно ядер CPU: {os.cpu_count()}. Обработка на этом компьютере.\n\nЗагрузить русскую модель речи и разделение голосов?\nСаммари загружается отдельно при первом запросе.",
            )
            == QMessageBox.Yes
        ):
            self.worker(
                lambda: download(FILES[:3], self.job_progress),
                lambda _: self.message("Готово · нажмите «Новая запись»"),
            )

    def _asr_selector(self, config):
        """Explicit optional offline engine choice; never downloads on change."""
        choice=QComboBox()
        choice.setAccessibleName('Модель распознавания речи')
        choice.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        choice.setMinimumContentsLength(12)
        choice.addItem('Zipformer · стандартная',ASR_STANDARD)
        choice.addItem('GigaAM v3 · экспериментальная',ASR_GIGA)
        choice.setCurrentIndex(max(0,choice.findData(asr_engine(config))))
        info=QLabel()
        info.setWordWrap(True);info.setObjectName('mutedSmall')
        def describe(*_):
            if choice.currentData()==ASR_GIGA:
                state='Модель загружена и проверена.' if giga_ready() else 'Требуется отдельная загрузка (~229 МБ).'
                info.setText('Лучше на части чистых и сложных записей, но может хуже распознавать тихую речь и шум. '
                             'После загрузки работает локально. '+state)
            else:
                info.setText('Обычная локальная модель. Рекомендуется по умолчанию, в том числе для тихой речи и шума.')
        choice.currentIndexChanged.connect(describe);describe()
        return choice,info

    def _save_settings(self,c):
        try:write(ROOT/'settings.json',c)
        except (OSError,ValueError) as exc:
            self.message('Не удалось сохранить настройки · '+str(exc));return False
        self.conf=c;self.theme();self.render()
        return True

    def _download_giga(self,activate_settings=None,*,review_only=False):
        """Opt-in model installation; do not capture/reprocess during download.

        Only a completed integrity check can activate a requested new default.
        A meeting-specific download never auto-starts processing or changes
        settings. A failed/interrupted download leaves the prior state intact.
        """
        if self.busy or self.rec:
            self.message('Завершите запись или текущую операцию перед загрузкой модели.');return
        purpose=('После успешной проверки модель станет выбранной по умолчанию.' if activate_settings is not None
                 else 'После загрузки снова нажмите «Сверить речь»; сверка сама не начнётся.' if review_only
                 else 'После загрузки повторно выберите модель для этой записи; обработка сама не начнётся.')
        if QMessageBox.question(self,'Загрузка GigaAM v3',
            'Загрузить экспериментальную русскую модель (~229 МБ)?\n'
            'Стандартная модель и существующие записи сохраняются.\n'+purpose,
            QMessageBox.Yes|QMessageBox.No,QMessageBox.No)!=QMessageBox.Yes:
            return
        def job():
            download(GIGA_FILES,self.job_progress)
            self.job_progress('Проверка модели GigaAM v3…')
            if not giga_ready(force=True):raise ValueError('Модель GigaAM не прошла проверку. Выбор не изменён.')
        def finish(_):
            if activate_settings is not None:
                if self._save_settings(activate_settings):self.message('GigaAM v3 готова · выбрана в настройках.')
            elif review_only:self.message('GigaAM v3 готова. Снова нажмите «Сверить речь».')
            else:self.message('GigaAM v3 готова. Для обработки снова выберите её в меню записи.')
        self.worker(job,finish)

    def _search_changed(self,*_):
        self._search_generation+=1
        if self._search_cancel:self._search_cancel.set()
        self._search_timer.stop()
        query=self.find.text().strip()
        self._search_pattern=search_pattern(query)
        if query:
            self._search_pending=True;self.list.clear()
            self._search_timer.start(125)
        else:
            self._search_pending=False;self._apply_history(archive_records(ROOT));self.render()

    def _start_search(self):
        generation=self._search_generation;query=self.find.text().strip()
        if not query:return
        event=threading.Event();self._search_cancel=event;root=ROOT
        self.render()
        def run():
            try:records=archive_records(root,query,event)
            except (OSError,ValueError,TypeError,UnicodeError):records=[]
            if records is not None and not event.is_set():
                try:self.searchResult.emit(generation,records)
                except RuntimeError:pass # App was closed; no stale UI writes.
        threading.Thread(target=run,daemon=True).start()

    def _finish_search(self,generation,records):
        if generation!=self._search_generation:return
        self._search_pending=False;self._apply_history(records)

    def history(self):
        if self.find.text().strip():self._search_changed();return
        self._apply_history(archive_records(ROOT))

    def _apply_history(self,records):
        if not self.find.text().strip() and self.folderPanel.selected_id is not None:
            try:
                state=self.folderStore.snapshot();selected=self.folderPanel.selected_id
                records=[entry for entry in records if state.assignments.get(entry[0].name)==selected]
            except FolderError as exc:self.message("Папки недоступны · "+str(exc))
        self.list.clear();day="";today=datetime.date.today()
        for folder,title,dt,dur,pending,state,snippet,section in records:
            if day!=dt.date():
                day=dt.date();label={0:"Сегодня",1:"Вчера"}.get((today-day).days,day.strftime("%d.%m.%Y"))
                item=QListWidgetItem(label,self.list);item.setFlags(Qt.NoItemFlags)
            item=QListWidgetItem(dt.strftime("%H:%M")+"   "+title,self.list)
            item.setData(Qt.UserRole,folder)
            if folder==self.folder and self.rec:duration_label="Запись идёт"
            elif state=="error":duration_label="Требует проверки"
            elif pending:duration_label="Ожидает обработки"
            elif isinstance(dur,(int,float)) and math.isfinite(dur) and dur>=0:duration_label=stamp(dur)
            else:duration_label=""
            item.setData(Qt.UserRole+1,(title,dt.strftime("%H:%M"),duration_label))
            item.setData(Qt.UserRole+2,snippet);item.setData(Qt.UserRole+3,section)
            item.setToolTip(title+(" · "+duration_label if duration_label else "")+("\n"+snippet if snippet else ""))
            item.setFont(QFont("Segoe UI",10))
            if folder==self.folder:self.list.setCurrentItem(item)

    def archive_double_click(self,item):
        folder=item.data(Qt.UserRole)
        if not folder or self.busy or self.rec:return
        # Defer until QListWidget has finished emitting itemActivated. The
        # rename refreshes the archive and invalidates the old item object.
        def rename_selected():
            if self.folder==folder and not self.busy and not self.rec:self.rename()
        QTimer.singleShot(0,rename_selected)

    def archive_menu(self,pos):
        if self.busy or self.rec:return
        item=self.list.itemAt(pos)
        folder=item.data(Qt.UserRole) if item else None
        if not folder:return
        try:completed_recording(ROOT,folder);deletable=True
        except (OSError,ValueError,TypeError,UnicodeError):deletable=False
        menu=QMenu(self)
        rename=menu.addAction(ui_icon("edit",self.muted),"Переименовать")
        move=menu.addAction("Переместить в папку…")
        action=menu.addAction(ui_icon("trash",self.muted),"Переместить в корзину")
        action.setEnabled(deletable)
        chosen=menu.exec(self.list.viewport().mapToGlobal(pos))
        if chosen==action and deletable:self.delete_recording(folder)
        elif chosen==move:self.folderPanel.move_meeting(Path(folder).name,self)
        elif chosen==rename:
            if self.folder!=folder:self.open_item(item)
            if self.folder==folder and not self.busy:self.rename()

    def _confirm_trash(self,title):
        box=QMessageBox(QMessageBox.Question,"Переместить в корзину",
            "",QMessageBox.Yes|QMessageBox.No,self)
        box.setTextFormat(Qt.PlainText)
        box.setText("Переместить встречу «"+title+"» в корзину? Аудио, заметки и предыдущие версии сохранятся; восстановить запись можно в разделе «Корзина».")
        box.setDefaultButton(QMessageBox.No)
        box.button(QMessageBox.Yes).setText("В корзину")
        box.button(QMessageBox.No).setText("Отмена")
        return box.exec()==QMessageBox.Yes

    def delete_recording(self,folder=None):
        if self.busy or self.rec:return
        folder=folder if folder is not None else self.folder
        if not folder:return
        try:data=completed_recording(ROOT,folder)
        except (OSError,ValueError,TypeError,UnicodeError) as exc:self.message(str(exc));return
        if not self._confirm_trash(data['title']):return
        if self.busy or self.rec:return
        active=bool(self.folder and Path(folder).resolve()==self.folder.resolve())
        try:
            if active:self.player.stop()
            move_recording_to_trash(ROOT,folder)
        except (OSError,ValueError,TypeError,UnicodeError) as exc:
            self.message("Не удалось переместить запись · "+str(exc));return
        if active:
            self.folder=None;self.data={};self.player.pos=0;self._active_play_index=None
            self.tabs.setCurrentIndex(0)
        self.history();self.render()
        self.message("Запись в корзине. Можно восстановить в разделе «Корзина».")

    def show_trash(self):
        if self.busy or self.rec:return
        try:meetings=trashed_recordings(ROOT)
        except (OSError,ValueError,TypeError,UnicodeError) as exc:self.message("Корзина недоступна · "+str(exc));return
        d=QDialog(self);d.setObjectName("kiwiDialog");d.setWindowTitle("Корзина записей")
        layout=QVBoxLayout(d);layout.setContentsMargins(18,16,18,14);layout.setSpacing(10)
        info=QLabel("Записи в корзине остаются на диске вместе с аудио и предыдущими версиями. Выберите встречу, чтобы вернуть её в архив." if meetings else "Корзина пуста.")
        info.setWordWrap(True);info.setObjectName("mutedSmall");layout.addWidget(info)
        items=QListWidget();items.setObjectName("reviewIssues");items.setAccessibleName("Записи в корзине")
        for folder,data in meetings:
            entry=QListWidgetItem(datetime.datetime.fromisoformat(data['date']).strftime('%d.%m.%Y %H:%M')+"  ·  "+data['title'])
            entry.setData(Qt.UserRole,folder);entry.setSizeHint(QSize(0,38));items.addItem(entry)
        layout.addWidget(items,1)
        restore=button("Восстановить",d.accept,"go");close=button("Закрыть",d.reject,"secondary")
        restore.setEnabled(bool(meetings));restore.setDefault(False)
        items.currentRowChanged.connect(lambda index:restore.setEnabled(index>=0))
        layout.addLayout(row(None,close,restore))
        if meetings:items.setCurrentRow(0)
        area=d.screen().availableGeometry();d.resize(min(510,area.width()-32),min(420,area.height()-48))
        if d.exec()!=QDialog.Accepted or not items.currentItem():return
        if self.busy or self.rec:return
        folder=items.currentItem().data(Qt.UserRole)
        try:restore_recording(ROOT,folder)
        except (OSError,ValueError,TypeError,UnicodeError) as exc:self.message("Не удалось восстановить запись · "+str(exc));return
        self.history();self.render();self.message("Запись восстановлена в архиве.")

    def open_item(self, item):
        path=item.data(Qt.UserRole)
        if not path or self.busy or self.rec:return
        try:d=read(path/'meeting.json')
        except (OSError,ValueError,UnicodeError) as exc:
            self.message('Запись недоступна · '+str(exc));return
        self.player.stop()
        self.player.pos=0
        self._active_play_index=None
        self.folder=path
        self.data=d
        if 'duration' not in self.data or self.data.get('pending'):
            self.data['duration']=max(self.data.get('duration',0),raw_duration(path))
        section=item.data(Qt.UserRole+3) if self._search_pattern else None
        self.tabs.setCurrentIndex(1 if section=='summary' else 2 if section=='notes' else 0)
        self.message(self.data.get('recovery_error',''))
        self.render()
        if self._search_pattern:
            for term in search_terms(self.find.text()):
                cursor=self.view.document().find(term)
                if not cursor.isNull():cursor.clearSelection();self.view.setTextCursor(cursor);self.view.ensureCursorVisible();break
        if self.data.get('pending') and has_raw(path) and ready():
            if QMessageBox.question(self,'Kiwi','Завершить обработку сохранённых дорожек?')==QMessageBox.Yes:
                self.process()

    def save(self):
        if not self.folder:return False
        try:
            write(self.folder/'meeting.json',self.data)
            return True
        except (OSError,ValueError,UnicodeError) as exc:
            self.message('Не удалось сохранить данные · '+str(exc))
            return False

    def rename(self):
        if not self.data or self.busy:
            return
        s, ok = QInputDialog.getText(
            self, "Название встречи", "Название", text=self.data["title"]
        )
        if ok and s.strip() and s.strip()!=self.data['title']:
            old=deepcopy(self.data);self.data['title']=s.strip();self.data['manual']=True
            if not self.save():self.data=old
            self.history();self.render()

    def _render_document(self, body, tab, active):
        bar = self.view.verticalScrollBar()
        previous = bar.value()
        at_end = bar.maximum() - previous <= 12
        ctx = (self.folder, tab, active)
        same = ctx == self._render_context
        page = (f'<html><body style="color:{self.fg};font-family:Segoe UI;'
                f'font-size:15px">{body}</body></html>')
        if getattr(self,"_last_html",None) != page or not same:
            self.view.setHtml(page)
            self._last_html = page
            if active and tab == 0 and (not same or at_end):
                bar.setValue(bar.maximum())
            elif same:
                bar.setValue(min(previous,bar.maximum()))
            else:
                bar.setValue(0)
        self._render_context = ctx

    def render(self, *_):
        d = self.data
        active = self.rec is not None
        tab = self.tabs.currentIndex()
        pending = bool(d.get("pending"))
        state = d.get("recording_state",d.get("status",""))
        error = d.get("recovery_error")
        title = d.get("title","Новая встреча")
        self.title.setTextFormat(Qt.RichText if self._search_pattern else Qt.PlainText)
        self.title.setText(highlighted_text(title,self._search_pattern,self.match_bg,self.match_fg) if self._search_pattern else title)
        self.title.setToolTip(title)
        self.title.setAccessibleName(title)
        self.renameBtn.setEnabled(bool(d) and not self.busy)
        stopping=bool(active and getattr(self.rec,"_stop_requested",False))
        if stopping:
            kicker="ТРЕБУЕТ ЗАВЕРШЕНИЯ"
        elif active:
            kicker = "ЗАПИСЬ НА ПАУЗЕ" if self.rec.paused else "ТЕКУЩАЯ ВСТРЕЧА"
        elif self.busy:
            kicker = "ОБРАБОТКА"
        elif error or state=="error":
            kicker = "ТРЕБУЕТ ПРОВЕРКИ"
        elif pending or state in ("starting","recording","stopping","pending"):
            kicker = "ОЖИДАЕТ ОБРАБОТКИ"
        elif d:
            kicker = "ЗАВЕРШЕНА"
        else:
            kicker = "НОВАЯ ВСТРЕЧА"
        self.kicker.setText(kicker)
        meta = []
        if d.get("date"):
            try:
                meta.append(datetime.datetime.fromisoformat(d["date"]).strftime("%d.%m.%Y · %H:%M"))
            except (TypeError,ValueError):
                pass
        if active and self._source_name:
            meta.append(self._source_name)
        if not active and isinstance(d.get("duration"),(int,float)):
            meta.append(stamp(d["duration"]))
        if active:
            meta.append("Предварительная расшифровка")
        elif pending:
            meta.append("Обработка ещё не завершена")
        if not active and d.get('rows') and d.get('asr_engine') in (ASR_STANDARD,ASR_GIGA):
            meta.append('GigaAM v3' if d['asr_engine']==ASR_GIGA else 'Zipformer')
        self.meta.setText("    ·    ".join(meta))
        self.meta.setVisible(bool(meta))
        if error and not self.info.text() and not active and not self.busy:
            self.message("Ошибка восстановления · " + str(error))
        self.recordBar.setVisible(active)
        self.mini.setVisible(active)
        self.exportBtn.setVisible(bool(d) and not active)
        self.exportBtn.setEnabled(bool(d) and not active and not self.busy)
        audio_exists = bool(self.folder and has_raw(self.folder))
        has_reprocess = callable(getattr(self,"reprocess",None))
        self.reprocessBtn.setVisible(bool(d) and not active and audio_exists and has_reprocess)
        self.reprocessBtn.setEnabled(not self.busy and not active)
        reprocess_label = "Завершить обработку" if pending else "Повторить обработку"
        self.reprocessBtn.setText("" if self._compact_layout else reprocess_label)
        self.reprocessBtn.setToolTip(reprocess_label)
        self.reprocessBtn.setAccessibleName(reprocess_label)
        self.newBtn.setEnabled(not active and not self.busy)
        self.settingsBtn.setEnabled(not self.busy)
        self.trashBtn.setEnabled(not self.busy and not active)
        self.folderPanel.setEnabled(not self.busy and not active)
        self.deleteBtn.setVisible(bool(self.folder and is_completed_meeting(d) and not active))
        self.deleteBtn.setEnabled(not self.busy and not active)
        self.tools.setVisible(tab == 1 and bool(d) and not active)
        self.summaryBtn.setEnabled(bool(d.get("rows")) and not active and not self.busy)
        self.templateBtn.setEnabled(not active and not self.busy)
        count = len(d.get("notes",[]))
        self.tabs.setTabText(2, "Закладки" + (f"  {count}" if count else ""))
        self.noteBar.setVisible(active and not stopping)
        self.pauseBtn.setEnabled(not stopping)
        self.floating.stopBtn.setEnabled(bool(active and not stopping))
        self.floating.entry.setEnabled(bool(active and not stopping))
        self.jumpBtn.setVisible(tab == 0 and bool(d))
        self.reviewBtn.setVisible(tab==0 and self._review_eligible())
        self.reviewBtn.setEnabled(not self.busy and not active)
        self.playBar.setVisible(
            bool(self.folder and (self.folder / "play.wav").exists() and not active)
        )
        self.playBtn.setEnabled(not self.busy)
        self.slider.setEnabled(not self.busy)
        if self.playBar.isVisible():
            length=int(d.get("duration",0))
            self.slider.setMaximum(length)
            if not self.slider.isSliderDown():
                self.slider.setValue(int(self.player.pos))
            self.position.setText(stamp(self.player.pos) + " / " + stamp(length))
        if active:
            self.micLabel.setText("Микрофон · Вы" if getattr(self.rec,"has_mic",True)
                                  else "Микрофон выключен")
            self.micLabel.setToolTip(self._microphone_name)
            self.appLabel.setText("Звук · " + (self._source_name or "Приложение"))
            self.appLabel.setToolTip(self._source_name or "Звук приложения")
            self.appLabel.setMaximumWidth(145)
        if not d:
            self._render_document(
                f'<h3 style="color:{self.fg}">Начните первую запись</h3>'
                f'<p style="color:{self.muted}">Нажмите «Новая запись» и выберите окно встречи и микрофон.</p>'
                '<p>Ctrl + Alt + R　Начать или завершить<br>Ctrl + Alt + B　Поставить закладку</p>',
                tab,active)
            return
        if tab == 1:
            raw=d.get("summary") if isinstance(d.get("summary"),str) else "После встречи выберите шаблон и нажмите «Создать саммари»."
            # Match text before HTML escaping; preserve genuine timestamp anchors.
            chunks=[];end=0
            for hit in re.finditer(r"\[(\d+:\d+(?::\d+)?)\]",raw):
                chunks.append(highlighted_text(raw[end:hit.start()],self._search_pattern,self.match_bg,self.match_fg))
                chunks.append(f'<a href="time:{hit.group(1)}">'+highlighted_text(hit.group(1),self._search_pattern,self.match_bg,self.match_fg)+'</a>')
                end=hit.end()
            chunks.append(highlighted_text(raw[end:],self._search_pattern,self.match_bg,self.match_fg));body=''.join(chunks)
            stale = ('<p style="font-weight:600">Расшифровка или заметки изменены. '
                     'Обновите саммари вручную.</p>' if d.get("summary_stale") else "")
            self._render_document(
                f'<p style="font-size:12px;color:{self.muted}">Саммари создаётся вручную. '
                'Проверяйте решения и поручения по расшифровке.</p>'+stale+'<p>'+body+'</p>',
                tab,active)
            return
        lines = [];identifiers=speaker_ids(d)
        for i,(t,s,x) in enumerate(d.get("rows",[])):
            if tab == 0:
                lines.append((t,s,x,"edit:"+str(i)))
        for i,(t,s,x) in enumerate(d.get("notes",[])):
            lines.append((t,s,x,"note:"+str(i)))

        def a(url, txt, color):
            safe=highlighted_text(txt,self._search_pattern,self.match_bg,self.match_fg)
            if active or self.busy:
                return f'<span style="color:{color}">{safe}</span>'
            return f'<a style="color:{color};text-decoration:none" href="{url}">{safe}</a>'

        header = ("Личные заметки и закладки" if tab==2 else
                  "Двойной щелчок по тексту или имени — редактировать" if not active else
                  "Распознавание · микрофон и звук приложения")
        flag="Предварительная" if active or pending else ""
        out=(f'<table width="100%" cellspacing="0" cellpadding="5"><tr>'
             f'<td style="font-size:12px;color:{self.muted}">{header}</td>'
             f'<td align="right" style="font-size:12px;color:{self.accentText}">{flag}</td>'
             '</tr></table><table width="100%" cellspacing="0" cellpadding="11">')
        for t,s,x,op in sorted(lines):
            is_note=op.startswith("note:")
            current=(op.startswith("edit:") and self._active_play_index is not None
                     and op=="edit:"+str(self._active_play_index))
            style = f' bgcolor="{self.soft if is_note else self.subtle}"' if is_note or current else ""
            time_color=self.accentText if current or is_note else self.muted
            time_cell = f'<td width="69" style="font-size:13px">{a("time:"+stamp(t),stamp(t),time_color)}</td>'
            dot = "▪" if is_note else "●"
            row_index=int(op.split(':',1)[1])
            speaker_color=self.accentText if is_note else self.speaker_palette[(int(identifiers[row_index][1:])-1)%len(self.speaker_palette)]
            dot_cell=f'<td width="14" style="color:{speaker_color};font-size:12px">{dot}</td>'
            speaker_op='speaker:'+op.split(':',1)[1] if op.startswith('edit:') else op
            speaker=f'<b>{a(speaker_op,s,speaker_color)}</b>'
            if op.startswith("edit:"):
                index=int(op.split(":",1)[1]);timing=d.get("row_timing",[])
                if not isinstance(timing,list):timing=[]
                if index<len(timing) and isinstance(timing[index],dict) and timing[index].get("overlap"):
                    speaker+=f'<br><small style="color:{self.muted}">Возможное перекрытие голосов · спикер условный</small>'
                identity=self._speaker_evidence(index)
                if identity:
                    evidence=identity.get('evidence',[])
                    source=time_label(evidence[0].get('start',0)) if evidence else ''
                    speaker+=f'<br><small>{a("identity:"+str(index),"Авто · "+source,self.muted)}</small>'
            text_op='text:'+op.split(':',1)[1] if op.startswith('edit:') else op
            text=a(text_op,x,self.fg)
            if self._compact_layout:
                out+=f'<tr{style}>{time_cell}{dot_cell}<td style="font-size:14px">{speaker}<br>{text}</td></tr>'
            else:
                out+=f'<tr{style}>{time_cell}{dot_cell}<td width="146" style="font-size:13px">{speaker}</td><td>{text}</td></tr>'
        out+="</table>"
        if not lines:
            out+=f'<p style="color:{self.muted}">'+(
                "Нет закладок" if tab==2 else "Ожидание речи…" if active
                else "Нет распознанных реплик")+"</p>"
        elif active and tab==0:
            out+=f'<p style="color:{self.muted};font-size:12px">Новые реплики появятся здесь</p>'
        self._render_document(out,tab,active)

    def _review_eligible(self):
        d=self.data
        return bool(self.folder and d.get('rows') and has_raw(self.folder) and
                    not self.rec and not d.get('pending') and
                    d.get('recording_state',d.get('status','completed'))=='completed')

    def _review_has_timing(self):
        rows=self.data.get('rows');timing=self.data.get('row_timing')
        return isinstance(rows,list) and isinstance(timing,list) and bool(rows) and len(rows)==len(timing)

    def _review_check(self,folder,report):
        import review_asr
        if folder!=self.folder or self.busy or not self._review_eligible():
            raise ValueError('Активная запись изменилась или недоступна.')
        if not self._review_has_timing():raise ValueError('Нет временных границ реплик для сверки.')
        rows=self.data.get('rows',[])
        items=checked_items(report,rows)
        if (folder/'review.json').is_symlink():raise ValueError('Файл сверки недоступен: символическая ссылка.')
        timing=self.data.get('row_timing',[])
        for item in items:
            raw=folder/('mic.raw' if item['channel']=='mic' else 'app.raw')
            if raw.is_symlink() or not raw.is_file() or item['end']>raw.stat().st_size//2/16000+.10:
                raise ValueError('Фрагмент выходит за границы локальной аудиодорожки.')
            if isinstance(timing,list) and len(timing)==len(rows):
                for i in item['row_indices']:
                    meta=timing[i]
                    if isinstance(meta,dict) and meta.get('channel') not in (None,item['channel']):
                        raise ValueError('Канал фрагмента не совпадает с исходной репликой.')
            primary=' '.join(str(rows[i][2]) for i in item['row_indices'])
            if ' '.join(primary.split())!=' '.join(item['primary'].split()):
                raise ValueError('Исходные реплики расхождения не совпадают с расшифровкой.')
        if not review_asr.review_valid(folder,self.data,report):
            raise ValueError('Расшифровка или дорожки изменились. Выполните сверку заново.')
        return items

    @staticmethod
    def _asr_label(value):
        return 'GigaAM v3' if value==ASR_GIGA else 'Zipformer'

    def review_recording(self):
        if self.busy or not self._review_eligible():return
        if not self._review_has_timing():
            self.message('Для сверки нужны временные границы реплик. Повторите обработку записи с сохранением прежней версии.');return
        folder=self.folder
        path=folder/'review.json'
        if path.is_symlink():self.message('Файл сверки недоступен: символическая ссылка.');return
        if path.exists():
            try:
                report=read(path)
                self._review_check(folder,report)
            except (OSError,ValueError,TypeError,UnicodeError):
                self.message('Предыдущая сверка устарела или повреждена. Исходная запись сохранена.')
            else:
                self._show_review(folder,report);return
        self._start_review()

    def _start_review(self, *, expanded=False, previous_report=None):
        import review_asr
        if self.busy or not self._review_eligible():return
        if not self._review_has_timing():
            self.message('Для сверки нужны временные границы реплик. Повторите обработку записи с сохранением прежней версии.');return
        folder=self.folder;source=deepcopy(self.data)
        if previous_report is not None:
            try:self._review_check(folder,previous_report)
            except (OSError,ValueError,TypeError,UnicodeError) as exc:self.message(str(exc));return
        if expanded:
            stats=previous_report.get('stats',{}) if isinstance(previous_report,dict) else {}
            skipped=stats.get('skipped_rows',0) if isinstance(stats,dict) else 0
            if (previous_report is None or previous_report.get('expanded') is True or
                    type(skipped) is not int or skipped<=0):return
        alternate=review_asr.alternate_engine(source)
        primary=ASR_GIGA if alternate==ASR_STANDARD else ASR_STANDARD
        if alternate==ASR_GIGA and not giga_ready():
            self._download_giga(review_only=True);return
        if not ready():
            self.message('Стандартная локальная модель отсутствует или повреждена. Загрузите проверенные файлы перед сверкой.');return
        purpose=('Расширенная сверка до 10 минут аудио и 128 фрагментов может занять больше времени. '
                 'До успешного завершения предыдущий результат сохранится.\n' if expanded else '')
        if QMessageBox.question(self,'Сверка распознавания',
            purpose+'Сравнить '+self._asr_label(primary)+' с '+self._asr_label(alternate)+' локально?\n'
            'Обработка может занять время. Слова и числа могут различаться в обеих моделях. '
            'Сверка не меняет текст, саммари, настройки и не отправляет аудио.',
            QMessageBox.Yes|QMessageBox.No,QMessageBox.No)!=QMessageBox.Yes:return
        self.player.stop()
        def finish(report):
            items=self._review_check(folder,report)
            report=deepcopy(report);report['expanded']=bool(expanded)
            ignored=set()
            if (previous_report is not None and report.get('source_signature') and
                    previous_report.get('source_signature')==report['source_signature']):
                raw_ignored=previous_report.get('ignored_ids',[])
                if isinstance(raw_ignored,list):ignored={x for x in raw_ignored if isinstance(x,str)}
            report['ignored_ids']=sorted(ignored&{x['id'] for x in items})
            write(folder/'review.json',report)
            self.message('Сверка готова · расшифровка не изменена')
            self._show_review(folder,report)
        def job():
            event=self._cancel_event
            try:
                budget=dict(max_audio_seconds=600,max_windows=128) if expanded else {}
                return review_asr.run_review(folder,source,self.job_progress,
                    cancelled=lambda: bool(event and event.is_set()),**budget)
            except getattr(review_asr,'ReviewCancelled',OperationCancelled) as exc:
                raise OperationCancelled() from exc
        self.worker(job,finish)

    def _show_review(self,folder,report):
        try:items=self._review_check(folder,report)
        except (OSError,ValueError,TypeError,UnicodeError) as exc:self.message(str(exc));return
        ids={x['id'] for x in items}
        raw_ignored=report.get('ignored_ids',[])
        ignored={x for x in raw_ignored if isinstance(x,str) and x in ids} if isinstance(raw_ignored,list) else set()
        def ignore(issue_id,should_ignore):
            current_items=self._review_check(folder,report)
            if issue_id not in {x['id'] for x in current_items}:raise ValueError('Фрагмент устарел.')
            changed=set(ignored)
            if should_ignore:changed.add(issue_id)
            else:changed.discard(issue_id)
            staged=deepcopy(report);staged['ignored_ids']=sorted(changed)
            write(folder/'review.json',staged)
            ignored.clear();ignored.update(changed);report.update(staged)
        dlg=ReviewDialog(self,items,ignored,(folder/'play.wav').is_file(),
            self._asr_label(report.get('primary_engine')),self._asr_label(report.get('alternate_engine')),ignore,
            report.get('stats'),expanded=report.get('expanded') is True)
        if dlg.exec()!=QDialog.Accepted or not dlg.action:return
        action,issue_id=dlg.action
        if action in ('repeat','expand'):
            self._start_review(expanded=action=='expand',previous_report=report);return
        try:
            items=self._review_check(folder,report)
            item=next((x for x in items if x['id']==issue_id),None)
            if item is None:raise ValueError('Фрагмент устарел.')
        except (OSError,ValueError,TypeError,UnicodeError) as exc:self.message(str(exc));return
        if action=='play':
            if (folder/'play.wav').is_file():self.seek(item['start'])
            else:self.message('Аудиофайл для воспроизведения недоступен.')
        elif action=='edit':
            indices=item['row_indices'];index=indices[0]
            if len(indices)>1:
                d,l=dialog('Выберите реплику',self)
                info=QLabel('Фрагмент включает несколько реплик. Выберите одну для ручного изменения.');info.setWordWrap(True);l.addRow(info)
                choice=QComboBox();choice.setAccessibleName('Реплика для ручного исправления')
                for i in indices:
                    t,s,x=self.data['rows'][i]
                    choice.addItem(f'{time_label(t)} · {s} · {str(x)[:48]}',i)
                l.addRow(choice)
                if not accept(d,l,'Редактировать'):return
                index=choice.currentData()
            try:self._review_check(folder,report)
            except (OSError,ValueError,TypeError,UnicodeError) as exc:self.message(str(exc));return
            before=deepcopy(self.data.get('rows',[]))
            self.link(QUrl('edit:'+str(index)),preserve_summary=True)
            if self.data.get('rows')!=before:
                self.message('Правка сохранена вместе с предыдущей версией. Для актуальных расхождений выполните сверку заново.')

    def _speaker_evidence(self,index):
        rows=self.data.get('rows',[])
        if not 0<=index<len(rows):return None
        for item in self.data.get('speaker_name_evidence',[]) if isinstance(self.data.get('speaker_name_evidence',[]),list) else []:
            if isinstance(item,dict) and isinstance(item.get('row_indices'),list) and index in item['row_indices'] and item.get('name')==rows[index][1]:return item
        return None

    def _speaker_suggestions(self,index):
        try:
            from speaker_identity import analyze
            from speaker_names import SpeakerNames
            try:known=SpeakerNames(ROOT).list_names()
            except (OSError,ValueError):known=[]
            rows=self.data.get('rows',[]);timing=self.data.get('row_timing',[])
            if not isinstance(timing,list) or len(timing)!=len(rows):return []
            report=analyze(rows,timing,known,allow_auto=False)
            return [x for x in report.get('items',[]) if x.get('speaker')==rows[index][1] and x.get('name') and x.get('status') in ('suggestion','conflict')][:5]
        except (ImportError,OSError,ValueError,TypeError,KeyError,IndexError,RuntimeError):return []

    @staticmethod
    def _identity_note(item):
        evidence=item.get('evidence',[])
        if not isinstance(evidence,list) or not evidence:return str(item.get('reason',''))
        first=evidence[0];return f"{item.get('reason','')} · {time_label(first.get('start',0))}\n{first.get('quote','')}"

    def link(self, url, *, preserve_summary=False):
        if ':' not in url.toString():return
        typ,arg=url.toString().split(':',1)
        if typ=='identity':typ='rename-speaker'
        if typ in ('speaker','text'):
            if not self.view.keyboard_activation:return
            typ='rename-speaker' if typ=='speaker' else 'edit'
        if typ=='time':
            try:
                t=0
                for num in arg.split(':'):t=t*60+int(num)
            except ValueError:return
            if not self.rec:self.seek(t)
            return
        if self.busy or self.rec or typ not in ('edit','rename-speaker','note'):return
        rename_speaker=typ=='rename-speaker';transcript=typ!='note'
        arr=self.data.get('rows' if transcript else 'notes',[])
        try:i=int(arg)
        except ValueError:return
        if not 0<=i<len(arr):return
        t,s,x=arr[i]
        dlg,l=dialog('Переименовать участника' if rename_speaker else 'Редактировать текст' if transcript else 'Редактировать заметку',self)
        name=None;name_store=None;body=None;allrows=None
        if rename_speaker:
            from speaker_names import SpeakerNames
            name_store=SpeakerNames(ROOT)
            try:names=name_store.list_names()
            except (OSError,ValueError,TypeError,UnicodeError):names=[]
            name=QComboBox();name.setEditable(True);name.setInsertPolicy(QComboBox.NoInsert)
            name.setAccessibleName('Имя участника · выбрать или ввести')
            name.addItems(names);name.setEditText(s)
            if name.completer():name.completer().setCaseSensitivity(Qt.CaseInsensitive)
            allrows=QCheckBox('Переименовать во всей встрече');allrows.setChecked(True)
            l.addRow('Участник',name)
        elif not transcript:
            name=QLineEdit(s);l.addRow('Автор',name)
        if not rename_speaker:
            body=QPlainTextEdit(x);body.setAccessibleName('Текст реплики' if transcript else 'Текст заметки');l.addRow(body)
        if rename_speaker:
            evidence=self._speaker_evidence(i)
            if evidence:
                info=QLabel("Автоматически определено из текста · "+self._identity_note(evidence));info.setTextFormat(Qt.PlainText);info.setWordWrap(True);info.setObjectName('mutedSmall');l.addRow(info)
                original=evidence.get('speaker')
                if isinstance(original,str) and original:
                    l.addRow(button("Вернуть исходную метку "+original,lambda:name.setEditText(original),"secondary"))
            suggestions=self._speaker_suggestions(i)
            if suggestions:
                choices=QComboBox();choices.setAccessibleName("Возможные имена по контексту")
                for item in suggestions:choices.addItem(item['name']+(" · неоднозначно" if item['status']=='conflict' else " · предположение"),item)
                detail=QLabel();detail.setTextFormat(Qt.PlainText);detail.setWordWrap(True);detail.setObjectName('mutedSmall')
                def describe(*_):detail.setText(self._identity_note(choices.currentData()))
                choices.currentIndexChanged.connect(describe);describe()
                l.addRow("Из контекста",choices);l.addRow(detail)
                l.addRow(button("Выбрать имя",lambda:name.setEditText(choices.currentData()['name']),"secondary"))
        if allrows is not None:l.addRow(allrows)
        if not accept(dlg,l,'Сохранить'):return
        updated_name=(name.currentText() if rename_speaker else name.text()).strip() or s if name is not None else s
        updated_text=body.toPlainText() if body is not None else x
        apply_all=bool(allrows is not None and allrows.isChecked())
        changed=arr[i][2]!=updated_text or any((j==i or (apply_all and r[1]==s)) and r[1]!=updated_name for j,r in enumerate(arr))
        if not changed:return
        old=deepcopy(self.data)
        try:
            revision=save_revision(self.folder,old)
            if preserve_summary and not revision:raise OSError('Предыдущая версия не сохранена')
            if revision:self.data.setdefault('revisions',[]).append(revision)
        except (OSError,ValueError) as exc:self.message('Не удалось сохранить предыдущую версию · '+str(exc));return
        if transcript:self.data['speaker_ids']=speaker_ids(self.data)
        renamed=[]
        for j,r in enumerate(arr):
            if (apply_all and r[1]==s) or j==i:
                if r[1]!=updated_name:renamed.append(j)
                r[1]=updated_name
        arr[i][2]=updated_text
        if transcript:
            self.data['transcript_edited']=True
            if renamed and isinstance(self.data.get('speaker_name_evidence'),list):
                retained=[]
                for item in self.data['speaker_name_evidence']:
                    if not isinstance(item,dict) or not isinstance(item.get('row_indices'),list):continue
                    kept=[idx for idx in item['row_indices'] if idx not in renamed]
                    if kept:retained.append(dict(item,row_indices=kept))
                self.data['speaker_name_evidence']=retained
            timing=self.data.get('row_timing',[])
            if isinstance(timing,list) and len(timing)==len(arr):
                for row,meta in zip(arr,timing):
                    if isinstance(meta,dict):meta.update(speaker=row[1],text=row[2])
        if self.data.get('summary'):
            self.data['summary_stale']=True
            if not preserve_summary:
                self.data.pop('summary',None);self.data.pop('summary_template',None)
        if not self.save():self.data=old
        elif name_store is not None and updated_name!=s and not re.fullmatch(r'Спикер\s+\d+|Собеседники|Вы',updated_name,re.IGNORECASE):
            try:name_store.remember(updated_name)
            except (OSError,ValueError,TypeError,UnicodeError) as exc:self.message('Имя в записи изменено, но не сохранено в справочнике · '+str(exc))
        self.history();self.render()

    def new(self, auto=None):
        if self.busy or self.rec or QApplication.activeModalWidget():return
        if not ready():self.setup();return
        self.player.stop()
        apps=sorted(windows(),key=lambda x:not is_call(x))
        if not apps:self.message('Нет открытых окон');return
        mic=None;microphone_name='По умолчанию'
        if auto:
            pid,exe,title=auto
        else:
            d,l=dialog('Новая запись',self)
            intro=QLabel('Выберите окно встречи и свой микрофон. Запись начнётся только после подтверждения.')
            intro.setWordWrap(True);intro.setObjectName('mutedSmall');l.addRow(intro)
            app=combo([f'{e} · {w[:43]}' for p,e,w in apps]);app.setAccessibleName('Источник звука');app.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon);app.setMinimumContentsLength(12)
            for i,(_,exe,window_title) in enumerate(apps):app.setItemData(i,f'{exe} · {window_title}',Qt.ToolTipRole)
            dev=combo(['По умолчанию']);dev.setAccessibleName('Микрофон');dev.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon);dev.setMinimumContentsLength(12)
            dev.addItem('Только приложение (без микрофона)',MIC_DISABLED)
            try:
                import sounddevice as sd
                for i,m in enumerate(sd.query_devices()):
                    if m['max_input_channels']:dev.addItem(m['name']+' · '+sd.query_hostapis(m['hostapi'])['name'],i)
            except Exception:pass
            l.addRow('Источник звука',app);l.addRow('Микрофон',dev)
            levels=QLabel('Уровни выбранных источников появятся после начала записи.');levels.setWordWrap(True);levels.setObjectName('mutedSmall');l.addRow(levels)
            warning=QLabel('Записываются все звуки выбранного приложения, включая другие вкладки браузера или весь сеанс RDP. Микрофон Kiwi не связан с mute ВКС. Предупредите участников о записи.')
            warning.setWordWrap(True);warning.setObjectName('infoError');l.addRow(warning)
            if not accept(d,l,'Начать запись'):return
            pid,exe,title=apps[app.currentIndex()];mic=dev.currentData();microphone_name=dev.currentText()
        self._start_recording(pid,exe,mic,microphone_name)

    def _start_recording(self,pid,exe,mic,microphone_name=None):
        now=datetime.datetime.now()
        p=ROOT/(now.strftime('%Y%m%d-%H%M%S-')+uuid.uuid4().hex[:6])
        record_id=uuid.uuid4().hex
        data=dict(id=record_id,title='Встреча · '+exe,date=now.isoformat(),rows=[],notes=[],
                  duration=0,pending=True,recording_state='starting',
                  recording_mode='app_only' if mic==MIC_DISABLED else 'mic_and_app')
        # Commit a recoverable record BEFORE the capture API can write a byte.
        try:
            p.mkdir()
            write(p/'meeting.json',data,backup=False)
        except (OSError,ValueError) as exc:
            self.message('Запись не началась: не удалось создать журнал · '+str(exc));return
        self.folder=p;self.data=data
        folder_error=''
        if self.folderPanel.selected_id is not None:
            try:self.folderStore.assign(p.name,self.folderPanel.selected_id)
            except FolderError as exc:folder_error='Запись сохранена без папки · '+str(exc)
        r=Recorder(p)
        self.rec=r
        self.last=0;self.live=False;self.liveModel=None
        try:
            r.start(pid,mic)
            self.data['recording_state']='recording'
            if not self.save():
                raise RuntimeError('Не удалось обновить журнал записи')
        except Exception as exc:
            # Keep the journal and everything already captured. Recorder.stop
            # attempts all cleanup and is safe to retry after partial failure.
            stop_error=''
            try:r.stop()
            except Exception as stop_exc:stop_error=' · '+str(stop_exc)
            if getattr(r,'stopped',False):self.rec=None
            self.data.update(recording_state='error',pending=True,
                duration=max(raw_duration(p),r.elapsed()),recovery_error='Запись не началась · '+str(exc)+stop_error)
            self.save();self.history();self.render();self.message(self.data['recovery_error']);return
        self._source_name=exe
        self._microphone_name='Без микрофона' if mic==MIC_DISABLED else (microphone_name or 'По умолчанию')
        self.wave.clear();self.waveApp.clear();self.floating.clear();self._active_play_index=None
        self.pauseBtn.setIcon(ui_icon('pause',self.fg));self.pauseBtn.setAccessibleName('Пауза записи');self.pauseBtn.setToolTip('Пауза записи')
        self.entry.clear();self.tabs.setCurrentIndex(0)
        self.message(folder_error);self.history();self.render()
        self.tray.showMessage('Kiwi','Запись началась · '+exe)

    def pause(self):
        if self.rec and not getattr(self.rec,'_stop_requested',False):
            self.rec.pause()
            self.pauseBtn.setIcon(ui_icon('play' if self.rec.paused else 'pause',self.fg))
            self.pauseBtn.setAccessibleName('Продолжить запись' if self.rec.paused else 'Пауза записи')
            self.pauseBtn.setToolTip(self.pauseBtn.accessibleName())
            self.recStatus.setText('Запись на паузе' if self.rec.paused else '●  Запись идёт')
            if self.rec.paused:
                self.wave.clear();self.waveApp.clear();self.floating.clear()

    def stop(self):
        if not self.rec:return
        r=self.rec
        draft=self.entry.text().strip()
        draft_record=None
        if draft:
            draft_record=[round(r.elapsed(),2),"Моя заметка",draft]
            self.data.setdefault('notes',[]).append(draft_record)
        self.data.update(recording_state='stopping',pending=True)
        journal_ok=self.save()
        if journal_ok and draft_record:self.entry.clear()
        stop_error=''
        try:r.stop()
        except Exception as exc:stop_error=str(exc)
        # Backwards compatibility for older recorder/test doubles: only a
        # successful stop allows clearing state when stopped is unavailable.
        safely_stopped=getattr(r,'stopped',not stop_error)
        if safely_stopped:self.rec=None
        self.floating.hide();self.restore();self.player.pos=0
        self.data['duration']=max(self.data.get('duration',0),r.elapsed(),raw_duration(self.folder))
        if stop_error or not safely_stopped or not journal_ok:
            self.data.update(recording_state='error',pending=True,
                recovery_error='Запись сохранена для восстановления; '+(stop_error or ('повторите остановку' if not safely_stopped else 'ошибка записи журнала')))
            recovery_saved=self.save()
            if recovery_saved and draft_record:self.entry.clear()
            elif draft_record and not journal_ok and not safely_stopped:
                # Record not committed; keep the draft in both note fields for retry.
                self.data['notes'].remove(draft_record)
            self.history();self.render()
            warning=self.data['recovery_error']
            if draft_record and not journal_ok and not recovery_saved:
                warning+=' · Черновик заметки не удалось записать на диск; он сохранён в этом окне, скопируйте его.'
                if safely_stopped:warning+=' '+draft
            self.message(warning);return
        self.data.update(recording_state='pending',pending=True)
        self.data.pop('recovery_error',None)
        if not self.save():
            self.render();return
        self.render();self.history()
        if has_raw(self.folder):self.process()
        else:
            self.data.update(recording_state='error',pending=True,recovery_error='Аудиоданные не получены. Проверьте источник.')
            self.save();self.history();self.render();self.message(self.data['recovery_error'])

    def reprocess(self):
        if self.rec or self.busy or not self.folder or not has_raw(self.folder):return
        if not ready():self.setup();return
        d,l=dialog('Обработка записи',self)
        intro=QLabel('Выберите модель для этой записи. Предыдущая расшифровка и саммари будут сохранены в истории версий.')
        intro.setWordWrap(True);l.addRow(intro)
        config=dict(self.conf)
        if self.data.get('asr_engine') in (ASR_STANDARD,ASR_GIGA):config['asr_engine']=self.data['asr_engine']
        choice,info=self._asr_selector(config)
        l.addRow('Распознавание речи',choice);l.addRow(info)
        if not accept(d,l,'Обработать'):return
        selected=choice.currentData()
        if selected==ASR_GIGA and not giga_ready():
            self._download_giga();return
        self.process(explicit=True,selected_asr=selected)

    def process(self,explicit=False,selected_asr=None):
        if self.rec or self.busy or not self.folder or not has_raw(self.folder):return
        if not ready():self.message('Модель отсутствует или повреждена. Проверьте загрузку моделей.');return
        if self.data.get('transcript_edited') and not explicit:
            self.message('Расшифровка редактировалась. Для повторной обработки подтвердите сохранение предыдущей версии.');return
        p=self.folder;previous=deepcopy(self.data);config=deepcopy(self.conf)
        allow_names=(not explicit and previous.get('recording_state')=='pending' and not previous.get('row_timing')
                     and not previous.get('asr_engine') and not previous.get('summary')
                     and not previous.get('summary_template') and not previous.get('transcript_edited'))
        if selected_asr is not None:
            if selected_asr not in (ASR_STANDARD,ASR_GIGA):
                self.message('Неизвестная модель распознавания. Выберите модель в меню записи.');return
            config['asr_engine']=selected_asr
        actual_asr=asr_engine(config)
        config['asr_engine']=actual_asr
        if actual_asr==ASR_GIGA and not giga_ready():
            self.message('GigaAM v3 отсутствует или повреждена. Дорожки сохранены. '
                         'Откройте «Завершить обработку» или «Повторить обработку», выберите модель и подтвердите загрузку.');return
        try:
            revision=save_revision(p,previous)
            if revision:self.data.setdefault('revisions',[]).append(revision)
            self.data.update(recording_state='processing',pending=True)
            if not self.save():raise OSError('Не удалось создать журнал обработки')
        except (OSError,ValueError) as exc:
            self.data=previous;self.message('Обработка не началась · '+str(exc));return
        self.message('Обработка…')

        def finish(result):
            rows,timing,identities,identifiers=result
            if self.folder!=p:raise RuntimeError('Активная запись изменилась во время обработки')
            new=deepcopy(self.data)
            if not rows and previous.get('rows'):
                new.update(recording_state='error',pending=True,recovery_error='Речь не обнаружена; прежняя расшифровка сохранена.')
            else:
                new['rows']=rows
                new['row_timing']=timing
                new['speaker_ids']=identifiers
                if identities:new['speaker_name_evidence']=identities
                else:new.pop('speaker_name_evidence',None)
                if rows:new['asr_engine']=actual_asr
                new.update(recording_state='completed',pending=False,transcript_edited=False)
                new.pop('recovery_error',None)
                if new.pop('summary',None):
                    new['summary_stale']=True;new.pop('summary_template',None)
                if rows and not new.get('manual'):
                    new['title']=' '.join(max(rows[:6],key=lambda r:len(r[2]))[2].split()[:6])[:55]
            new['duration']=max(new.get('duration',0),raw_duration(p))
            write(p/'meeting.json',new)
            self.data=new;self.render();self.history()
            if not rows:self.message(new.get('recovery_error','Речь не обнаружена. Проверьте дорожки и источник.'))
            elif new.get('summary_stale'):self.message('Предыдущая версия сохранена. Создайте новое саммари.')

        def fail(exc):
            if self.folder!=p:return
            if isinstance(exc,OperationCancelled):
                self.data.update(recording_state='pending',pending=True,recovery_error='Обработка отменена; дорожки и предыдущие версии сохранены. Повторите обработку.')
            else:self.data.update(recording_state='error',pending=True,recovery_error='Обработка прервана; исходные дорожки и предыдущие версии сохранены.')
            self.save()

        def job():
            timing=[]
            rows=finalize(p,config,self.job_progress,timing=timing)
            identities=[];identifiers=speaker_ids(dict(rows=rows,row_timing=timing))
            if allow_names and rows:
                self.job_progress('Проверка явных представлений участников…')
                try:
                    from speaker_identity import analyze,apply_automatic
                    report=analyze(rows,timing,allow_auto=True)
                    if report.get('source_signature') is None:raise ValueError('Missing aligned timing')
                    new_rows,new_timing,applied=apply_automatic(rows,timing,report)
                    identities=[dict(item,row_indices=[i for i,(before,after) in enumerate(zip(rows,new_rows))
                        if before[1]==item['speaker'] and after[1]==item['name'] and before[1]!=after[1]]) for item in applied]
                    rows,timing=new_rows,new_timing
                except (ImportError,OSError,ValueError,TypeError,KeyError,IndexError,RuntimeError):
                    # Ambiguous/corrupt name evidence never blocks or rewrites ASR.
                    identities=[]
            return rows,timing,identities,identifiers

        self.worker(job,finish,fail)

    def note(self):
        if self.rec and self.entry.text().strip():
            text=self.entry.text().strip()
            record=[round(self.rec.elapsed(),2),"Моя заметка",text]
            notes=self.data.setdefault('notes',[]);notes.append(record)
            if not self.save():
                notes.pop()
                if self.floating.isVisible():self.restore()
                return
            self.entry.clear();self.render()

    def mark(self):
        if self.rec:
            self.data["notes"].append(
                [round(self.rec.elapsed(), 2), "Закладка", "Важный момент"]
            )
            self.save()
            self.render()

    def tick(self):
        self.tickcount += 1
        if self.rec:
            r = self.rec
            t = r.elapsed()
            self.clock.setText(stamp(t))
            self.recStatus.setText("Запись на паузе" if r.paused else
                                   "●  Запись · проверьте источник" if r.error else "●  Запись идёт")
            self.noteTime.setText(stamp(t))
            mic_level, app_level = measured_levels(r)
            self.wave.push(mic_level)
            self.waveApp.push(app_level)
            self.floating.push(max(mic_level,app_level))
            if self.tickcount % 20 == 0:
                import psutil

                silent = [
                    s
                    for i, s in enumerate(["микрофон", "приложение"])
                    if (i != 0 or getattr(r, "has_mic", True)) and t - r.last[i] > 40
                ]
                self.message(
                    r.error
                    or (
                        "Микрофон отключён"
                        if getattr(r, "has_mic", True) and (r.mic is None or not r.mic.active)
                        else (
                            "Источник закрыт"
                            if not psutil.pid_exists(r.pid)
                            else "Нет сигнала · " + ", ".join(silent) if silent else ""
                        )
                    )
                )
            if not getattr(r,"_stop_requested",False) and not self.live and t - self.last >= 5:
                self.live = True
                a = self.last
                b = min(a + 10, int(t))
                self.last = b

                def run():
                    rows = []
                    try:
                        if not getattr(r,"live_model",None):
                            r.live_model = model()
                        for f, label in [("mic", "Вы"), ("app", "Собеседники")]:
                            if f=="mic" and not getattr(r,"has_mic",True):continue
                            x = samples(r.folder / (f + ".raw"), a, int((b-a)*16000))
                            chunk_timing=[]
                            text=transcribe(r.live_model,x,self.conf.get("dict",""),timing=chunk_timing)
                            if text:
                                start=chunk_timing[0]["start"] if chunk_timing else 0
                                rows.append([round(a+start,2),label,text])
                    except Exception as e:
                        self.status.emit(str(e))
                    self.result.emit(done, rows)

                def done(rows):
                    if self.rec != r:return
                    self.live=False
                    if rows and not getattr(r,"_stop_requested",False):
                        self.data["rows"].extend(rows)
                        self.save()
                        self.render()

                threading.Thread(target=run, daemon=True).start()
        elif self.playBar.isVisible():
            length = int(self.data.get("duration", 0))
            p = self.player
            if p.stream and not p.stream.active:
                p.stop()
                p.pos = 0
            playing=bool(p.stream)
            if getattr(self,"_shown_playing",None)!=playing:
                self._shown_playing=playing
                self.playBtn.setIcon(ui_icon("pause" if playing else "play",self._icon_ink))
            self.slider.setMaximum(length)
            if not self.slider.isSliderDown():
                self.slider.setValue(int(p.pos))
            self.position.setText(stamp(p.pos) + " / " + stamp(length))
            # Highlight the currently played transcript segment only. Preserve
            # the user's scroll position rather than forcing it to follow audio.
            current = None
            if p.stream:
                candidates = [(row[0],i) for i,row in enumerate(self.data.get("rows",[]))
                              if row[0] <= p.pos]
                if candidates:
                    current = max(candidates)[1]
            if current != self._active_play_index:
                self._active_play_index = current
                if self.tabs.currentIndex()==0:
                    self.render()
        if (
            self.tickcount % 50 == 0
            and self.conf.get("auto")
            and ready()
            and not QApplication.activeModalWidget()
        ):
            calls = {x[0]: x for x in windows() if is_call(x)}
            new = set(calls) - self.seen
            self.seen = set(calls)
            if new and not self.busy and not self.rec:
                target = calls[new.pop()]
                if self.conf["auto"] == 2:
                    self.new(target)
                elif (
                    QMessageBox.question(
                        self, "Kiwi", "Обнаружено окно ВКС. Начать запись?"
                    )
                    == QMessageBox.Yes
                ):
                    self.new()

    def seek(self, t):
        if self.folder and (self.folder / "play.wav").exists() and not self.busy:
            try:
                self.player.play(self.folder / "play.wav", t)
            except Exception as e:
                self.message(str(e))

    def play(self):
        if self.player.stream:
            self.player.stop()
        else:
            self.seek(self.player.pos)

    def _template_store(self):
        import summary_templates
        return summary_templates.TemplateStore(ROOT)

    def reload_summary_templates(self,preferred=None):
        import summary_templates
        chosen=preferred or self.kind.currentData()
        self.kind.blockSignals(True);self.kind.clear()
        for snapshot in summary_templates.builtin_templates():
            self.kind.addItem(snapshot['name'],snapshot['id'])
        self._template_error=''
        try:custom=self._template_store().list_custom()
        except (OSError,ValueError,TypeError,UnicodeError) as exc:
            self._template_error='Не удалось открыть пользовательские шаблоны · '+str(exc);custom=[]
        for snapshot in custom:self.kind.addItem(snapshot['name'],snapshot['id'])
        self.kind.addItem('Своя инструкция (разово)','ad_hoc')
        self.kind.setCurrentIndex(max(0,self.kind.findData(chosen)))
        self.kind.blockSignals(False)

    def _template_editor(self,store,parent,snapshot=None):
        d=QDialog(parent);d.setObjectName("kiwiDialog");d.setWindowTitle("Изменить шаблон" if snapshot else "Новый шаблон")
        layout=QVBoxLayout(d);layout.setContentsMargins(18,16,18,14);layout.setSpacing(9)
        name=QLineEdit(snapshot['name'] if snapshot else '')
        name.setAccessibleName('Название шаблона');name.setPlaceholderText('Например: Планёрка')
        instruction=QPlainTextEdit(snapshot['instruction'] if snapshot else '')
        instruction.setAccessibleName('Инструкция шаблона');instruction.setPlaceholderText('Что важно выделить в саммари?')
        layout.addWidget(QLabel('Название'));layout.addWidget(name)
        layout.addWidget(QLabel('Инструкция'));layout.addWidget(instruction,1)
        hint=QLabel('Название — до 80 символов, инструкция — до 512. Kiwi сохраняет привязку к исходной расшифровке и не должен выдумывать факты.')
        hint.setWordWrap(True);hint.setObjectName('mutedSmall');layout.addWidget(hint)
        error=QLabel();error.setTextFormat(Qt.PlainText);error.setWordWrap(True);error.setObjectName('infoError');error.hide();layout.addWidget(error)
        result=[]
        def save_template():
            try:
                saved=store.update(snapshot['id'],name.text(),instruction.toPlainText(),expected_revision=snapshot['revision']) if snapshot else store.create(name.text(),instruction.toPlainText())
            except (OSError,ValueError,TypeError,UnicodeError) as exc:error.setText(str(exc));error.show();return
            result.append(saved);d.accept()
        close=button('Отмена',d.reject,'secondary');save=button('Сохранить',save_template,'go')
        layout.addLayout(row(None,close,save))
        area=d.screen().availableGeometry();d.resize(min(510,area.width()-32),min(380,area.height()-48))
        name.setFocus()
        return result[0] if d.exec()==QDialog.Accepted and result else None

    def manage_templates(self):
        if self.rec or self.busy:return
        store=self._template_store()
        d=QDialog(self);d.setObjectName('kiwiDialog');d.setWindowTitle('Мои шаблоны саммари')
        layout=QVBoxLayout(d);layout.setContentsMargins(18,16,18,14);layout.setSpacing(9)
        hint=QLabel('Создавайте свои инструкции для повторного использования. Встроенные шаблоны не изменяются.')
        hint.setObjectName('mutedSmall');hint.setWordWrap(True);layout.addWidget(hint)
        items=QListWidget();items.setObjectName('reviewIssues');items.setAccessibleName('Пользовательские шаблоны');layout.addWidget(items,1)
        error=QLabel();error.setTextFormat(Qt.PlainText);error.setWordWrap(True);error.setObjectName('infoError');error.hide();layout.addWidget(error)
        preferred=[self.kind.currentData()]
        entries=[]
        def selected():
            i=items.currentRow();return entries[i] if 0<=i<len(entries) else None
        def refresh(wanted=None):
            try:loaded=store.list_custom()
            except (OSError,ValueError,TypeError,UnicodeError) as exc:
                error.setText(str(exc));error.show();add.setEnabled(False);edit.setEnabled(False);remove.setEnabled(False);return
            warning=getattr(store,'warning','')
            if warning:error.setText(str(warning));error.show()
            else:error.hide()
            add.setEnabled(True);entries[:]=loaded;items.clear()
            for i,snapshot in enumerate(entries):
                item=QListWidgetItem(snapshot['name']);item.setToolTip(snapshot['instruction']);item.setSizeHint(QSize(0,38));items.addItem(item)
                if snapshot['id']==wanted:items.setCurrentRow(i)
            if entries and items.currentRow()<0:items.setCurrentRow(0)
            edit.setEnabled(bool(entries));remove.setEnabled(bool(entries))
        def create():
            saved=self._template_editor(store,d)
            if saved:preferred[0]=saved['id'];refresh(saved['id'])
        def modify():
            old=selected()
            if old:
                saved=self._template_editor(store,d,old)
                if saved:preferred[0]=saved['id'];refresh(saved['id'])
        def delete():
            old=selected()
            if not old:return
            if QMessageBox.question(d,'Удалить шаблон?','Удалить выбранный пользовательский шаблон? Уже созданные саммари сохранятся.',
                QMessageBox.Yes|QMessageBox.No,QMessageBox.No)!=QMessageBox.Yes:return
            try:store.delete(old['id'],expected_revision=old['revision'])
            except (OSError,ValueError,TypeError,UnicodeError) as exc:error.setText(str(exc));error.show();return
            if preferred[0]==old['id']:preferred[0]=None
            refresh()
        add=button('Создать',create,'go');edit=button('Изменить',modify,'secondary');remove=button('Удалить',delete,'secondary')
        items.currentRowChanged.connect(lambda i:(edit.setEnabled(i>=0),remove.setEnabled(i>=0)))
        items.itemDoubleClicked.connect(lambda *_:modify())
        layout.addLayout(row(add,edit,remove,None));layout.addLayout(row(None,button('Закрыть',d.reject,'secondary')))
        refresh(preferred[0]);area=d.screen().availableGeometry();d.resize(min(510,area.width()-32),min(400,area.height()-48));d.exec()
        self.reload_summary_templates(preferred[0])

    def summarize(self):
        if self.busy or self.rec or not self.data.get("rows"):
            return
        import summary_templates
        chosen=self.kind.currentData()
        try:
            if chosen=='ad_hoc':
                instruction,ok=QInputDialog.getMultiLineText(self,"Саммари","Инструкция")
                if not ok or not instruction.strip():return
                template_snapshot=summary_templates.ad_hoc_snapshot(instruction)
            elif str(chosen).startswith('builtin:'):
                template_snapshot=next((x for x in summary_templates.builtin_templates() if x['id']==chosen),None)
                if template_snapshot is None:raise ValueError('Неизвестный шаблон')
            else:template_snapshot=self._template_store().get(chosen)
            template_snapshot=deepcopy(template_snapshot)
        except (OSError,ValueError,TypeError,UnicodeError) as exc:self.message(str(exc));return
        kind=template_snapshot['name'] if template_snapshot['builtin'] else template_snapshot['instruction']
        # Cloud summary is intentionally disabled: local models only.
        if (not ready(FILES[3:]) and QMessageBox.question(
                self,"Саммари","Загрузить Qwen 2.5 3B и llama.cpp (около 2,12 ГБ)?")!=QMessageBox.Yes):return

        snapshot=deepcopy(self.data);folder=self.folder
        def finish(x):
            if self.folder!=folder:raise RuntimeError('Активная запись изменилась во время саммари')
            old=deepcopy(self.data);new=deepcopy(old)
            if old.get('summary'):
                revision=save_revision(folder,old)
                if not revision:raise OSError('Не удалось сохранить прежнюю версию')
                new.setdefault('revisions',[]).append(revision)
            new['summary']=x;new['summary_stale']=False;new['summary_template']=deepcopy(template_snapshot)
            write(folder/'meeting.json',new)
            self.data=new;self.render()

        self.worker(lambda: summary(snapshot,kind,self.job_progress,template_snapshot=template_snapshot),finish)

    def export(self):
        if not self.data:
            return
        p, _ = QFileDialog.getSaveFileName(
            self, "Экспорт", "Kiwi.md", "Markdown (*.md);;Текст (*.txt)"
        )
        if p:
            md = p.lower().endswith(".md")
            Path(p).write_text(
                ("# " if md else "")
                + self.data["title"]
                + "\n\n"
                + transcript(self.data, md)
                + "\n\n"
                + self.data.get("summary", ""),
                encoding="utf-8-sig",
            )

    def settings(self):
        if self.busy:
            return
        d, l = dialog("Настройки", self)
        original=self.conf
        c=original.copy()
        committed=False
        theme = combo(["Системная", "Светлая", "Тёмная"])
        theme.setCurrentIndex(c.get("theme", 0))
        auto = combo(["Вручную", "Предлагать запись", "Записывать автоматически"])
        auto.setCurrentIndex(c.get("auto", 0))

        def update_swatch():
            col.setText(self.accent.upper())
            col.setIcon(accent_swatch(self.accent,self.stroke))
            col.setIconSize(QSize(22,22))
            col.setAccessibleName("Акцентный цвет "+self.accent.upper())

        def preview(*_):
            # Apply only the visual choices to the live UI. Other draft fields
            # never reach active recording, model settings or retention logic.
            visual=original.copy();visual['theme']=theme.currentIndex()
            if 'color' in c:visual['color']=c['color']
            else:visual.pop('color',None)
            self.conf=visual;self.theme();self.render();update_swatch()

        def pick():
            color = QColorDialog.getColor(QColor(self.accent), d)
            if color.isValid():
                c["color"] = color.name();preview()

        col = button(self.accent, pick,"secondary")
        col.setObjectName("accentSwatch")
        update_swatch()
        theme.currentIndexChanged.connect(preview)
        days = QSpinBox()
        days.setRange(0, 3650)
        days.setSpecialValueText("Хранить бессрочно")
        days.setValue(c.get("days", 0))
        speakers = QSpinBox()
        speakers.setRange(0, 14)
        speakers.setSpecialValueText("Автоматически")
        speakers.setValue(max(0, c.get("speakers", 0)))
        words = QPlainTextEdit(c.get("dict", ""))
        words.setPlaceholderText("гип=ГИП\nревит=Revit")
        words.setMaximumHeight(90)
        model_choice,model_info=self._asr_selector(c)
        for label, w in [
            ("Тема", theme),
            ("Акцент", col),
            ("При появлении окна ВКС", auto),
            ("Собеседников без вас", speakers),
            ("Удалять аудио через (дни)", days),
            ("Словарь", words),
        ]:
            l.addRow(label, w)
        l.addRow("Распознавание речи",model_choice)
        l.addRow(model_info)
        l.addRow(QLabel("Ctrl+Alt+R — запись    Ctrl+Alt+B — закладка"))
        l.addRow(
            button(
                "Открыть папку данных",
                lambda: QDesktopServices.openUrl(QUrl.fromLocalFile(str(ROOT))),
            )
        )
        try:
            if accept(d, l, "Сохранить"):
                if (
                    auto.currentIndex() == 2
                    and QMessageBox.question(
                        self,
                        "Автозапись",
                        "Запись начнётся при появлении окна, даже до входа в звонок. Продолжить?",
                    )
                    != QMessageBox.Yes
                ):
                    return
                if (
                    days.value()
                    and days.value() != c.get("days")
                    and QMessageBox.question(
                        self,
                        "Удаление аудио",
                        "При следующем запуске аудио старше выбранного срока будет удалено безвозвратно. Продолжить?",
                    )
                    != QMessageBox.Yes
                ):
                    return
                c.update(
                    days=days.value(),
                    theme=theme.currentIndex(),
                    auto=auto.currentIndex(),
                    remote=False,
                    speakers=speakers.value() or -1,
                    dict=words.toPlainText(),
                    asr_engine=model_choice.currentData(),
                )
                c.pop('url',None);c.pop('model',None)
                if c['asr_engine']==ASR_GIGA and not giga_ready():
                    # Keep the original settings active during a separate optional
                    # download, and let its existing verified completion save c.
                    self.conf=original;self.theme();self.render()
                    committed=True
                    self._download_giga(activate_settings=c);return
                committed=self._save_settings(c)

        finally:
            if not committed and self.conf is not original:
                self.conf=original;self.theme();self.render()

    def compact(self):
        if not self.rec or self.busy or getattr(self.rec,'_stop_requested',False):return
        self.hide();self.floating.show();self.floating.raise_();self.floating.entry.setFocus()

    def restore(self):
        self.floating.hide()
        self.showNormal()
        self.raise_()
        self.activateWindow()

    def closeEvent(self, e):
        if self.busy or self.rec:
            e.ignore()
            if self.rec and self.tray.isVisible():
                self.hide()
                self.tray.showMessage("Kiwi", "Запись продолжается в трее")
            else:
                self.message("Сначала завершите запись или дождитесь обработки")
            return
        if self._search_cancel:self._search_cancel.set()
        self._search_timer.stop()
        self.player.stop()
        self.tray.hide()
        e.accept()


def expire(settings=None):
    settings=load_settings(ROOT)[0] if settings is None else settings
    days=settings.get('days',0)
    if type(days) is not int or days<=0:return
    for path in ROOT.glob('20*/meeting.json'):
        try:
            if path.parent.is_symlink() or path.parent.resolve().parent!=ROOT.resolve():continue
            d=read(path)
            if (d.get('pending') is not False or d.get('recording_state') in RECOVERABLE
                or not d.get('rows') or time.time()-datetime.datetime.fromisoformat(d['date']).timestamp()<days*86400):continue
            for f in ('mic.raw','app.raw','play.wav'):
                (path.parent/f).unlink(missing_ok=True)
        except (OSError,ValueError,UnicodeError,KeyError,TypeError):continue


if __name__ == "__main__":
    app = QApplication(sys.argv)
    app.setWindowIcon(QIcon(str(BASE / "kiwi.ico")))
    lock = QLockFile(str(ROOT / "running.lock"))
    if not lock.tryLock(0):
        sys.exit()
    startup_settings=load_settings(ROOT)
    recovered=reconcile_recordings(ROOT)
    expire(startup_settings[0])
    window=App(startup_settings,recovered)
    window.show()
    sys.exit(app.exec())
