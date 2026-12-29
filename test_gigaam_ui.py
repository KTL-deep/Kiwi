"""Isolated actual Qt settings/reprocess with no microphone/network or model IO."""
import os
import tempfile
import threading
import time
import unittest
from pathlib import Path
from copy import deepcopy
from unittest.mock import patch

_import_root=tempfile.TemporaryDirectory(dir=os.environ.get('KIWI_TEST_TMP'))
os.environ.setdefault('KIWI_DATA',_import_root.name)
import main
from storage import read,write,load_settings


class GigaamUI(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.qt=main.QApplication.instance() or main.QApplication([])

    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory(dir=os.environ.get('KIWI_TEST_TMP'))
        self.root=Path(self.tmp.name)
        self.addCleanup(self.tmp.cleanup)
        for name,value in [('ROOT',self.root),('ready',lambda *_a,**_k:True)]:
            patcher=patch.object(main,name,value);patcher.start();self.addCleanup(patcher.stop)
        self.w=main.App(({},''),(0,0));self.w.timer.stop()
        self.addCleanup(self.close)

    def close(self):
        self.w.rec=None;self.w.busy=False;self.w.close();self.w.deleteLater();self.qt.processEvents()

    def wait_idle(self):
        until=time.monotonic()+8
        while self.w.busy and time.monotonic()<until:
            self.qt.processEvents();time.sleep(.01)
        self.assertFalse(self.w.busy)

    def dialog_select(self,expected,selected,ok=True):
        def accept(dialog,form,text):
            model=next(w for w in dialog.findChildren(main.QComboBox)
                       if w.accessibleName()=='Модель распознавания речи')
            self.assertEqual(model.currentData(),expected)
            self.assertEqual([model.itemData(i) for i in range(model.count())],[main.ASR_STANDARD,main.ASR_GIGA])
            model.setCurrentIndex(model.findData(selected))
            self.assertEqual(model.currentData(),selected)
            return ok
        return accept

    def synchronous(self,job,finish,on_error=None):
        try:finish(job())
        except Exception as exc:
            if on_error:on_error(exc)
            else:self.w.message(str(exc))

    def fixture(self,*,pending=False):
        p=self.root/'20261229-100101-qa';p.mkdir()
        raw=b'\x11\x00'*16000;(p/'app.raw').write_bytes(raw)
        data=dict(title='Синтетическая запись',manual=True,date='2026-12-29T10:00:00',
                  rows=[[.1,'Вы','Старые слова']],notes=[[.5,'Заметка','Сохранить']],
                  summary='Старое саммари',asr_engine=main.ASR_STANDARD,
                  transcript_edited=True,pending=pending,recording_state='pending' if pending else 'completed')
        self.w.folder=p;self.w.data=deepcopy(data);self.assertTrue(self.w.save())
        return p,deepcopy(data),raw

    def test_settings_storage_legacy_default_and_invalid_engine(self):
        self.assertEqual(main.asr_engine({}),main.ASR_STANDARD)
        write(self.root/'settings.json',{'asr_engine':'unknown','auto':2,'remote':True,'days':10})
        data,warning=load_settings(self.root)
        self.assertTrue(warning);self.assertNotIn('asr_engine',data)
        self.assertEqual(main.asr_engine(data),main.ASR_STANDARD)
        self.assertEqual(data['auto'],0);self.assertFalse(data['remote']);self.assertEqual(data['days'],0)
        write(self.root/'settings.json',{'asr_engine':main.ASR_GIGA})
        data,warning=load_settings(self.root);self.assertFalse(warning);self.assertEqual(data['asr_engine'],main.ASR_GIGA)

    def test_setting_change_and_cancel_never_download(self):
        with patch.object(main,'giga_ready',return_value=False),patch.object(main,'download') as download, \
             patch.object(main,'accept',side_effect=self.dialog_select(main.ASR_STANDARD,main.ASR_GIGA,False)):
            self.w.settings();download.assert_not_called()
        self.assertFalse((self.root/'settings.json').exists());self.assertNotIn('asr_engine',self.w.conf)

    def test_actual_settings_dialog_no_to_download_no_switch(self):
        observed=[]
        def click_save():
            d=main.QApplication.activeModalWidget()
            self.assertIsInstance(d,main.QDialog)
            c=next(w for w in d.findChildren(main.QComboBox) if w.accessibleName()=='Модель распознавания речи')
            self.assertEqual(c.currentData(),main.ASR_STANDARD);c.setCurrentIndex(c.findData(main.ASR_GIGA))
            self.assertTrue(any('229 МБ' in w.text() for w in d.findChildren(main.QLabel)))
            observed.append(True)
            next(w for w in d.findChildren(main.QPushButton) if w.text()=='Сохранить').click()
        with patch.object(main,'giga_ready',return_value=False),patch.object(main,'download') as download, \
             patch.object(main.QMessageBox,'question',return_value=main.QMessageBox.No) as confirm:
            main.QTimer.singleShot(50,click_save);self.w.settings()
            download.assert_not_called();confirm.assert_called_once()
        self.assertTrue(observed);self.assertFalse((self.root/'settings.json').exists());self.assertEqual(self.w.conf,{})

    def test_settings_success_switches_only_after_integrity(self):
        state={'ready':False}
        def ready(*,force=False):
            if force:self.assertTrue(state['ready'])
            return state['ready']
        def download(files,progress):
            self.assertEqual(files,main.GIGA_FILES);self.assertEqual(self.w.conf,{})
            self.assertFalse((self.root/'settings.json').exists());state['ready']=True
        with patch.object(main,'giga_ready',side_effect=ready),patch.object(main,'download',side_effect=download) as dl, \
             patch.object(main,'accept',side_effect=self.dialog_select(main.ASR_STANDARD,main.ASR_GIGA)), \
             patch.object(main.QMessageBox,'question',return_value=main.QMessageBox.Yes),patch.object(self.w,'worker',side_effect=self.synchronous):
            self.w.settings();dl.assert_called_once()
        self.assertEqual(self.w.conf['asr_engine'],main.ASR_GIGA);self.assertEqual(read(self.root/'settings.json')['asr_engine'],main.ASR_GIGA)

    def test_settings_failed_integrity_keeps_old_settings(self):
        write(self.root/'settings.json',{'asr_engine':main.ASR_STANDARD,'theme':1});self.w.conf=read(self.root/'settings.json')
        before=(self.root/'settings.json').read_bytes()
        with patch.object(main,'giga_ready',return_value=False),patch.object(main,'download'), \
             patch.object(main,'accept',side_effect=self.dialog_select(main.ASR_STANDARD,main.ASR_GIGA)), \
             patch.object(main.QMessageBox,'question',return_value=main.QMessageBox.Yes),patch.object(self.w,'worker',side_effect=self.synchronous):
            self.w.settings()
        self.assertEqual((self.root/'settings.json').read_bytes(),before);self.assertEqual(self.w.conf['asr_engine'],main.ASR_STANDARD)

    def test_cancel_download_never_activates_alternate(self):
        started=threading.Event();proceed=threading.Event()
        def slow_download(files,progress):
            started.set();proceed.wait(5);progress('Следующий шаг')
        with patch.object(main,'giga_ready',return_value=False),patch.object(main,'download',side_effect=slow_download), \
             patch.object(main,'accept',side_effect=self.dialog_select(main.ASR_STANDARD,main.ASR_GIGA)), \
             patch.object(main.QMessageBox,'question',return_value=main.QMessageBox.Yes):
            self.w.settings();self.assertTrue(started.wait(5));self.w.cancel_current();proceed.set();self.wait_idle()
        self.assertFalse((self.root/'settings.json').exists());self.assertNotIn('asr_engine',self.w.conf)

    def test_ready_giga_setting_switch_does_not_download(self):
        with patch.object(main,'giga_ready',return_value=True),patch.object(main,'download') as dl, \
             patch.object(main,'accept',side_effect=self.dialog_select(main.ASR_STANDARD,main.ASR_GIGA)):
            self.w.settings();dl.assert_not_called()
        self.assertEqual(read(self.root/'settings.json')['asr_engine'],main.ASR_GIGA)

    def test_missing_alternate_default_preserves_record_and_no_download(self):
        p,old,raw=self.fixture(pending=True);before=(p/'meeting.json').read_bytes()
        self.w.conf={'asr_engine':main.ASR_GIGA}
        with patch.object(main,'giga_ready',return_value=False),patch.object(main,'download') as dl,patch.object(main,'finalize') as finalize:
            self.w.process(explicit=True);dl.assert_not_called();finalize.assert_not_called()
        self.assertEqual((p/'meeting.json').read_bytes(),before);self.assertEqual((p/'app.raw').read_bytes(),raw)
        self.assertFalse((p/'revisions').exists());self.assertIn('GigaAM',self.w.info.text())

    def test_reprocess_download_no_auto_process_no_default_switch(self):
        p,old,raw=self.fixture();before=(p/'meeting.json').read_bytes()
        state={'ready':False}
        def ready(*,force=False):return state['ready']
        def download(files,progress):state['ready']=True
        with patch.object(main,'giga_ready',side_effect=ready),patch.object(main,'download',side_effect=download) as dl, \
             patch.object(main,'accept',side_effect=self.dialog_select(main.ASR_STANDARD,main.ASR_GIGA)), \
             patch.object(main.QMessageBox,'question',return_value=main.QMessageBox.Yes),patch.object(self.w,'worker',side_effect=self.synchronous), \
             patch.object(self.w,'process') as process:
            self.w.reprocess();dl.assert_called_once();process.assert_not_called()
        self.assertEqual((p/'meeting.json').read_bytes(),before);self.assertEqual((p/'app.raw').read_bytes(),raw)
        self.assertEqual(self.w.conf,{});self.assertFalse((p/'revisions').exists())

    def test_reprocess_selects_override_and_preserves_revision(self):
        p,old,raw=self.fixture();self.w.conf={'asr_engine':main.ASR_STANDARD}
        def finalize(folder,conf,progress,timing):
            self.assertEqual(conf['asr_engine'],main.ASR_GIGA)
            timing.append({'start':.2,'end':.8,'speaker':'Вы','text':'Новые слова','channel':'mic'})
            return [[.2,'Вы','Новые слова']]
        with patch.object(main,'giga_ready',return_value=True),patch.object(main,'download') as dl, \
             patch.object(main,'accept',side_effect=self.dialog_select(main.ASR_STANDARD,main.ASR_GIGA)), \
             patch.object(self.w,'worker',side_effect=self.synchronous),patch.object(main,'finalize',side_effect=finalize):
            self.w.reprocess();dl.assert_not_called()
        d=read(p/'meeting.json');self.assertEqual(d['asr_engine'],main.ASR_GIGA);self.assertEqual(d['rows'][0][2],'Новые слова')
        self.assertFalse(d['pending']);self.assertEqual(d['notes'],old['notes']);self.assertTrue(d['summary_stale'])
        rev=read(p/'revisions'/d['revisions'][0]);self.assertEqual(rev,old);self.assertEqual((p/'app.raw').read_bytes(),raw)
        self.assertEqual(self.w.conf['asr_engine'],main.ASR_STANDARD)

    def test_failed_alternate_keeps_actual_old_engine_and_transcript(self):
        p,old,raw=self.fixture()
        with patch.object(main,'giga_ready',return_value=True),patch.object(self.w,'worker',side_effect=self.synchronous), \
             patch.object(main,'finalize',side_effect=RuntimeError('synthetic unavailable')):
            self.w.process(explicit=True,selected_asr=main.ASR_GIGA)
        d=read(p/'meeting.json');self.assertEqual(d['asr_engine'],main.ASR_STANDARD);self.assertEqual(d['rows'],old['rows'])
        self.assertEqual(d['notes'],old['notes']);self.assertEqual(d['summary'],old['summary']);self.assertEqual((p/'app.raw').read_bytes(),raw)
        self.assertEqual(read(p/'revisions'/d['revisions'][0]),old)

    def test_invalid_override_no_work_and_explicit_standard_retry(self):
        p,old,raw=self.fixture();before=(p/'meeting.json').read_bytes();self.w.conf={'asr_engine':main.ASR_GIGA}
        def finalize(folder,conf,progress,timing):
            self.assertEqual(conf['asr_engine'],main.ASR_STANDARD);return [[.2,'Вы','Новые слова']]
        with patch.object(main,'giga_ready',return_value=False),patch.object(main,'download') as dl, \
             patch.object(self.w,'worker',side_effect=self.synchronous),patch.object(main,'finalize',side_effect=finalize) as f:
            self.w.process(explicit=True,selected_asr='unknown');f.assert_not_called();self.assertEqual((p/'meeting.json').read_bytes(),before)
            self.w.process(explicit=True,selected_asr=main.ASR_STANDARD);f.assert_called_once();dl.assert_not_called()
        self.assertEqual(read(p/'meeting.json')['asr_engine'],main.ASR_STANDARD);self.assertEqual(self.w.conf['asr_engine'],main.ASR_GIGA)


    def test_cancel_alternate_processing_preserves_previous_engine_and_review(self):
        p,old,raw=self.fixture();started=threading.Event();proceed=threading.Event()
        def slow_finalize(folder,conf,progress,timing):
            self.assertEqual(conf['asr_engine'],main.ASR_GIGA)
            started.set();proceed.wait(5);progress('Следующий шаг')
            return [[.2,'Вы','Не должно сохраниться']]
        with patch.object(main,'giga_ready',return_value=True),patch.object(main,'finalize',side_effect=slow_finalize):
            self.w.process(explicit=True,selected_asr=main.ASR_GIGA)
            self.assertTrue(started.wait(5));self.w.cancel_current();proceed.set();self.wait_idle()
        d=read(p/'meeting.json');self.assertEqual(d['asr_engine'],main.ASR_STANDARD)
        self.assertEqual(d['rows'],old['rows']);self.assertEqual(d['summary'],old['summary'])
        self.assertEqual(d['notes'],old['notes']);self.assertEqual((p/'app.raw').read_bytes(),raw)
        self.assertEqual(read(p/'revisions'/d['revisions'][0]),old)

    def test_missing_optional_model_does_not_prevent_new_recording_dialog(self):
        self.w.conf={'asr_engine':main.ASR_GIGA}
        with patch.object(main,'giga_ready',return_value=False) as giga,patch.object(main,'download') as dl, \
             patch.object(main,'windows',return_value=[(1234,'synthetic.exe','Synthetic meeting')]), \
             patch('sounddevice.query_devices',return_value=[]),patch.object(main,'accept',return_value=False) as dialog, \
             patch.object(main,'Recorder') as rec:
            self.w.new();dialog.assert_called_once();giga.assert_not_called();dl.assert_not_called();rec.assert_not_called()

    def test_reprocess_dialog_cancel_and_no_speech_does_not_relabel_old_transcript(self):
        p,old,raw=self.fixture();before=(p/'meeting.json').read_bytes()
        with patch.object(main,'giga_ready',return_value=True),patch.object(main,'download') as dl, \
             patch.object(main,'accept',side_effect=self.dialog_select(main.ASR_STANDARD,main.ASR_GIGA,False)), \
             patch.object(self.w,'process') as proc:
            self.w.reprocess();proc.assert_not_called();dl.assert_not_called()
        self.assertEqual((p/'meeting.json').read_bytes(),before)
        with patch.object(main,'giga_ready',return_value=True),patch.object(self.w,'worker',side_effect=self.synchronous), \
             patch.object(main,'finalize',return_value=[]):
            self.w.process(explicit=True,selected_asr=main.ASR_GIGA)
        d=read(p/'meeting.json');self.assertEqual(d['asr_engine'],main.ASR_STANDARD);self.assertEqual(d['rows'],old['rows'])
        self.assertEqual(d['summary'],old['summary']);self.assertEqual((p/'app.raw').read_bytes(),raw)


if __name__=='__main__':unittest.main()
