import os, sys, traceback, threading, math, datetime, html, uuid
from collections import deque
from pathlib import Path
from copy import deepcopy
from storage import load_settings, reconcile_recordings, raw_duration, has_raw, save_revision, RECOVERABLE, OperationCancelled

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

VERSION = "0.3.0"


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


class Floating(Dots):
    def __init__(self, parent):
        super().__init__(parent)
        self.setWindowFlags(Qt.Tool | Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint)
        self.setFixedSize(330, 50)
        self.setToolTip("Запись Kiwi · двойной щелчок — открыть")
        self.setAccessibleName("Индикатор записи Kiwi")

    def mousePressEvent(self, e):
        self.windowHandle().startSystemMove()

    def mouseDoubleClickEvent(self, e):
        self.parent().restore()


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


def ui_icon(name, color):
    paths = {
        "search": '<circle cx="10.5" cy="10.5" r="6.5"/><path d="m16 16 4 4"/>',
        "plus": '<path d="M12 5v14M5 12h14"/>',
        "settings": '<circle cx="12" cy="12" r="3"/><path d="m9 3-.8 2.5-2.1 1-2.5-.6-1.6 2.8 1.8 1.8v3l-1.8 1.8 1.6 2.8 2.5-.6 2.1 1 .8 2.5h3l.8-2.5 2.1-1 2.5.6 1.6-2.8-1.8-1.8v-3l1.8-1.8-1.6-2.8-2.5.6-2.1-1L12 3z"/>',
        "edit": '<path d="m4 20 4-.8L20 7l-4-4L4 15zM13 6l4 4"/>',
        "mini": '<rect x="3" y="4" width="18" height="16" rx="2"/><rect x="12" y="12" width="7" height="5" rx="1"/>',
        "download": '<path d="M12 3v12m-5-5 5 5 5-5M4 17v4h16v-4"/>',
        "pause": '<path d="M8 5v14M16 5v14"/>',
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


class MeetingDelegate(QStyledItemDelegate):
    """Compact dated archive. Keep the existing QListWidget data/selection."""
    def __init__(self, owner):
        super().__init__(owner.list)
        self.owner = owner

    def sizeHint(self, option, index):
        return QSize(1, 29 if not index.data(Qt.UserRole) else 58)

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
        title_rect = QRect(content.left(), content.top(), max(15, content.width()-clock_width-2),
                           content.height()-15)
        painter.setPen(QColor(owner.fg))
        painter.setFont(QFont("Segoe UI", 9, QFont.DemiBold if selected else QFont.Normal))
        painter.save()
        painter.setClipRect(title_rect)
        painter.drawText(title_rect, Qt.TextWordWrap | Qt.AlignTop, title)
        painter.restore()
        painter.restore()


class App(QWidget):
    result = Signal(object, object)
    status = Signal(str)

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
        self.findIcon=self.find.addAction(QIcon(),QLineEdit.LeadingPosition)
        self.find.setToolTip("Поиск по названию, расшифровке и заметкам · Ctrl+K")
        self.find.textChanged.connect(self.history)
        left.addWidget(self.find)
        self.newBtn = button("Новая запись", self.new, "go")
        left.addWidget(self.newBtn)
        self.list = QListWidget()
        self.list.setObjectName("history")
        self.list.setMouseTracking(True)
        self.list.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.list.setVerticalScrollMode(QAbstractItemView.ScrollPerPixel)
        self.list.setItemDelegate(MeetingDelegate(self))
        self.list.itemClicked.connect(self.open_item)
        self.list.itemActivated.connect(self.open_item)
        self.list.setAccessibleName("История встреч")
        left.addWidget(self.list, 1)
        self.settingsBtn = button("Настройки", self.settings, "quiet")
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
        self.title = QLabel("Новая встреча")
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
        self.headingRow = row((self.title, 1), self.renameBtn, self.mini, self.reprocessBtn, self.exportBtn)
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
        self.kind = combo(TEMPLATES)
        self.kind.setAccessibleName("Шаблон саммари")
        self.summaryBtn = button("Создать саммари", self.summarize, "go")
        self.tools.setLayout(row(self.kind,self.summaryBtn,None))
        v.addWidget(self.tools)
        self.view = QTextBrowser()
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
        self.rate.setAccessibleName("Скорость воспроизведения")
        self.rate.currentIndexChanged.connect(
            lambda i: setattr(self.player, "speed", [1, 1.25, 1.5, 2][i])
        )
        self.playBar.setLayout(row(self.playBtn,self.position,(self.slider,1),self.rate))
        v.addWidget(self.playBar)

        self.noteBar = QFrame()
        self.noteBar.setObjectName("composer")
        self.entry = QLineEdit()
        self.entry.setPlaceholderText("Записать важное…")
        self.entry.setAccessibleName("Быстрая заметка")
        self.entry.returnPressed.connect(self.note)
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
        self.setProperty("accent", self.accent)
        self.floating.setProperty("accent", self.accent)
        self._icon_ink=ink
        self.findIcon.setIcon(ui_icon("search",muted))
        for widget,name,color in (
            (self.newBtn,"plus",ink),(self.settingsBtn,"settings",muted),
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
            QPushButton{{border:1px solid transparent;border-radius:7px;padding:8px 11px;font-weight:500;
                         min-height:18px}}
            QPushButton:hover{{background:{hover}}}
            QPushButton#quiet{{color:{muted};padding:5px 7px}}
            QPushButton#go,QFrame#side QPushButton#go{{background:{self.accent};color:{ink};font-weight:600}}
            QPushButton#go:hover{{border:1px solid {fg}}}
            QPushButton#secondary{{background:{bg};border:1px solid {stroke}}}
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
            QTabBar::tab{{padding:8px 12px;border-bottom:2px solid transparent;
                         font-size:14px;color:{muted}}}
            QTabBar::tab:selected{{color:{self.accentText};border-bottom:2px solid {self.accent};font-weight:600}}
            QTabBar::tab:focus{{border:1px solid {self.accent}}}
            QFrame#divider{{background:{stroke}}}
            QFrame#recordBar,QFrame#player{{background:{subtle};border:1px solid {stroke};border-radius:9px}}
            QWidget#recordInner,QWidget#levelWave,QFrame#player QLabel{{background:transparent}}
            QFrame#composer{{background:{bg};border:1px solid {stroke};border-radius:9px}}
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

    def history(self):
        self.list.clear()
        day = ""
        today = datetime.date.today()
        for p in sorted(ROOT.glob("20*/meeting.json"), reverse=True):
            try:
                if p.parent.is_symlink() or p.parent.resolve().parent!=ROOT.resolve():continue
                d = read(p)
                dt = datetime.datetime.fromisoformat(d["date"])
            except (OSError,ValueError,UnicodeError,KeyError,TypeError):
                continue
            if not isinstance(d.get("title"),str):continue
            query = self.find.text().strip().casefold()
            if query:
                # Match only local meeting content; no cloud index, requests,
                # or reading audio itself.
                searchable = [d.get("title","")]
                for key in ("rows","notes"):
                    sequence=d.get(key,[])
                    for record in sequence if isinstance(sequence,list) else []:
                        if isinstance(record,(list,tuple)) and len(record)>=3:
                            searchable.extend([record[1],record[2]])
                if not any(query in str(value).casefold() for value in searchable):
                    continue
            if day != dt.date():
                day = dt.date()
                label = {0: "Сегодня", 1: "Вчера"}.get(
                    (today - day).days, day.strftime("%d.%m.%Y")
                )
                item = QListWidgetItem(label, self.list)
                item.setFlags(Qt.NoItemFlags)
            item = QListWidgetItem(dt.strftime("%H:%M") + "   " + d["title"], self.list)
            item.setData(Qt.UserRole, p.parent)
            dur = d.get("duration")
            if p.parent == self.folder and self.rec:
                duration_label = "Запись идёт"
            elif d.get("recording_state")=="error":
                duration_label="Требует проверки"
            elif d.get("pending"):
                duration_label = "Ожидает обработки"
            elif isinstance(dur,(int,float)) and math.isfinite(dur) and dur >= 0:
                duration_label = stamp(dur)
            else:
                duration_label = ""
            item.setData(Qt.UserRole+1, (d["title"],dt.strftime("%H:%M"),duration_label))
            item.setToolTip(d["title"] + (" · " + duration_label if duration_label else ""))
            item.setFont(QFont("Segoe UI", 10))
            if p.parent == self.folder:
                self.list.setCurrentItem(item)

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
        self.tabs.setCurrentIndex(0)
        self.message(self.data.get('recovery_error',''))
        self.render()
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
        if not self.data:
            return
        s, ok = QInputDialog.getText(
            self, "Название встречи", "Название", text=self.data["title"]
        )
        if ok and s.strip():
            self.data["title"] = s.strip()
            self.data["manual"] = True
            self.save()
            self.history()
            self.render()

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
        self.title.setText(title)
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
        self.tools.setVisible(tab == 1 and bool(d) and not active)
        self.summaryBtn.setEnabled(bool(d.get("rows")) and not active and not self.busy)
        count = len(d.get("notes",[]))
        self.tabs.setTabText(2, "Закладки" + (f"  {count}" if count else ""))
        self.noteBar.setVisible(active and not stopping)
        self.pauseBtn.setEnabled(not stopping)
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
            raw = html.escape(d.get("summary") if isinstance(d.get("summary"),str) else "После встречи выберите шаблон и нажмите «Создать саммари».")
            # Preserve the existing timestamp action; final validation of evidence
            # belongs to the processing backend, not presentation.
            body = re.sub(r"\[(\d+:\d+(?::\d+)?)\]",
                          r'<a href="time:\1">\1</a>',raw).replace("\n","<br>")
            stale = ('<p style="font-weight:600">Расшифровка или заметки изменены. '
                     'Обновите саммари вручную.</p>' if d.get("summary_stale") else "")
            self._render_document(
                f'<p style="font-size:12px;color:{self.muted}">Саммари создаётся вручную. '
                'Проверяйте решения и поручения по расшифровке.</p>'+stale+'<p>'+body+'</p>',
                tab,active)
            return
        lines = []
        for i,(t,s,x) in enumerate(d.get("rows",[])):
            if tab == 0:
                lines.append((t,s,x,"edit:"+str(i)))
        for i,(t,s,x) in enumerate(d.get("notes",[])):
            lines.append((t,s,x,"note:"+str(i)))

        def a(url, txt, color):
            safe = html.escape(str(txt)).replace("\n","<br>")
            if active or self.busy:
                return f'<span style="color:{color}">{safe}</span>'
            return f'<a style="color:{color};text-decoration:none" href="{url}">{safe}</a>'

        header = ("Личные заметки и закладки" if tab==2 else
                  "Расшифровка · нажмите текст или имя для редактирования" if not active else
                  "Распознавание · микрофон и звук приложения")
        flag = "Предварительная" if active or pending else "Расшифровка"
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
            dot_cell=f'<td width="14" style="color:{self.accent};font-size:12px">{dot}</td>'
            speaker_color=self.accentText if is_note else self.fg
            speaker=f'<b>{a(op,s,speaker_color)}</b>'
            if op.startswith("edit:"):
                index=int(op.split(":",1)[1]);timing=d.get("row_timing",[])
                if not isinstance(timing,list):timing=[]
                if index<len(timing) and isinstance(timing[index],dict) and timing[index].get("overlap"):
                    speaker+=f'<br><small style="color:{self.muted}">Возможное перекрытие голосов · спикер условный</small>'
            text=a(op,x,self.fg)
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

    def link(self, url, *, preserve_summary=False):
        typ, arg = url.toString().split(":", 1)
        if typ == "time":
            t = 0
            for n in arg.split(":"):
                t = t * 60 + int(n)
            if not self.rec:
                self.seek(t)
            return
        if self.busy or self.rec:
            return
        arr = self.data["rows" if typ == "edit" else "notes"]
        i = int(arg)
        t, s, x = arr[i]
        dlg, l = dialog("Редактировать", self)
        name = QLineEdit(s)
        body = QPlainTextEdit(x)
        allrows = QCheckBox("Переименовать во всей встрече")
        l.addRow("Автор", name)
        l.addRow(allrows)
        l.addRow(body)
        if accept(dlg, l, "Сохранить"):
            updated_name=name.text() or s
            updated_text=body.toPlainText()
            changed=arr[i][2]!=updated_text or any((j==i or (allrows.isChecked() and r[1]==s)) and r[1]!=updated_name for j,r in enumerate(arr))
            if not changed:return
            old=deepcopy(self.data)
            try:
                revision=save_revision(self.folder,old)
                if preserve_summary and not revision:raise OSError('Предыдущая версия не сохранена')
                if revision:self.data.setdefault('revisions',[]).append(revision)
            except (OSError,ValueError) as exc:
                self.message('Не удалось сохранить предыдущую версию · '+str(exc));return
            for j,r in enumerate(arr):
                if (allrows.isChecked() and r[1]==s) or j==i:r[1]=updated_name
            arr[i][2]=updated_text
            if typ=='edit':
                self.data['transcript_edited']=True
                timing=self.data.get('row_timing',[])
                if isinstance(timing,list) and len(timing)==len(arr):
                    for row,meta in zip(arr,timing):
                        if isinstance(meta,dict):meta.update(speaker=row[1],text=row[2])
            if self.data.get('summary'):
                self.data['summary_stale']=True
                if not preserve_summary:self.data.pop('summary',None)
            if not self.save():self.data=old
            self.history()
            self.render()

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
        self.message();self.history();self.render()
        self.tray.showMessage('Kiwi','Запись началась · '+exe)

    def pause(self):
        if self.rec and not getattr(self.rec,'_stop_requested',False):
            self.rec.pause()
            self.pauseBtn.setIcon(ui_icon('play' if self.rec.paused else 'pause',self.fg))
            self.pauseBtn.setAccessibleName('Продолжить запись' if self.rec.paused else 'Пауза записи')
            self.pauseBtn.setToolTip(self.pauseBtn.accessibleName())
            self.recStatus.setText('Ⅱ  Запись на паузе' if self.rec.paused else '●  Запись идёт')
            if self.rec.paused:
                self.wave.clear();self.waveApp.clear();self.floating.clear()

    def stop(self):
        if not self.rec:return
        r=self.rec
        self.data.update(recording_state='stopping',pending=True)
        journal_ok=self.save()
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
            self.save();self.history();self.render()
            self.message(self.data['recovery_error']);return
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
            rows,timing=result
            if self.folder!=p:raise RuntimeError('Активная запись изменилась во время обработки')
            new=deepcopy(self.data)
            if not rows and previous.get('rows'):
                new.update(recording_state='error',pending=True,recovery_error='Речь не обнаружена; прежняя расшифровка сохранена.')
            else:
                new['rows']=rows
                new['row_timing']=timing
                if rows:new['asr_engine']=actual_asr
                new.update(recording_state='completed',pending=False,transcript_edited=False)
                new.pop('recovery_error',None)
                if new.pop('summary',None):new['summary_stale']=True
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
            return rows,timing

        self.worker(job,finish,fail)

    def note(self):
        if self.rec and self.entry.text().strip():
            self.data["notes"].append(
                [round(self.rec.elapsed(), 2), "Моя заметка", self.entry.text().strip()]
            )
            self.entry.clear()
            self.save()
            self.render()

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
            self.recStatus.setText("Ⅱ  Запись на паузе" if r.paused else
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

    def summarize(self):
        if self.busy or self.rec or not self.data.get("rows"):
            return
        kind = self.kind.currentText()
        if kind == TEMPLATES[-1]:
            kind, ok = QInputDialog.getMultiLineText(self, "Саммари", "Инструкция")
            if not ok or not kind:
                return
        remote = None
        if self.conf.get("remote"):
            d, l = dialog("Отправить текст в облако?", self)
            url = QLineEdit(self.conf.get("url", ""))
            modelname = QLineEdit(self.conf.get("model", ""))
            key = QLineEdit()
            key.setEchoMode(QLineEdit.Password)
            l.addRow("HTTPS /chat/completions", url)
            l.addRow("Модель", modelname)
            l.addRow("Ключ на один запрос", key)
            l.addRow(QLabel("Провайдер получит только расшифровку. Личные заметки остаются на устройстве."))
            if not accept(d, l, "Отправить"):
                return
            from urllib.parse import urlsplit
            import engine as summary_engine
            try:
                remote=summary_engine._summary_remote_config((url.text(),key.text(),modelname.text()))
            except ValueError as exc:
                self.message(str(exc));return
            # A user-entered query may contain a bearer-like credential. It
            # can be used for this explicitly approved request but not saved.
            c=dict(self.conf,url=url.text() if not urlsplit(url.text()).query else '',model=modelname.text())
            try:write(ROOT/'settings.json',c)
            except (OSError,ValueError) as exc:
                self.message('Не удалось сохранить настройки · '+str(exc));return
            self.conf=c
        elif (
            not ready(FILES[3:])
            and QMessageBox.question(
                self, "Саммари", "Загрузить Qwen 2.5 3B и llama.cpp (около 2,12 ГБ)?"
            )
            != QMessageBox.Yes
        ):
            return

        snapshot=deepcopy(self.data)
        def finish(x):
            if self.data.get('summary'):
                revision=save_revision(self.folder,self.data)
                if revision:self.data.setdefault('revisions',[]).append(revision)
            self.data['summary']=x
            self.data['summary_stale']=False
            self.save();self.render()

        self.worker(lambda: summary(snapshot,kind,self.job_progress,remote),finish)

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
        c = self.conf.copy()
        theme = combo(["Системная", "Светлая", "Тёмная"])
        theme.setCurrentIndex(c.get("theme", 0))
        auto = combo(["Вручную", "Предлагать запись", "Записывать автоматически"])
        auto.setCurrentIndex(c.get("auto", 0))

        def pick():
            color = QColorDialog.getColor(QColor(self.accent), d)
            if color.isValid():
                c["color"] = color.name()
                col.setText(color.name())

        col = button(self.accent, pick)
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
        cloud = QCheckBox("Облачное саммари вместо локального")
        cloud.setChecked(c.get("remote", False))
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
        l.addRow(cloud)
        l.addRow(QLabel("Ctrl+Alt+R — запись    Ctrl+Alt+B — закладка"))
        l.addRow(
            button(
                "Открыть папку данных",
                lambda: QDesktopServices.openUrl(QUrl.fromLocalFile(str(ROOT))),
            )
        )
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
                remote=cloud.isChecked(),
                speakers=speakers.value() or -1,
                dict=words.toPlainText(),
                asr_engine=model_choice.currentData(),
            )
            if c['asr_engine']==ASR_GIGA and not giga_ready():
                self._download_giga(activate_settings=c);return
            self._save_settings(c)

    def compact(self):
        self.floating.show()
        self.hide()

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
