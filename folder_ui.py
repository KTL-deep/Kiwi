"""Compact archive folder selector. Search results may ignore active folder in host."""
from PySide6.QtCore import Signal
from PySide6.QtWidgets import (QWidget, QHBoxLayout, QComboBox, QToolButton, QMenu,
                               QInputDialog, QMessageBox)
from folder_storage import FolderError


class FolderPanel(QWidget):
    selected = Signal(object)
    changed = Signal()

    def __init__(self, store, parent=None):
        super().__init__(parent)
        self.store = store
        self.combo = QComboBox(self)
        self.combo.setAccessibleName("Папка встреч")
        self.combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.combo.setMinimumContentsLength(8)
        self.more = QToolButton(self)
        self.more.setText("…")
        self.more.setAccessibleName("Управление папками")
        self.more.setToolTip("Управление папками")
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0,0,0,0)
        layout.addWidget(self.combo,1)
        layout.addWidget(self.more)
        menu = QMenu(self.more)
        self.more.setMenu(menu)
        self.more.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        menu.addAction("Новая папка…", lambda: self._create(False))
        self.sub = menu.addAction("Новая подпапка…", lambda: self._create(True))
        self.ren = menu.addAction("Переименовать…", self._rename)
        self.mov = menu.addAction("Переместить папку…", self._move)
        self.rem = menu.addAction("Удалить пустую папку…", self._delete)
        self.combo.currentIndexChanged.connect(self._select)
        self.refresh()

    @property
    def selected_id(self):
        return self.combo.currentData()

    def refresh(self):
        self.combo.blockSignals(True)
        try:
            self.combo.clear()
            self.combo.addItem("Все встречи", None)
            state = self.store.snapshot()
            for f in sorted(state.folders, key=lambda i:state.path(i).casefold()):
                self.combo.addItem(state.path(f),f)
            if state.selected:
                self.combo.setCurrentIndex(self.combo.findData(state.selected))
            self.more.setEnabled(True)
            self.more.setToolTip("Управление папками")
        except FolderError as e:
            self.more.setEnabled(False)
            self.combo.setItemText(0, "Все встречи · папки недоступны")
            self.combo.setToolTip(str(e))
        finally:
            self.combo.blockSignals(False)
            self._actions()

    def _actions(self):
        for action in (self.sub,self.ren,self.mov,self.rem):
            action.setEnabled(self.selected_id is not None)

    def _select(self, _):
        try:
            self.store.select(self.selected_id)
        except FolderError as e:
            self.refresh()
            QMessageBox.warning(self, "Папки встреч", str(e))
        self._actions()
        self.selected.emit(self.selected_id)

    def _edit(self, operation):
        try:
            operation()
        except FolderError as e:
            QMessageBox.warning(self,"Папки встреч",str(e))
            return False
        self.refresh()
        self.changed.emit()
        self.selected.emit(self.selected_id)
        return True

    def _create(self, child):
        value, ok = QInputDialog.getText(self,"Новая подпапка" if child else "Новая папка","Название:")
        if ok:
            parent = self.selected_id if child else None
            self._edit(lambda: self.store.select(self.store.create(value,parent)))

    def _rename(self):
        def run():
            i = self.selected_id
            value, ok = QInputDialog.getText(self,"Переименовать папку","Название:",text=self.store.snapshot().folders[i].name)
            if ok:
                self.store.rename(i,value)
        if self.selected_id:
            self._edit(run)

    def _choose(self, current, exclude, parent, root):
        state = self.store.snapshot()
        choices = []
        for i in state.folders:
            p = i
            while p is not None and p != exclude:
                p = state.folders[p].parent
            if exclude is None or p != exclude:
                choices.append((state.path(i),i))
        choices.sort(key=lambda t:t[0].casefold())
        # Prefix path labels so a user's folder named like the root label remains unambiguous.
        labels = [root] + ["Папки / "+label for label,_ in choices]
        ids = [None] + [i for _,i in choices]
        value, ok = QInputDialog.getItem(parent,"Переместить","Куда:",labels,ids.index(current) if current in ids else 0,False)
        return (ids[labels.index(value)] if ok else None), ok

    def _move(self):
        def run():
            i = self.selected_id
            dest,ok = self._choose(self.store.snapshot().folders[i].parent,i,self,"В корень")
            if ok:
                self.store.move(i,dest)
        if self.selected_id:
            self._edit(run)

    def _delete(self):
        if self.selected_id and QMessageBox.question(self,"Удалить пустую папку?","Записи встреч не будут удалены.",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,QMessageBox.StandardButton.No) == QMessageBox.StandardButton.Yes:
            self._edit(lambda:self.store.delete(self.selected_id))

    def move_meeting(self, meeting_key, parent=None):
        try:
            dest,ok = self._choose(self.store.folder_for(meeting_key),None,parent or self,"Без папки")
        except FolderError as e:
            QMessageBox.warning(parent or self,"Папки встреч",str(e))
            return False
        return ok and self._edit(lambda: self.store.assign(meeting_key,dest))
