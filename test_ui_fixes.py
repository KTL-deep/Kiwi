"""Actual native Kiwi UI regressions plus reversible storage tests. Synthetic only."""
import os,time,unittest,tempfile
from copy import deepcopy
from pathlib import Path
from unittest.mock import patch,Mock
import test_ui_timeline as timeline
main=timeline.main
from storage import (write,read,move_recording_to_trash,restore_recording,trashed_recordings,TRASH_DIR)
from speaker_names import SpeakerNames
from summary_templates import TemplateStore


def record(title='Тест встречи'):
    return dict(title=title,date='2026-12-29T10:00:00',rows=[[1,'Собеседник','Запись']],notes=[],duration=2,pending=False,recording_state='completed')


def bytes_tree(folder):
    return {str(p.relative_to(folder)):p.read_bytes() for p in Path(folder).rglob('*') if p.is_file()}


class TrashStorage(unittest.TestCase):
    def test_move_restore_exact_bytes_and_no_clobber(self):
        with tempfile.TemporaryDirectory(prefix='kiwi-trash-synthetic-') as tmp:
            root=Path(tmp);folder=root/'20261229-100000-demo';folder.mkdir()
            write(folder/'meeting.json',record(),backup=False)
            (folder/'app.raw').write_bytes(b'\x11\x00'*20);(folder/'revisions').mkdir();(folder/'revisions'/'demo.json').write_bytes(b'old')
            before=bytes_tree(folder)
            dest=move_recording_to_trash(root,folder)
            self.assertFalse(folder.exists());self.assertEqual(bytes_tree(dest),before)
            self.assertEqual(trashed_recordings(root)[0][0],dest)
            folder.mkdir();(folder/'untouched').write_bytes(b'keep')
            with self.assertRaises(FileExistsError):restore_recording(root,dest)
            self.assertEqual((folder/'untouched').read_bytes(),b'keep');self.assertEqual(bytes_tree(dest),before)
            (folder/'untouched').unlink();folder.rmdir()
            # A Windows runner can supply an 8.3 TEMP alias (RUNNER~1).
            # Exercise a lexical alias deterministically everywhere as well.
            alias=root/'..'/root.name
            self.assertNotEqual(alias,root)
            self.assertEqual(alias.resolve(strict=True),root.resolve(strict=True))
            restored=restore_recording(alias,dest)
            self.assertEqual(restored,folder.resolve(strict=True))
            self.assertTrue(restored.samefile(folder))
            self.assertNotEqual(restored,alias/folder.name)
            self.assertEqual(bytes_tree(folder),before);self.assertEqual(trashed_recordings(root),[])

    def test_reject_unsafe_incomplete_and_failed_move(self):
        with tempfile.TemporaryDirectory(prefix='kiwi-trash-synthetic-') as tmp:
            root=Path(tmp);folder=root/'20261229-100000-demo';folder.mkdir();data=record()
            for state in ('recording','pending','error','processing','stopping'):
                write(folder/'meeting.json',dict(data,recording_state=state,pending=True))
                with self.assertRaises(ValueError):move_recording_to_trash(root,folder)
            write(folder/'meeting.json',data);before=bytes_tree(folder)
            other=root/'not-a-recording';other.mkdir();write(other/'meeting.json',data)
            with self.assertRaises(ValueError):move_recording_to_trash(root,other)
            with patch('storage.os.rename',side_effect=PermissionError('locked synthetic recording')):
                with self.assertRaises(PermissionError):move_recording_to_trash(root,folder)
            self.assertEqual(bytes_tree(folder),before)
            trash=root/TRASH_DIR;collision=trash/folder.name;collision.mkdir();(collision/'sentinel').write_bytes(b'KEEP')
            with self.assertRaises(FileExistsError):move_recording_to_trash(root,folder)
            self.assertEqual((collision/'sentinel').read_bytes(),b'KEEP');self.assertEqual(bytes_tree(folder),before)


class NativeFixes(unittest.TestCase):
    setUpClass=classmethod(timeline.TimelineUI.setUpClass.__func__)
    tearDown=timeline.TimelineUI.tearDown
    check_inside=timeline.TimelineUI.check_inside
    wait_search=timeline.TimelineUI.wait_search
    live=timeline.TimelineUI.live
    def setUp(self):
        timeline.TimelineUI.setUp(self)
        self.w.data.update(recording_state='completed',pending=False)
        self.w.save();self.w.render();self.app.processEvents()

    def capture(self,widget,name):
        out=os.environ.get('KIWI_FIX_CAPTURE')
        if out:
            Path(out).mkdir(parents=True,exist_ok=True);widget.grab().save(str(Path(out)/name))

    def test_trash_confirm_cancel_restore_and_active_guard(self):
        (self.case/'app.raw').write_bytes(b'\x10\0'*16000);(self.case/'notes.data').write_bytes(b'unchanged')
        before=bytes_tree(self.case);self.w.render();self.assertTrue(self.w.deleteBtn.isVisible())
        with patch.object(self.w,'_confirm_trash',return_value=False):self.w.deleteBtn.click()
        self.assertEqual(bytes_tree(self.case),before)
        with patch.object(self.w,'_confirm_trash',return_value=True):self.w.deleteBtn.click()
        dest=self.case_root/TRASH_DIR/self.case.name
        self.assertFalse(self.case.exists());self.assertEqual(bytes_tree(dest),before);self.assertIsNone(self.w.folder)
        self.assertFalse(any(self.w.list.item(i).data(main.Qt.UserRole)==self.case for i in range(self.w.list.count())))
        def restore_dialog(d):
            d.setAttribute(main.Qt.WA_DontShowOnScreen,True);d.show();self.app.processEvents()
            items=d.findChild(main.QListWidget);self.assertEqual(items.count(),1)
            self.capture(d,'Kiwi-Trash.png')
            next(b for b in d.findChildren(main.QPushButton) if b.text()=='Восстановить').click()
            d.hide();return d.result()
        with patch.object(main.QDialog,'exec',restore_dialog):self.w.trashBtn.click()
        self.assertEqual(bytes_tree(self.case),before);self.assertFalse(dest.exists())
        self.w.folder=self.case;self.w.data=read(self.case/'meeting.json');self.w.busy=True
        with patch.object(self.w,'_confirm_trash') as confirm:self.w.delete_recording();confirm.assert_not_called()
        self.w.busy=False

    def test_theme_preview_actual_swatch_cancel_and_save(self):
        original=deepcopy(self.w.conf);main.write(self.case_root/'settings.json',original);before=(self.case_root/'settings.json').read_bytes()
        def preview(d,l,text):
            theme=d.findChildren(main.QComboBox)[0];swatch=d.findChild(main.QPushButton,'accentSwatch')
            theme.setCurrentIndex(2);self.app.processEvents();self.assertEqual(self.w.bg,'#171918')
            self.assertEqual(swatch.text(),'#A7CC8E')
            with patch.object(main.QColorDialog,'getColor',return_value=main.QColor('#7167a8')):swatch.click()
            self.assertEqual(self.w.accent,'#7167a8');self.assertEqual(swatch.text(),'#7167A8')
            pix=swatch.icon().pixmap(22,22).toImage();center=pix.pixelColor(pix.width()//2,pix.height()//2)
            self.assertEqual(center.name(),'#7167a8')
            self.assertEqual((self.case_root/'settings.json').read_bytes(),before)
            d.setAttribute(main.Qt.WA_DontShowOnScreen,True);d.show();d.resize(510,600);self.app.processEvents()
            self.capture(d,'Kiwi-Settings-Dark.png');d.hide()
            return False
        with patch.object(main,'accept',side_effect=preview):self.w.settings()
        self.assertEqual(self.w.conf,original);self.assertEqual(self.w.bg,'#ffffff');self.assertEqual((self.case_root/'settings.json').read_bytes(),before)
        def save_dialog(d,l,text):
            d.findChildren(main.QComboBox)[0].setCurrentIndex(2);self.assertEqual(self.w.bg,'#171918');return True
        with patch.object(main,'accept',side_effect=save_dialog):self.w.settings()
        self.assertEqual(read(self.case_root/'settings.json')['theme'],2)
        self.assertEqual(self.w.conf['auto'],original['auto'])
        self.assertEqual(self.w.bg,'#171918')

    def test_mini_notes_waveform_stop_same_recording(self):
        rec=self.live();(self.case/'app.raw').write_bytes(b'\x01\0'*16000*2)
        self.w.entry.setText('Черновик из окна');self.w.compact();self.app.processEvents()
        self.assertTrue(self.w.floating.isVisible());self.assertFalse(self.w.isVisible())
        self.assertEqual(self.w.floating.entry.text(),'Черновик из окна')
        self.w.floating.entry.setText('Заметка в мини');self.w.floating.entry.returnPressed.emit()
        self.assertEqual(read(self.case/'meeting.json')['notes'][-1][2],'Заметка в мини')
        self.assertEqual(self.w.entry.text(),'');self.assertEqual(self.w.floating.entry.text(),'')
        for i in range(35):rec.level=[(i%6)/10,(i%7)/10];self.w.tickcount=0;self.w.tick()
        self.assertGreater(max(self.w.floating.samples),0.4)
        self.capture(self.w.floating,'Kiwi-Mini-Light.png')
        self.w.conf['theme']=2;self.w.theme();self.app.processEvents();self.capture(self.w.floating,'Kiwi-Mini-Dark.png')
        for widget in (self.w.floating.wave,self.w.floating.entry,self.w.floating.stopBtn):self.check_inside(widget,self.w.floating)
        self.w.floating.entry.setText('Незавершённый черновик');self.w.restore();self.app.processEvents()
        self.assertEqual(self.w.entry.text(),'Незавершённый черновик');self.w.compact();self.app.processEvents()
        with patch.object(self.w,'process') as process:self.w.floating.stopBtn.click();process.assert_called_once()
        self.assertIsNone(self.w.rec);self.assertFalse(self.w.floating.isVisible());self.assertTrue(self.w.isVisible())
        data=read(self.case/'meeting.json');self.assertEqual(data['notes'][-1][2],'Незавершённый черновик');self.assertEqual(self.w.folder,self.case)
        self.w.tabs.setCurrentIndex(0);self.w.tabs.setFocus();self.w.render();self.app.processEvents();self.capture(self.w,'Kiwi-PostStop.png')

    def test_search_across_summary_and_title_results_highlight_and_clear(self):
        other=self.case_root/'20261229-110000-demo';other.mkdir();write(other/'meeting.json',dict(record('Отдельная встреча'),summary='Проверить снабжение и сроки в июле'))
        self.w.find.setText('СНАБЖЕНИЕ ИЮЛЕ');self.wait_search();self.assertEqual(self.w.list.count(),2)
        item=self.w.list.item(1);self.assertEqual(item.data(main.Qt.UserRole),other);self.assertIn('снабжение',item.data(main.Qt.UserRole+2))
        self.w.open_item(item);self.assertEqual(self.w.tabs.currentIndex(),1)
        self.assertIn('background-color',self.w.view.toHtml().lower());self.capture(self.w,'Kiwi-Search.png')
        self.w.find.clear();self.app.processEvents();self.assertIsNone(self.w._search_pattern);self.assertNotIn(self.w.match_bg,self.w.view.toHtml())
        self.w.find.setText('ОТДЕЛЬНАЯ');self.wait_search();self.assertEqual(self.w.list.item(1).data(main.Qt.UserRole),other)
        self.w.render();self.assertIn(self.w.match_bg,self.w.title.text())

    def test_compact_rate_width_and_keyboard(self):
        (self.case/'play.wav').write_bytes(b'not playback');self.w.render();self.app.processEvents()
        widths=[]
        for i in range(self.w.rate.count()):
            self.w.rate.setCurrentIndex(i);self.app.processEvents();widths.append(self.w.rate.width())
            opt=main.QStyleOptionComboBox();self.w.rate.initStyleOption(opt)
            edit=self.w.rate.style().subControlRect(main.QStyle.CC_ComboBox,opt,main.QStyle.SC_ComboBoxEditField,self.w.rate)
            self.assertGreaterEqual(edit.width(),self.w.rate.fontMetrics().horizontalAdvance(self.w.rate.currentText()))
        self.assertGreater(widths[1],widths[0]);self.assertLess(max(widths),105)
        self.w.resize(650,720);self.app.processEvents();self.check_inside(self.w.rate,self.w)

    def test_speaker_name_history_default_and_only_one_meeting(self):
        self.w.data['rows']=[[1,'Спикер','Первая'],[2,'Спикер','Вторая']];self.w.save();self.w.render()
        def rename_first(d,l,text):
            selector=d.findChild(main.QComboBox);self.assertTrue(selector.isEditable());self.assertTrue(d.findChild(main.QCheckBox).isChecked())
            selector.setEditText('Ирина Петрова');return True
        with patch.object(main,'accept',side_effect=rename_first):self.w.link(main.QUrl('rename-speaker:0'))
        self.assertEqual([r[1] for r in self.w.data['rows']],['Ирина Петрова']*2)
        self.assertEqual(SpeakerNames(self.case_root).list_names(),['Ирина Петрова'])
        first=read(self.case/'meeting.json');other=self.case_root/'20261229-120000-demo';other.mkdir()
        write(other/'meeting.json',dict(record(),rows=[[1,'Спикер','Первая'],[2,'Спикер','Вторая']]))
        self.w.folder=other;self.w.data=read(other/'meeting.json');self.w.render()
        def rename_one(d,l,text):
            selector=d.findChild(main.QComboBox);idx=selector.findText('Ирина Петрова');self.assertGreaterEqual(idx,0)
            selector.setCurrentIndex(idx);d.findChild(main.QCheckBox).setChecked(False);return True
        with patch.object(main,'accept',side_effect=rename_one):self.w.link(main.QUrl('rename-speaker:0'))
        self.assertEqual([r[1] for r in read(other/'meeting.json')['rows']],['Ирина Петрова','Спикер'])
        self.assertEqual(read(self.case/'meeting.json'),first);self.assertEqual(SpeakerNames(self.case_root).list_names(),['Ирина Петрова'])
        with patch.object(main,'accept') as dialog:self.w.link(main.QUrl('speaker:0'));dialog.assert_not_called()
        with patch.object(main,'accept',return_value=False) as dialog:self.w.view.speakerActivated.emit(main.QUrl('rename-speaker:0'));dialog.assert_called_once()

    def test_custom_template_selector_provenance_local_only(self):
        store=TemplateStore(self.case_root);created=store.create('Планёрка контролей','Выделить принятые решения')
        self.w.reload_summary_templates(created['id']);self.assertEqual(self.w.kind.currentData(),created['id'])
        self.w.data['summary']='Предыдущая подборка';self.w.save();old=deepcopy(self.w.data)
        self.w.conf['remote']=True # legacy config must never dispatch a cloud request
        def sync(job,finish,*args):finish(job())
        with patch.object(self.w,'worker',side_effect=sync),patch.object(main,'summary',return_value='Новая подборка') as summarize,patch.object(main,'ready',return_value=True):
            self.w.summarize()
        self.assertEqual(summarize.call_args.kwargs['template_snapshot'],created)
        self.assertNotIn('remote',summarize.call_args.kwargs)
        after=read(self.case/'meeting.json');self.assertEqual(after['summary_template'],created)
        self.assertEqual(read(self.case/'revisions'/after['revisions'][-1]),old)

    def test_folders_archive_filter_search_and_persistent_selection(self):
        from folder_storage import FolderStore
        root_folder=self.w.folderStore.create('Проекты');sub=self.w.folderStore.create('Север',root_folder)
        self.w.folderStore.assign(self.case.name,sub)
        other=self.case_root/'20261229-110000-demo';other.mkdir();write(other/'meeting.json',record('Вне папки'))
        self.w.folderStore.select(sub);self.w.folderPanel.refresh();self.w.history();self.app.processEvents()
        self.assertEqual(self.w.folderPanel.selected_id,sub)
        self.assertTrue(any(self.w.list.item(i).data(main.Qt.UserRole)==self.case for i in range(self.w.list.count())))
        self.assertFalse(any(self.w.list.item(i).data(main.Qt.UserRole)==other for i in range(self.w.list.count())))
        self.w.find.setText('Вне папки');self.wait_search();self.assertEqual(self.w.list.item(1).data(main.Qt.UserRole),other)
        self.w.find.clear();self.app.processEvents();self.assertEqual(self.w.folderPanel.selected_id,sub)
        self.assertEqual(FolderStore(self.case_root).snapshot().selected,sub)
        self.assertTrue(other.is_dir() and self.case.is_dir())
        self.capture(self.w,'Kiwi-Folders.png')

    def test_distinct_double_click_text_speaker_and_title(self):
        def dbl(widget,pos):
            global_pos=main.QPointF(widget.mapToGlobal(pos.toPoint()))
            event=main.QMouseEvent(main.QEvent.MouseButtonDblClick,pos,global_pos,main.Qt.LeftButton,main.Qt.LeftButton,main.Qt.NoModifier)
            self.app.sendEvent(widget,event);self.app.processEvents()
        self.w.data['rows']=[[1,'Спикер 1','Первая реплика'],[2,'Спикер 2','Вторая реплика']];self.w.save();self.w.render();self.app.processEvents()
        old=deepcopy(self.w.data)
        def anchor_pos(term,expected):
            cursor=self.w.view.document().find(term)
            self.assertFalse(cursor.isNull());cursor.setPosition(cursor.selectionStart()+1)
            rect=self.w.view.cursorRect(cursor)
            for dx in (2,0,4,-2):
                pos=main.QPoint(rect.x()+dx,rect.center().y())
                if self.w.view.anchorAt(pos).startswith(expected):return main.QPointF(pos)
            self.fail(f'No anchor at {rect}: {self.w.view.anchorAt(rect.center())}')
        body_pos=anchor_pos('Первая реплика','text:')
        speaker_pos=anchor_pos('Спикер 1','speaker:')
        with patch.object(main,'accept') as dialog:
            self.w.link(main.QUrl('speaker:0'));self.w.link(main.QUrl('text:0'));dialog.assert_not_called()
        def edit_text(d,l,text):
            self.assertEqual(d.windowTitle(),'Редактировать текст');self.assertIsNotNone(d.findChild(main.QPlainTextEdit));self.assertIsNone(d.findChild(main.QComboBox));return False
        with patch.object(main,'accept',side_effect=edit_text) as dialog,patch.object(self.w,'seek') as seek:
            dbl(self.w.view.viewport(),body_pos);dialog.assert_called_once();seek.assert_not_called()
        def rename_speaker(d,l,text):
            self.assertEqual(d.windowTitle(),'Переименовать участника');self.assertIsNotNone(d.findChild(main.QComboBox));self.assertIsNone(d.findChild(main.QPlainTextEdit));return False
        with patch.object(main,'accept',side_effect=rename_speaker) as dialog,patch.object(self.w,'seek') as seek:
            dbl(self.w.view.viewport(),speaker_pos);dialog.assert_called_once();seek.assert_not_called()
        self.assertEqual(self.w.data,old)
        with patch.object(main.QInputDialog,'getText',return_value=('Новое название',True)) as rename:dbl(self.w.title,main.QPointF(8,8));rename.assert_called_once()
        self.assertEqual(read(self.case/'meeting.json')['title'],'Новое название')
        self.assertEqual(read(self.case/'meeting.json')['rows'],old['rows'])
        item=next(self.w.list.item(i) for i in range(self.w.list.count()) if self.w.list.item(i).data(main.Qt.UserRole)==self.case)
        with patch.object(main.QInputDialog,'getText',return_value=('Отмена',False)) as rename:
            self.w.archive_double_click(item);self.app.processEvents();rename.assert_called_once()
        self.assertEqual(read(self.case/'meeting.json')['title'],'Новое название')

    def test_speaker_colors_stable_after_rename_and_pause_vector(self):
        rows=[[i+1,f'Спикер {i+1}',f'Реплика {i+1}'] for i in range(15)]+[[17,'Спикер 1','Ещё одна реплика']]
        self.w.data['rows']=rows;self.w.data['row_timing']=[];self.w.save();self.w.render()
        initial=main.speaker_ids(self.w.data);self.assertEqual(len(set(initial)),15);self.assertEqual(initial[0],initial[-1])
        self.assertEqual(len(set(self.w.speaker_palette)),15)
        def rename(d,l,text):d.findChild(main.QComboBox).setEditText('Роман');return True
        with patch.object(main,'accept',side_effect=rename):self.w.link(main.QUrl('rename-speaker:0'))
        self.assertEqual(read(self.case/'meeting.json')['speaker_ids'],initial)
        self.assertEqual(self.w.data['rows'][0][1],'Роман');self.assertEqual(self.w.data['rows'][-1][1],'Роман')
        self.w.conf['theme']=1;self.w.theme();self.w.render();self.app.processEvents()
        self.assertIn(self.w.speaker_palette[0],self.w.view.toHtml().lower());self.capture(self.w,'Kiwi-Speakers-Light.png')
        self.w.conf['theme']=2;self.w.theme();self.w.render();self.app.processEvents()
        self.assertEqual(len(set(self.w.speaker_palette)),15);self.assertIn(self.w.speaker_palette[0],self.w.view.toHtml().lower());self.capture(self.w,'Kiwi-Speakers-Dark.png')
        icon=main.ui_icon('pause','#ffffff').pixmap(32,32).toImage();ink=[x for x in range(icon.width()) if any(icon.pixelColor(x,y).alpha()>100 for y in range(icon.height()))]
        self.assertGreater(len(ink),4);self.assertTrue(any(ink[i+1]-ink[i]>1 for i in range(len(ink)-1)))

    def test_real_name_evidence_first_processing_undo_and_explicit_reprocess(self):
        from test_speaker_identity import fixture
        rows,timing=fixture([(0,2,'Спикер 1','Добрый день, меня зовут Роман, я инженер.','app',False),
                            (3,5,'Вы','Очень приятно.','mic',False),
                            (6,7,'Спикер 1','Проверим сроки.','app',False),
                            (8,10,'Спикер 2','Я Андрей.','app',False)])
        self.w.data.update(recording_state='pending',pending=True,rows=[[0,'Собеседники','Предварительный текст']],notes=[])
        self.w.data.pop('row_timing',None);self.w.data.pop('asr_engine',None);self.w.data.pop('summary',None)
        (self.case/'app.raw').write_bytes(b'\x11\0'*16000*12);self.w.save()
        def finalize(folder,config,progress,*,timing=None):
            timing.extend(deepcopy(source_timing));return deepcopy(rows)
        source_timing=deepcopy(timing)
        def sync(job,finish,on_error=None):finish(job())
        with patch.object(main,'finalize',side_effect=finalize),patch.object(self.w,'worker',side_effect=sync):self.w.process()
        after=read(self.case/'meeting.json');self.assertEqual([r[1] for r in after['rows']],['Роман','Вы','Роман','Андрей'])
        self.assertEqual(len(after['speaker_name_evidence']),2);self.assertEqual(after['speaker_name_evidence'][0]['row_indices'],[0,2])
        self.assertEqual(after['speaker_name_evidence'][0]['evidence'][0]['quote'],rows[0][2]);ids=after['speaker_ids']
        self.assertIn('Авто',self.w.view.toPlainText())
        def undo(d,l,text):
            undo=next(b for b in d.findChildren(main.QPushButton) if b.text().startswith('Вернуть исходную метку'))
            undo.click();self.assertEqual(d.findChild(main.QComboBox).currentText(),'Спикер 1');return True
        with patch.object(main,'accept',side_effect=undo):self.w.link(main.QUrl('rename-speaker:0'))
        undone=read(self.case/'meeting.json');self.assertEqual([r[1] for r in undone['rows']],['Спикер 1','Вы','Спикер 1','Андрей'])
        self.assertEqual(undone['speaker_ids'],ids);self.assertEqual(len(undone['speaker_name_evidence']),1)
        with patch.object(main,'finalize',side_effect=finalize),patch.object(self.w,'worker',side_effect=sync):self.w.process(explicit=True)
        reprocessed=read(self.case/'meeting.json');self.assertEqual([r[1] for r in reprocessed['rows']],[r[1] for r in rows])
        self.assertNotIn('speaker_name_evidence',reprocessed)
        previous=read(self.case/'revisions'/reprocessed['revisions'][-1]);self.assertEqual(previous['rows'],undone['rows'])

    def test_template_manager_create_edit_delete_through_native_buttons(self):
        store=TemplateStore(self.case_root)
        def interact(d):
            title=d.windowTitle()
            if title in ('Новый шаблон','Изменить шаблон'):
                d.findChild(main.QLineEdit).setText('Мой протокол')
                d.findChild(main.QPlainTextEdit).setPlainText('Решения и сроки' if title=='Новый шаблон' else 'Решения и ответственные')
                next(b for b in d.findChildren(main.QPushButton) if b.text()=='Сохранить').click()
            elif title=='Мои шаблоны саммари':
                next(b for b in d.findChildren(main.QPushButton) if b.text()=='Создать').click()
                self.assertEqual(len(store.list_custom()),1)
                next(b for b in d.findChildren(main.QPushButton) if b.text()=='Изменить').click()
                self.assertEqual(store.list_custom()[0]['instruction'],'Решения и ответственные')
                d.setAttribute(main.Qt.WA_DontShowOnScreen,True);d.show();self.app.processEvents();self.capture(d,'Kiwi-Templates.png')
                with patch.object(main.QMessageBox,'question',return_value=main.QMessageBox.No):
                    next(b for b in d.findChildren(main.QPushButton) if b.text()=='Удалить').click()
                self.assertEqual(len(store.list_custom()),1);d.reject();d.hide()
            return d.result()
        with patch.object(main.QDialog,'exec',interact):self.w.manage_templates()
        self.assertEqual(self.w.kind.currentData(),store.list_custom()[0]['id'])
        def remove(d):
            with patch.object(main.QMessageBox,'question',return_value=main.QMessageBox.Yes):
                next(b for b in d.findChildren(main.QPushButton) if b.text()=='Удалить').click()
            d.reject();return d.result()
        with patch.object(main.QDialog,'exec',remove):self.w.manage_templates()
        self.assertEqual(store.list_custom(),[]);self.assertTrue(str(self.w.kind.currentData()).startswith('builtin:'))

if __name__=='__main__':unittest.main(verbosity=2)
