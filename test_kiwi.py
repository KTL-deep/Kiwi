import os, tempfile, unittest
from pathlib import Path
from unittest.mock import patch

tmp = tempfile.TemporaryDirectory()
os.environ.update(QT_QPA_PLATFORM="offscreen", KIWI_DATA=tmp.name)
import main
from engine import *


class Checks(unittest.TestCase):
    def test_join(self):
        a = np.full(40000, 23000, dtype="<i2")
        a.tofile(ROOT / "mic.raw")
        a[:18000].tofile(ROOT / "app.raw")
        mix(ROOT)
        with wave.open(str(ROOT / "play.wav")) as w:
            self.assertEqual(w.getnframes(), 40000)
            self.assertEqual(np.frombuffer(w.readframes(1), "<i2")[0], 32767)

    def test_word(self):
        self.assertEqual(clean("эээ ревит гип", "гип=ГИП\nревит=Revit"), "Revit ГИП")

    def test_time(self):
        self.assertEqual(stamp(7281), "2:01:21")

    def test_no_loss(self):
        x = np.arange(700000, dtype="f")
        self.assertTrue(np.array_equal(x, np.concatenate([y for _, y in chunks(x)])))

    def test_api(self):
        with self.assertRaises(ValueError):
            summary(
                dict(rows=[[0, "Вы", "Тест"]], notes=[]),
                "План",
                print,
                ("http://localhost", "", ""),
            )

    def test_ui(self):
        app = main.QApplication.instance() or main.QApplication([])
        with patch.object(main.App, "setup", lambda *_: None):
            w = main.App()
            w.show()
            w.folder = ROOT / "20241201"
            w.folder.mkdir(exist_ok=True)
            w.data = dict(
                date="2024-12-01T10:00:00",
                title="Встреча",
                rows=[[1, "Саша", "Вопрос"]],
                notes=[],
            )
            w.rec = main.Recorder(w.folder)
            w.last = 0
            w.entry.setText("Проверить")
            w.note()
            w.mark()
            w.tabs.setCurrentIndex(2)
            self.assertIn("Проверить", w.view.toPlainText())
            w.rec = None
            w.history()
            w.open_item(w.list.item(1))
            self.assertEqual(len(w.data["notes"]), 2)
            w.data["summary"] = "Вывод [00:01]"
            w.tabs.setCurrentIndex(1)
            self.assertIn("Вывод", w.view.toPlainText())
            w.close()

    def test_expire(self):
        write(ROOT / "settings.json", {"days": 1})
        for i in [0, 1]:
            p = ROOT / ("2020010" + str(i))
            p.mkdir(exist_ok=True)
            (p / "app.raw").touch()
            write(
                p / "meeting.json",
                dict(
                    title="Тест",
                    date="2020-01-01T10:00:00",
                    rows=[[0, "a", "b"]],
                    pending=bool(i),
                ),
            )
            main.expire()
            self.assertEqual((p / "app.raw").exists(), bool(i))
            self.assertTrue((p / "meeting.json").exists())


if __name__ == "__main__":
    unittest.main()
