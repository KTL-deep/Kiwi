import os, sys, traceback, threading, math, datetime, html, uuid
from pathlib import Path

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
from audio import Recorder, Player, windows, is_call

VERSION = "0.1.0"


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
    d = QDialog(parent)
    d.setWindowTitle(title)
    d.setMinimumWidth(470)
    l = QFormLayout(d)
    l.setSpacing(12)
    l.setContentsMargins(24, 22, 24, 22)
    return d, l


def accept(d, l, text):
    l.addRow(row(None, button("Отмена", d.reject), button(text, d.accept, "go")))
    return d.exec() == QDialog.Accepted


class Dots(QWidget):
    level = 0

    def paintEvent(self, e):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(self.window().property("accent") or "#185525"))
        n = max(1, self.width() // 9)
        t = time.monotonic()
        for i in range(n):
            x = i / n
            amp = sum(math.exp(-(((x - c) / 0.07) ** 2)) for c in [0.18, 0.52, 0.8])
            h = int(
                min(1, amp)
                * self.level
                * (0.7 + 0.3 * math.sin(13 * x - 6 * t))
                * self.height()
                / 17
            )
            for k in range(-h, h + 1):
                p.drawEllipse(QPointF(i * 9 + 4, self.height() / 2 + 7 * k), 1.85, 1.85)


class Floating(Dots):
    def __init__(self, parent):
        super().__init__(
            parent, Qt.Tool | Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint
        )
        self.resize(330, 50)
        self.setToolTip("Двойной щелчок — открыть Kiwi")

    def mousePressEvent(self, e):
        self.windowHandle().startSystemMove()

    def mouseDoubleClickEvent(self, e):
        self.parent().restore()


class App(QWidget):
    result = Signal(object, object)
    status = Signal(str)

    def __init__(self):
        super().__init__()
        self.setWindowTitle("Kiwi")
        self.resize(1200, 750)
        self.setMinimumSize(820, 525)
        self.conf = read(ROOT / "settings.json")
        self.rec = None
        self.player = Player()
        self.busy = False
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
        main = QHBoxLayout(self)
        main.setContentsMargins(0, 0, 0, 0)
        main.setSpacing(0)
        side = QFrame()
        side.setObjectName("side")
        side.setMinimumWidth(220)
        side.setMaximumWidth(322)
        left = QVBoxLayout(side)
        left.setContentsMargins(14, 18, 14, 14)
        left.setSpacing(14)
        logo = QLabel()
        logo.setPixmap(QIcon(str(BASE / "logo.svg")).pixmap(38, 38))
        word = QLabel("Kiwi")
        word.setObjectName("brand")
        left.addLayout(row(logo, word, None))
        left.addSpacing(9)
        self.find = QLineEdit()
        self.find.setPlaceholderText("⌕   Поиск")
        self.find.textChanged.connect(self.history)
        left.addWidget(self.find)
        left.addWidget(button("＋   Новая запись", self.new, "go"))
        self.list = QListWidget()
        self.list.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.list.itemClicked.connect(self.open_item)
        left.addWidget(self.list)
        left.addLayout(row(button("⚙   Настройки", self.settings), None))
        main.addWidget(side, 1)
        right = QWidget()
        main.addWidget(right, 3)
        v = QVBoxLayout(right)
        v.setContentsMargins(20, 18, 20, 20)
        v.setSpacing(10)
        self.title = button("Новая встреча", self.rename, "heading")
        self.exportBtn = button("Экспорт", self.export)
        self.mini = button("◱", self.compact)
        self.mini.setToolTip("Компактный режим")
        v.addLayout(row((self.title, 1), self.mini, self.exportBtn))
        self.info = QLabel()
        self.info.setWordWrap(True)
        self.info.hide()
        self.info.setObjectName("info")
        v.addWidget(self.info)
        self.recordBar = QWidget()
        self.clock = QLabel()
        self.wave = Dots()
        self.wave.setFixedHeight(79)
        self.pauseBtn = button("Ⅱ", self.pause, "soft")
        self.recordBar.setLayout(
            row(
                self.clock,
                (self.wave, 1),
                self.pauseBtn,
                button("■", self.stop, "soft"),
            )
        )
        v.addWidget(self.recordBar)
        self.tabs = QTabBar()
        self.tabs.setExpanding(False)
        self.tabs.setDrawBase(False)
        for t in ["Расшифровка", "Саммари", "Закладки"]:
            self.tabs.addTab(t)
        v.addWidget(self.tabs)
        self.tools = QWidget()
        self.kind = combo(TEMPLATES)
        self.tools.setLayout(
            row(self.kind, button("Создать", self.summarize, "go"), None)
        )
        v.addWidget(self.tools)
        self.view = QTextBrowser()
        self.view.setOpenLinks(False)
        self.view.anchorClicked.connect(self.link)
        v.addWidget(self.view, 1)
        self.playBar = QWidget()
        self.slider = QSlider(Qt.Horizontal)
        self.slider.sliderReleased.connect(lambda: self.seek(self.slider.value()))
        self.position = QLabel()
        self.playBtn = button("▶", self.play, "go")
        self.rate = combo(["1×", "1.25×", "1.5×", "2×"])
        self.rate.currentIndexChanged.connect(
            lambda i: setattr(self.player, "speed", [1, 1.25, 1.5, 2][i])
        )
        self.playBar.setLayout(
            row(self.playBtn, self.position, (self.slider, 1), self.rate)
        )
        v.addWidget(self.playBar)
        self.noteBar = QWidget()
        self.entry = QLineEdit()
        self.entry.setPlaceholderText("Быстрая заметка…")
        self.entry.returnPressed.connect(self.note)
        self.noteTime = QLabel()
        self.noteTime.setObjectName("info")
        mark = button("⚑", self.mark, "soft")
        mark.setToolTip("Закладка · Ctrl+Alt+B")
        self.noteBar.setLayout(
            row(self.noteTime, (self.entry, 1), mark, button("➤", self.note, "go"))
        )
        v.addWidget(self.noteBar)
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

    def theme(self):
        t = self.conf.get("theme", 0)
        dark = t == 2 or (
            t == 0 and QApplication.styleHints().colorScheme() == Qt.ColorScheme.Dark
        )
        bg, side, fg, stroke, soft = (
            ("#171918", "#202321", "#f4f4ef", "#484b47", "#313f35")
            if dark
            else ("#ffffff", "#f5f4f2", "#151715", "#dededb", "#e6eee3")
        )
        self.accent = self.conf.get("color", "#13552b" if not dark else "#a7cc8e")
        self.fg = fg
        self.soft = soft
        self.setProperty("accent", self.accent)
        self.floating.setProperty("accent", self.accent)
        ink = "#121712" if QColor(self.accent).lightness() > 145 else "white"
        self.setStyleSheet(
            """
        QWidget{background:%s;color:%s;font:16px "Segoe UI","DejaVu Sans"}
        QFrame#side,QFrame#side *{background:%s}
        QPushButton{border:none;border-radius:9px;padding:10px 13px;font-weight:500}
        QPushButton:hover,QFrame#side QPushButton:hover{background:%s}
        QPushButton#go,QFrame#side QPushButton#go{background:%s;color:%s;font-weight:600}
        QPushButton#soft,QLabel#info{background:%s;color:%s;padding:9px;border-radius:8px;font-weight:600}
        QPushButton#heading{text-align:left;font-size:28px;font-weight:700;padding-left:4px}
        QLabel#brand{font-size:27px;font-weight:bold}
        QLineEdit,QComboBox,QSpinBox,QPlainTextEdit{border:1px solid %s;border-radius:8px;padding:9px}
        QListWidget,QTextBrowser{border:none;outline:none}
        QListWidget::item{padding:9px 5px;border-radius:5px;font-size:14px}
        QListWidget::item:selected{background:%s;color:%s;border-left:3px solid %s}
        QTabBar::tab{padding:12px 16px;border-bottom:1px solid %s;font-size:17px}
        QTabBar::tab:selected{color:%s;border-bottom:3px solid %s;font-weight:600}
        QSlider::groove:horizontal{height:3px;background:%s}
        QSlider::handle:horizontal{width:13px;margin:-5px 0;border-radius:6px;background:%s}
        """
            % (
                bg,
                fg,
                side,
                soft,
                self.accent,
                ink,
                soft,
                self.accent,
                stroke,
                soft,
                fg,
                self.accent,
                stroke,
                self.accent,
                self.accent,
                stroke,
                self.accent,
            )
        )

    def message(self, s=""):
        self.info.setText(s)
        self.info.setVisible(bool(s))

    def worker(self, job, finish):
        if self.busy:
            return
        self.busy = True

        def done(x):
            self.busy = False
            self.message()
            if isinstance(x, Exception):
                self.message("Ошибка · " + str(x))
                self.render()
                return
            finish(x)

        def run():
            try:
                x = job()
            except Exception as e:
                x = e
            self.result.emit(done, x)

        threading.Thread(target=run, daemon=True).start()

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
                lambda: download(FILES[:3], self.status.emit),
                lambda _: self.message("Готово · нажмите «Новая запись»"),
            )

    def history(self):
        self.list.clear()
        day = ""
        today = datetime.date.today()
        for p in sorted(ROOT.glob("20*/meeting.json"), reverse=True):
            try:
                d = read(p)
                dt = datetime.datetime.fromisoformat(d["date"])
            except (ValueError, KeyError):
                continue
            if self.find.text().lower() not in d["title"].lower():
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
            item.setToolTip(d["title"])
            item.setFont(QFont("Segoe UI", 10))
            if p.parent == self.folder:
                self.list.setCurrentItem(item)

    def open_item(self, item):
        path = item.data(Qt.UserRole)
        if not path or self.busy or self.rec:
            return
        self.player.stop()
        self.player.pos = 0
        self.folder = path
        self.data = read(path / "meeting.json")
        if "duration" not in self.data:
            self.data["duration"] = max(
                [
                    (path / f).stat().st_size / 32000
                    for f in ("mic.raw", "app.raw")
                    if (path / f).exists()
                ]
                + [0]
            )
        self.tabs.setCurrentIndex(0)
        self.message()
        self.render()
        if self.data.get("pending") and (path / "mic.raw").exists() and ready():
            if (
                QMessageBox.question(
                    self, "Kiwi", "Завершить обработку сохранённых дорожек?"
                )
                == QMessageBox.Yes
            ):
                self.process()

    def save(self):
        if self.folder:
            write(self.folder / "meeting.json", self.data)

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

    def render(self, *_):
        d = self.data
        active = self.rec is not None
        tab = self.tabs.currentIndex()
        self.title.setText(d.get("title", "Новая встреча"))
        self.recordBar.setVisible(active)
        self.mini.setVisible(active)
        self.exportBtn.setVisible(bool(d) and not active)
        self.tools.setVisible(tab == 1 and bool(d) and not active)
        self.noteBar.setVisible(active)
        self.playBar.setVisible(
            bool(self.folder and (self.folder / "play.wav").exists() and not active)
        )
        if not d:
            self.view.setHtml(
                "<h3>Начните первую запись</h3>Нажмите «Новая запись» и выберите окно встречи и микрофон.<br><br>Ctrl + Alt + R　Начать или завершить<br>Ctrl + Alt + B　Поставить закладку"
            )
            return
        if tab == 1:
            raw = html.escape(
                d.get("summary", "После встречи выберите шаблон и нажмите «Создать».")
            )
            self.view.setHtml(
                re.sub(
                    r"\[(\d+:\d+(?::\d+)?)\]", r'<a href="time:\1">\1</a>', raw
                ).replace("\n", "<br>")
            )
            return
        lines = []
        for i, (t, s, x) in enumerate(d["rows"]):
            if tab == 0:
                lines.append((t, s, x, "edit:" + str(i)))
        for i, (t, s, x) in enumerate(d["notes"]):
            lines.append((t, s, x, "note:" + str(i)))

        def a(url, txt, color):
            return f'<a style="color:{color};text-decoration:none" href="{url}">{html.escape(txt)}</a>'

        out = '<table width="100%" cellspacing="0" cellpadding="11">'
        for t, s, x, op in sorted(lines):
            style = f' bgcolor="{self.soft}"' if op.startswith("note") else ""
            out += f'<tr{style}><td width="77">{a("time:"+stamp(t),stamp(t),self.accent)}</td><td width="18" style="color:{self.accent}">●</td><td width="135"><b>{a(op,s,self.fg)}</b></td><td>{a(op,x,self.fg)}</td></tr>'
        self.view.setHtml(
            out + "</table>"
            if lines
            else (
                "Нет закладок"
                if tab == 2
                else "Ожидание речи…" if active else "Нет распознанных реплик"
            )
        )
        if active:
            self.view.verticalScrollBar().setValue(
                self.view.verticalScrollBar().maximum()
            )

    def link(self, url):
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
            for j, r in enumerate(arr):
                if (allrows.isChecked() and r[1] == s) or j == i:
                    r[1] = name.text() or s
            arr[i][2] = body.toPlainText()
            self.save()
            self.render()

    def new(self, auto=None):
        if self.busy or self.rec or QApplication.activeModalWidget():
            return
        if not ready():
            self.setup()
            return
        import sounddevice as sd

        self.player.stop()
        apps = sorted(windows(), key=lambda x: not is_call(x))
        if not apps:
            self.message("Нет открытых окон")
            return
        mic = None
        if auto:
            pid, exe, title = auto
        else:
            d, l = dialog("Новая запись", self)
            app = combo([f"{e} · {w[:43]}" for p, e, w in apps])
            dev = combo(["По умолчанию"])
            for i, m in enumerate(sd.query_devices()):
                if m["max_input_channels"]:
                    dev.addItem(
                        m["name"] + " · " + sd.query_hostapis(m["hostapi"])["name"], i
                    )
            l.addRow("Окно", app)
            l.addRow("Микрофон", dev)
            l.addRow(
                QLabel(
                    "Записываются все звуки приложения, включая другие вкладки\nили звуки всего сеанса RDP. Микрофон пишется даже при\nвыключении звука в ВКС. Предупредите участников."
                )
            )
            if not accept(d, l, "Начать запись"):
                return
            pid, exe, title = apps[app.currentIndex()]
            mic = dev.currentData()
        now = datetime.datetime.now()
        p = ROOT / (now.strftime("%Y%m%d-%H%M%S-") + uuid.uuid4().hex[:6])
        p.mkdir()
        r = Recorder(p)
        try:
            r.start(pid, mic)
        except Exception as e:
            try:
                r.stop()
            except Exception:
                pass
            self.message("Запись не началась · " + str(e))
            return
        self.folder = p
        self.rec = r
        self.last = 0
        self.liveModel = None
        self.data = dict(
            title="Встреча · " + exe,
            date=now.isoformat(),
            rows=[],
            notes=[],
            pending=True,
        )
        self.pauseBtn.setText("Ⅱ")
        self.entry.clear()
        self.tabs.setCurrentIndex(0)
        self.message()
        self.save()
        self.history()
        self.render()
        self.tray.showMessage("Kiwi", "Запись началась · " + exe)

    def pause(self):
        if self.rec:
            self.rec.pause()
            self.pauseBtn.setText("▶" if self.rec.paused else "Ⅱ")

    def stop(self):
        if not self.rec:
            return
        r = self.rec
        self.rec = None
        self.floating.hide()
        self.restore()
        r.stop()
        self.data["duration"] = r.elapsed()
        self.player.pos = 0
        self.save()
        self.render()
        self.process()

    def process(self):
        p = self.folder
        self.message("Обработка…")

        def finish(rows):
            if rows:
                self.data["rows"] = rows
            self.data["pending"] = False
            if rows and not self.data.get("manual"):
                self.data["title"] = " ".join(
                    max(rows[:6], key=lambda r: len(r[2]))[2].split()[:6]
                )[:55]
            self.save()
            self.render()
            self.history()
            if not rows:
                self.message("Речь не обнаружена. Проверьте дорожки и источник.")

        self.worker(lambda: finalize(p, self.conf, self.status.emit), finish)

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
            self.clock.setText(
                ("Ⅱ " if r.paused else '<font color="#c33925">●</font> ') + stamp(t)
            )
            self.noteTime.setText(stamp(t))
            self.wave.level = self.floating.level = (
                min(1, max(r.level) * 6) if not r.paused else 0
            )
            self.wave.update()
            self.floating.update()
            if self.tickcount % 20 == 0:
                import psutil

                silent = [
                    s
                    for i, s in enumerate(["микрофон", "приложение"])
                    if t - r.last[i] > 40
                ]
                self.message(
                    r.error
                    or (
                        "Микрофон отключён"
                        if not r.mic.active
                        else (
                            "Источник закрыт"
                            if not psutil.pid_exists(r.pid)
                            else "Нет сигнала · " + ", ".join(silent) if silent else ""
                        )
                    )
                )
            if not self.live and t - self.last >= 5:
                self.live = True
                a = self.last
                b = min(a + 10, int(t))
                self.last = b

                def run():
                    rows = []
                    try:
                        if self.liveModel is None:
                            self.liveModel = model()
                        for f, label in [("mic", "Вы"), ("app", "Собеседники")]:
                            x = samples(
                                r.folder / (f + ".raw"), a, int((b - a) * 16000)
                            )
                            s = transcribe(self.liveModel, x, self.conf.get("dict", ""))
                            if s:
                                rows.append([a, label, s])
                    except Exception as e:
                        self.status.emit(str(e))
                    self.result.emit(done, rows)

                def done(rows):
                    self.live = False
                    if self.rec == r and rows:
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
            self.playBtn.setText("Ⅱ" if p.stream else "▶")
            self.slider.setMaximum(length)
            if not self.slider.isSliderDown():
                self.slider.setValue(int(p.pos))
            self.position.setText(stamp(p.pos) + " / " + stamp(length))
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
        if self.busy or not self.data.get("rows"):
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
            l.addRow(QLabel("Провайдер получит расшифровку и личные заметки."))
            if not accept(d, l, "Отправить"):
                return
            remote = (url.text(), key.text(), modelname.text())
            self.conf.update(url=url.text(), model=modelname.text())
            write(ROOT / "settings.json", self.conf)
        elif (
            not ready(FILES[3:])
            and QMessageBox.question(
                self, "Саммари", "Загрузить Qwen 2.5 3B и llama.cpp (около 2,12 ГБ)?"
            )
            != QMessageBox.Yes
        ):
            return

        def finish(x):
            self.data["summary"] = x
            self.save()
            self.render()

        self.worker(lambda: summary(self.data, kind, self.status.emit, remote), finish)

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
            )
            self.conf = c
            write(ROOT / "settings.json", c)
            self.theme()
            self.render()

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


def expire():
    days = read(ROOT / "settings.json").get("days", 0)
    if days:
        for path in ROOT.glob("20*/meeting.json"):
            try:
                d = read(path)
                if (
                    d.get("pending")
                    or not d.get("rows")
                    or time.time()
                    - datetime.datetime.fromisoformat(d["date"]).timestamp()
                    < days * 86400
                ):
                    continue
                for f in ["mic.raw", "app.raw", "play.wav"]:
                    (path.parent / f).unlink(missing_ok=True)
            except (OSError, ValueError, KeyError):
                continue


if __name__ == "__main__":
    app = QApplication(sys.argv)
    app.setWindowIcon(QIcon(str(BASE / "kiwi.ico")))
    lock = QLockFile(str(ROOT / "running.lock"))
    if not lock.tryLock(0):
        sys.exit()
    expire()
    window = App()
    window.show()
    sys.exit(app.exec())
