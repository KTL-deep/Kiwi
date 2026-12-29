from contextlib import closing
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from folder_storage import FolderStore, FolderError


class Folders(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.store = FolderStore(self.root)

    def test_existing_meeting_and_nested_lifecycle(self):
        recording = self.root / "2026-12-29_Совещание"
        recording.mkdir()
        (recording/"mic.raw").write_bytes(b"synthetic audio")
        self.assertIsNone(self.store.folder_for(recording.name))
        self.assertEqual(list(self.root.iterdir()),[recording])
        a = self.store.create("Совещания")
        b = self.store.create("Проект",a)
        c = self.store.create("Этап",b)
        self.store.assign(recording.name,c)
        self.store.select(c)
        self.store.rename(b,"План")
        self.store.move(b,None)
        self.assertEqual(FolderStore(self.root).snapshot().path(c),"План / Этап")
        self.assertEqual(self.store.folder_for(recording.name),c)
        self.assertEqual(self.store.snapshot().selected,c)
        for i in [b,c]:
            with self.assertRaises(FolderError): self.store.delete(i)
        self.store.assign(recording.name,None)
        self.store.delete(c)
        self.assertIsNone(self.store.snapshot().selected)
        self.assertEqual((recording/"mic.raw").read_bytes(),b"synthetic audio")

    def test_uniqueness_cycles_and_invalid_paths(self):
        a,b = self.store.create("Офис"), self.store.create("Дом")
        c = self.store.create("Café",a)
        with self.assertRaises(FolderError): self.store.create("CAFE\u0301",a)
        d = self.store.create("café",b)
        for fn in [lambda:self.store.move(d,a),lambda:self.store.move(a,c),lambda:self.store.move(a,a),
                   lambda:self.store.rename(a,"  дом "),lambda:self.store.create("../x"),
                   lambda:self.store.assign("a/b",a),lambda:self.store.create("bad","not-found")]:
            with self.assertRaises(FolderError): fn()
        self.assertEqual(self.store.snapshot().path(c),"Офис / Café")

    def test_shared_writers_and_rollback(self):
        other = FolderStore(self.root)
        a = self.store.create("Общая")
        b = other.create("Локальная")
        with self.assertRaises(RuntimeError):
            with self.store._transaction(True) as db:
                db.execute("DELETE FROM folders WHERE id=?",(b,))
                raise RuntimeError("synthetic interrupt")
        self.assertEqual(set(other.snapshot().folders),{a,b})

    def test_corrupt_content_never_reset(self):
        i = self.store.create("Встречи")
        with closing(sqlite3.connect(self.store.path)) as db, db:
            db.execute("UPDATE folders SET parent=id")
        original = self.store.path.read_bytes()
        with self.assertRaises(FolderError): self.store.create("Другое")
        self.assertEqual(original,self.store.path.read_bytes())
        with self.assertRaises(FolderError): self.store.snapshot()


class Panel(unittest.TestCase):
    def test_controls_create_move_and_restore(self):
        from PySide6.QtWidgets import QApplication,QInputDialog,QMessageBox
        from folder_ui import FolderPanel
        app = QApplication.instance() or QApplication([])
        with tempfile.TemporaryDirectory() as temp:
            store = FolderStore(temp)
            w = FolderPanel(store)
            changed = []
            w.changed.connect(lambda:changed.append(True))
            with patch.object(QInputDialog,"getText",return_value=("Проект",True)):
                w.more.menu().actions()[0].trigger()
            a = w.selected_id
            with patch.object(QInputDialog,"getText",return_value=("Совет",True)):
                w.sub.trigger()
            b = w.selected_id
            self.assertEqual(store.snapshot().path(b),"Проект / Совет")
            with patch.object(QInputDialog,"getItem",return_value=("Папки / Проект / Совет",True)):
                self.assertTrue(w.move_meeting("synthetic"))
            self.assertEqual(store.folder_for("synthetic"),b)
            with patch.object(QInputDialog,"getItem",return_value=("",False)):
                self.assertFalse(w.move_meeting("synthetic"))
            w.combo.setCurrentIndex(w.combo.findData(a))
            self.assertEqual(FolderPanel(FolderStore(temp)).selected_id,a)
            self.assertTrue(changed)
            w.close()
