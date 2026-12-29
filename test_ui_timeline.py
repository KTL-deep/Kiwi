"""Native UI regression tests. No real capture, model download, or user profile."""
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch, Mock

tmp = tempfile.TemporaryDirectory(prefix="kiwi-ui-synthetic-")
os.environ["KIWI_DATA"] = tmp.name
# Published runtime contains qwindows.dll, not the offscreen platform plugin.
os.environ.setdefault("QT_QPA_PLATFORM", "windows" if sys.platform=="win32" else "offscreen")
import main
sys.excepthook = sys.__excepthook__



class FakeRecorder:
    def __init__(self, path):
        self.folder = path
        self.level = [0.09,0.64]
        self.last = [2856.0,2856.0]
        self.paused = False
        self.error = ""
        self.mic = Mock(active=True)
        self.pid = os.getpid()
        self.stopped = False

    def elapsed(self):
        return 2856.0

    def pause(self):
        self.paused = not self.paused

    def stop(self):
        self.stopped = True


class TimelineUI(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = main.QApplication.instance() or main.QApplication([])
        cls.app.setQuitOnLastWindowClosed(False)

    def setUp(self):
        self.case_root = Path(tmp.name) / self._testMethodName
        self.case_root.mkdir()
        self.case = self.case_root / "20261229-100000-demo"
        self.case.mkdir()
        # Prevent any real capture/model setup/tray and global hotkey binding.
        self.patches = [
            patch.object(main, "ROOT", self.case_root),
            patch.object(main, "ready", return_value=True),
            patch.object(main.App, "setup", lambda *_:None),
            patch.object(main.QSystemTrayIcon,"isSystemTrayAvailable",return_value=False),
        ]
        if sys.platform=="win32":
            self.patches.append(patch.object(main.ctypes.windll.user32,"RegisterHotKey",return_value=0))
        for p in self.patches:
            p.start()
            self.addCleanup(p.stop)
        self.w = main.App()
        self.w.timer.stop()
        self.w.setAttribute(main.Qt.WA_DontShowOnScreen, True)
        self.w.resize(1200,750)
        self.w.conf.update(theme=1,auto=0,remote=False)
        self.w.theme()
        self.w.folder = self.case
        self.w.data = dict(title="Координация проекта «Север»",
            date="2026-12-29T10:00:00",duration=2856,pending=False,
            rows=[
                [872,"Ирина","Давайте зафиксируем состав документации. Сводную таблицу оставляем общей для всех разделов."],
                [907,"Вы","Добавлю отдельный столбец для статуса согласования."],
                [968,"Дмитрий","Проверим итоговую версию и уточним спорные позиции."],
                [1101,"Ирина","До пятницы подготовлю обновлённый перечень."],
                [1209,"Вы","Вынесу открытые вопросы в отдельный список."],
                [1382,"Дмитрий","Договорились. На следующей встрече сверим результаты."],
            ],notes=[
                [1002,"Моя заметка","Уточнить статус по документации и собрать перечень открытых вопросов."],
                [1335,"Закладка","Важный момент · обсуждение сроков"],
            ])
        self.w.save()
        self.w.history()
        self.w.show()
        self.w.render()
        self.app.processEvents()

    def tearDown(self):
        self.w.rec = None
        self.w.busy = False
        self.w.timer.stop()
        self.w.close()
        self.w.deleteLater()
        self.app.processEvents()

    def live(self):
        rec=FakeRecorder(self.case)
        self.w.rec=rec
        self.w.data["pending"]=True
        self.w._source_name="mstsc.exe"
        self.w._microphone_name="Синтетическая гарнитура"
        self.w.data["rows"]=[[t,"Вы" if speaker=="Вы" else "Собеседники",text]
                             for t,speaker,text in self.w.data["rows"]]
        self.w.last=2856
        self.w.live=True
        self.w.tickcount=0
        self.w.render()
        self.w.tick()
        self.app.processEvents()
        return rec

    def check_inside(self, child, parent):
        self.assertTrue(child.isVisible(),child.objectName())
        pt=child.mapTo(parent,main.QPoint(0,0))
        self.assertGreaterEqual(pt.x(),-1)
        self.assertGreaterEqual(pt.y(),-1)
        self.assertLessEqual(pt.x()+child.width(),parent.width()+1)
        self.assertLessEqual(pt.y()+child.height(),parent.height()+1)

    def test_levels_real_independent_and_stale(self):
        rec=self.live()
        self.assertAlmostEqual(self.w.wave.samples[-1],0.3)
        self.assertAlmostEqual(self.w.waveApp.samples[-1],0.8)
        rec.level=[0.0,0.0]
        self.w.tick()
        self.assertEqual(self.w.wave.samples[-1],0)
        self.assertEqual(self.w.waveApp.samples[-1],0)
        rec.level=[0.49,0.81]
        rec.last=[2853,2856]
        self.w.tick()
        self.assertEqual(self.w.wave.samples[-1],0)
        self.assertAlmostEqual(self.w.waveApp.samples[-1],0.9)
        self.w.pauseBtn.click()
        self.assertTrue(rec.paused)
        self.assertEqual(max(self.w.wave.samples),0)
        self.assertEqual(max(self.w.waveApp.samples),0)
        self.w.pauseBtn.click()
        self.assertFalse(rec.paused)
        self.assertIn("Собеседники",self.w.view.toPlainText())
        self.assertNotIn("Дмитрий",self.w.view.toPlainText())

    def test_actual_controls_notes_bookmark_stop(self):
        rec=self.live()
        self.w.entry.setText("Проверить синтетическую строку")
        self.w.noteButton.click()
        self.assertEqual(self.w.data["notes"][-1][0],2856)
        self.assertEqual(self.w.data["notes"][-1][2],"Проверить синтетическую строку")
        self.w.mark()
        self.assertEqual(self.w.data["notes"][-1][1],"Закладка")
        self.w.tabs.setCurrentIndex(2)
        self.assertIn("Проверить синтетическую строку",self.w.view.toPlainText())
        # A successfully stopped synthetic capture has actual PCM bytes.
        # The production safety gate correctly does not process a missing
        # or empty audio input, so create the fixture before clicking Stop.
        (self.case/"app.raw").write_bytes(bytes(32000))
        with patch.object(self.w,"process") as process:
            self.w.stopBtn.click()
            process.assert_called_once()
        self.assertTrue(rec.stopped)
        self.assertIsNone(self.w.rec)
        self.assertFalse(self.w.recordBar.isVisible())
        self.assertTrue(self.w.exportBtn.isVisible())

    def test_live_scroll_does_not_jump_when_reviewing_old_lines(self):
        self.w.data["rows"]=[[i,"Вы",f"Реплика {i} " + "длинный текст "*12] for i in range(90)]
        self.live()
        bar=self.w.view.verticalScrollBar()
        self.assertGreater(bar.maximum(),0)
        self.assertEqual(bar.value(),bar.maximum())
        bar.setValue(min(120,bar.maximum()//3))
        previous=bar.value()
        self.w.data["rows"].append([2856,"Вы","Новая реплика"])
        self.w.render()
        self.assertEqual(bar.value(),previous)
        self.w.jumpBtn.click()
        self.assertEqual(bar.value(),bar.maximum())

    def wait_search(self):
        deadline=time.monotonic()+5
        while self.w._search_pending and time.monotonic()<deadline:
            self.app.processEvents();time.sleep(.01)
        self.assertFalse(self.w._search_pending,"Search did not finish")

    def test_search_meeting_text_and_notes(self):
        self.w.find.setText("Собрать перечень")
        self.wait_search()
        self.assertTrue(any(self.w.list.item(i).data(main.Qt.UserRole)==self.case
                            for i in range(self.w.list.count())))
        self.w.find.setText("актуальная фраза 9271")
        self.wait_search()
        self.assertEqual(self.w.list.count(),0)
        self.w.find.setText("Согласования")
        self.wait_search()
        self.assertTrue(any(self.w.list.item(i).data(main.Qt.UserRole)==self.case
                            for i in range(self.w.list.count())))

    def test_review_seek_summary_and_stale(self):
        (self.case/"play.wav").write_bytes(b"synthetic fake audio - never opened")
        self.w.render()
        self.assertTrue(self.w.playBar.isVisible())
        with patch.object(self.w,"seek") as seek:
            self.w.link(main.QUrl("time:00:16:08"))
            seek.assert_called_once_with(968)
        self.w.tabs.setCurrentIndex(1)
        self.assertTrue(self.w.summaryBtn.isEnabled())
        self.assertIn("После встречи",self.w.view.toPlainText())
        with patch.object(self.w,"worker",side_effect=lambda job,finish:finish(job())), \
             patch.object(main,"summary",return_value="Решение [00:16:08]") as summarize:
            summarize.assert_not_called()
            self.w.summaryBtn.click()
            summarize.assert_called_once()
        self.assertIn("Решение",self.w.view.toPlainText())
        self.w.data["summary_stale"]=True
        self.w.render()
        self.assertIn("Обновите саммари вручную",self.w.view.toPlainText())

    def test_reprocess_control_backend_contract(self):
        self.w.reprocess=Mock()
        (self.case/"app.raw").write_bytes(b"fake audio")
        self.w.data["pending"]=True
        self.w.data["recording_state"]="pending"
        self.w.render()
        self.assertTrue(self.w.reprocessBtn.isVisible())
        self.assertEqual(self.w.kicker.text(),"ОЖИДАЕТ ОБРАБОТКИ")
        self.w.reprocessBtn.click()
        self.w.reprocess.assert_called_once()
        self.w.data["recording_state"]="error"
        self.w.data["recovery_error"]="Синтетическая ошибка"
        self.w.render()
        self.assertIn("Требует",self.w.kicker.text().title())
        self.assertIn("Синтетическая ошибка",self.w.info.text())

    def test_source_dialog_no_start_and_transparent_consent(self):
        seen=[]
        def reject(d,l,text):
            seen.extend(w.text() for w in d.findChildren(main.QLabel))
            self.assertEqual(text,"Начать запись")
            self.assertTrue(any(w.accessibleName()=="Источник звука" for w in d.findChildren(main.QComboBox)))
            return False
        with patch.object(main,"windows",return_value=[(1234,"mstsc.exe","Synthetic RDP")]), \
             patch("sounddevice.query_devices",return_value=[dict(name="Synthetic mic",max_input_channels=1,hostapi=0)]), \
             patch("sounddevice.query_hostapis",return_value=dict(name="Synthetic host")), \
             patch.object(main,"accept",side_effect=reject), patch.object(main,"Recorder") as recorder:
            self.w.new()
            recorder.assert_not_called()
        self.assertTrue(any("RDP" in x and "mute" in x for x in seen))
        self.assertTrue(any("после начала записи" in x for x in seen))

    def test_adaptive_geometry_and_scrollable_settings(self):
        self.live()
        for width,height in [(1440,900),(960,600),(720,720),(650,480)]:
            self.w.resize(width,height)
            self.app.processEvents()
            self.assertLessEqual(self.w.width(),width+2)
            self.assertLessEqual(self.w.height(),height+2)
            for widget in (self.w.recordBar,self.w.stopBtn,self.w.pauseBtn,
                           self.w.wave,self.w.waveApp,self.w.noteBar,
                           self.w.noteButton,self.w.entry,self.w.tabs,self.w.find):
                self.check_inside(widget,self.w)
        self.w.rec=None
        self.w.render()
        observed=[]
        def check_dialog():
            dlg=main.QApplication.activeModalWidget()
            self.assertIsInstance(dlg,main.QDialog)
            scroll=dlg.findChild(main.QScrollArea)
            self.assertIsNotNone(scroll)
            for b in dlg.findChildren(main.QPushButton):
                if b.text()=="Сохранить":
                    self.check_inside(b,dlg)
                    observed.append(True)
            available=dlg.screen().availableGeometry()
            self.assertLessEqual(dlg.height(),available.height())
            dlg.reject()
        main.QTimer.singleShot(100,check_dialog)
        self.w.settings()
        self.assertTrue(observed)

    def test_native_theme_contrast_and_capture(self):
        capture = os.environ.get("KIWI_UI_CAPTURE")
        # Distinct synthetic archive entries, never any actual user titles.
        for key,title,date,duration in [
            ("20261229-084500-demo","Планирование этапов","2026-12-29T08:45:00",1440),
            ("20261228-163000-demo","Сверка документации","2026-12-28T16:30:00",2280),
            ("20261228-110000-demo","Еженедельная планёрка","2026-12-28T11:00:00",4320),
            ("20261226-152000-demo","Обсуждение сроков","2026-12-26T15:20:00",1920),
        ]:
            folder=self.case_root/key
            folder.mkdir()
            main.write(folder/"meeting.json",dict(title=title,date=date,duration=duration,
                       pending=False,rows=[[0,"Вы","Синтетический пример"]],notes=[]))
        self.w.history()
        self.w.resize(1440,900)
        self.w.conf["theme"]=1
        self.w.theme()
        self.live()
        self.app.processEvents()
        # Populate sample history through actual measured levels. These are
        # deliberately synthetic input values, not real microphone capture.
        rec=self.w.rec
        for i in range(72):
            rec.level=[((i*17)%40)/100 if i%7 else 0,((i*11)%65)/100 if i%5 else 0]
            self.w.tickcount=0
            self.w.tick()
        self.app.processEvents()
        if capture:
            Path(capture).mkdir(parents=True,exist_ok=True)
            self.w.grab().save(str(Path(capture)/"Kiwi-Actual-Timeline-Live.png"))
        self.w.rec=None
        self.w.data["pending"]=False
        self.w.data["rows"]=[[t,"Ирина" if speaker=="Собеседники" else speaker,text]
                             for t,speaker,text in self.w.data["rows"]]
        (self.case/"play.wav").write_bytes(b"fake - no playback")
        self.w.player.pos=968
        self.w.render()
        self.app.processEvents()
        if capture:
            self.w.grab().save(str(Path(capture)/"Kiwi-Actual-Timeline-Review.png"))
        self.w.conf["theme"]=2
        self.w.theme()
        self.w.render()
        self.app.processEvents()
        if capture:
            self.w.grab().save(str(Path(capture)/"Kiwi-Actual-Timeline-Dark.png"))
        self.w.conf["color"]="#1a1b19"
        self.w.theme()
        self.assertEqual(self.w.accentText,self.w.fg)
        self.w.conf.pop("color",None)
        self.w.conf["theme"]=1
        self.w.theme()
        self.live()
        self.w.resize(720,720)
        self.app.processEvents()
        if capture:
            self.w.grab().save(str(Path(capture)/"Kiwi-Actual-Timeline-Narrow.png"))


if __name__=="__main__":
    unittest.main(verbosity=2)

