"""Exercise actual App recording/recovery handlers with isolated synthetic IO."""
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch,MagicMock
import main
import audio
from storage import read,write,reconcile_recordings


class AppSafety(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.qt=main.QApplication.instance() or main.QApplication([])

    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.root=Path(self.tmp.name)
        self.addCleanup(self.tmp.cleanup)
        self.root_patch=patch.object(main,'ROOT',self.root);self.root_patch.start();self.addCleanup(self.root_patch.stop)
        self.ready_patch=patch.object(main,'ready',return_value=True);self.ready_patch.start();self.addCleanup(self.ready_patch.stop)
        self.w=main.App(({},''),(0,0));self.w.timer.stop()
        self.addCleanup(self.close)

    def close(self):
        self.w.rec=None;self.w.busy=False;self.w.close();self.w.deleteLater();self.qt.processEvents()

    def test_journal_before_native_start_and_recoverable_failure(self):
        class Fake(audio.Recorder):
            def start(inner,pid,mic):
                d=read(inner.folder/'meeting.json')
                self.assertEqual(d['recording_state'],'starting');self.assertTrue(d['pending'])
                (inner.folder/'app.raw').write_bytes(b'\x04\x00'*8000)
                raise RuntimeError('simulated activation error')
        with patch.object(main,'Recorder',Fake):self.w._start_recording(123,'Synthetic',audio.MIC_DISABLED)
        self.assertIsNone(self.w.rec);d=read(self.w.folder/'meeting.json');self.assertTrue(d['pending']);self.assertEqual(d['recording_state'],'error');self.assertEqual(d['duration'],.5);self.assertEqual((self.w.folder/'app.raw').stat().st_size,16000)
        self.assertEqual(self.w.list.count(),2)

    def test_no_capture_if_durable_journal_fails(self):
        with patch.object(main,'write',side_effect=OSError('disk full')),patch.object(main,'Recorder') as ctor:
            self.w._start_recording(123,'Synthetic',audio.MIC_DISABLED);ctor.assert_not_called()
        self.assertIsNone(self.w.rec);self.assertFalse(list(self.root.glob('20*/*.raw')))

    def test_stop_error_retains_recorder_then_retry(self):
        p=self.root/'20261229-100000-test';p.mkdir();(p/'app.raw').write_bytes(b'\x04\x00'*16000);self.w.folder=p
        self.w.data=dict(title='Тест',date='2026-12-29T10:00:00',rows=[],notes=[],pending=True,recording_state='recording')
        class Fake(audio.Recorder):
            def __init__(inner,p):super().__init__(p);inner.calls=0
            def stop(inner):
                inner.calls+=1
                if inner.calls==1:raise audio.RecordingStopError('simulated failure')
                inner.stopped=True
        r=Fake(p);r.offset=1;self.w.rec=r;self.assertTrue(self.w.save())
        with patch.object(self.w,'process') as proc:
            self.w.stop();proc.assert_not_called();self.assertIs(self.w.rec,r);self.assertEqual(read(p/'meeting.json')['recording_state'],'error')
            self.w.stop();proc.assert_called_once();self.assertIsNone(self.w.rec);self.assertEqual(read(p/'meeting.json')['recording_state'],'pending')
        self.assertEqual((p/'app.raw').stat().st_size,32000)

    def test_stop_empty_track_never_processes(self):
        p=self.root/'20261229-100003-empty';p.mkdir();(p/'app.raw').touch();self.w.folder=p
        self.w.data=dict(title='Тест',date='2026-12-29T10:00:00',rows=[],notes=[],pending=True,recording_state='recording')
        r=audio.Recorder(p);r.offset=0;self.w.rec=r;self.w.save()
        with patch.object(self.w,'process') as proc:self.w.stop();proc.assert_not_called()
        self.assertIsNone(self.w.rec);self.assertEqual((p/'app.raw').stat().st_size,0);self.assertEqual(read(p/'meeting.json')['recording_state'],'error')

    def test_reprocess_protects_manual_transcript_and_summary(self):
        p=self.root/'20261229-100001-test';p.mkdir();raw=b'\x01\x00'*16000;(p/'app.raw').write_bytes(raw);self.w.folder=p
        old=dict(title='Тест',manual=True,date='2026-12-29T10:00:00',rows=[[.1,'Вы','Исправлено вручную']],notes=[[.5,'Заметка','Сохранить']],summary='Старое саммари',pending=False,recording_state='completed',transcript_edited=True)
        self.w.data=old.copy();self.w.save()
        def syncworker(job,finish,on_error=None):finish(job())
        def fake_finalize(folder,conf,progress,timing):
            timing.append({'start':.2,'end':.8,'speaker':'Спикер 1','text':'Новый текст','channel':'app'})
            return [[.2,'Спикер 1','Новый текст']]
        with patch.object(self.w,'worker',side_effect=syncworker),patch.object(main,'finalize',side_effect=fake_finalize) as finalize:
            self.w.process();finalize.assert_not_called()
            self.w.process(explicit=True);finalize.assert_called_once()
        d=read(p/'meeting.json');self.assertEqual(d['rows'][0][2],'Новый текст');self.assertEqual(d['notes'],old['notes']);self.assertNotIn('summary',d);self.assertTrue(d['summary_stale']);self.assertFalse(d['pending']);self.assertEqual(d['row_timing'][0]['start'],.2)
        version=read(p/'revisions'/d['revisions'][0]);self.assertEqual(version['summary'],old['summary']);self.assertEqual(version['rows'],old['rows']);self.assertEqual((p/'app.raw').read_bytes(),raw)

    def _wait_idle(self):
        until=time.monotonic()+8
        while self.w.busy and time.monotonic()<until:
            self.qt.processEvents();time.sleep(.01)
        self.assertFalse(self.w.busy,'cooperative worker did not finish')

    def test_cancel_processing_and_retry_after_reload_preserves_record(self):
        p=self.root/'20261229-100010-cancel';p.mkdir();raw=b'\x02\x00'*16000;(p/'app.raw').write_bytes(raw);self.w.folder=p
        self.w.data=dict(title='Тест',manual=True,date='2026-12-29T10:00:00',rows=[[.1,'Вы','Старые слова']],notes=[[.5,'Заметка','Сохранить']],summary='Старое саммари',pending=True,recording_state='pending');self.w.save()
        started=threading.Event();proceed=threading.Event()
        def slow_finalize(folder,conf,progress,timing):
            started.set();proceed.wait(5);progress('Следующий шаг');return [[.2,'Спикер 1','Новый текст']]
        with patch.object(main,'finalize',side_effect=slow_finalize):
            self.w.process();self.assertTrue(started.wait(5));self.assertTrue(self.w.busy);self.assertFalse(self.w.cancelBtn.isHidden())
            self.w.cancelBtn.click();proceed.set();self._wait_idle()
        d=read(p/'meeting.json');self.assertEqual(d['recording_state'],'pending');self.assertTrue(d['pending']);self.assertEqual(d['rows'][0][2],'Старые слова');self.assertEqual(d['summary'],'Старое саммари');self.assertEqual((p/'app.raw').read_bytes(),raw)
        self.assertEqual(reconcile_recordings(self.root),(0,0));self.w.history()
        with patch.object(main.QMessageBox,'question',return_value=main.QMessageBox.No):self.w.open_item(self.w.list.item(1))
        def successful(folder,conf,progress,timing):
            progress('Повторная обработка');timing.append({'start':.2,'end':.8,'speaker':'Вы','text':'Новый текст'});return [[.2,'Вы','Новый текст']]
        with patch.object(main,'finalize',side_effect=successful):self.w.process(explicit=True);self._wait_idle()
        d=read(p/'meeting.json');self.assertFalse(d['pending']);self.assertEqual(d['rows'][0][2],'Новый текст');self.assertEqual(d['notes'][0][2],'Сохранить');self.assertEqual((p/'app.raw').read_bytes(),raw)

    def test_cancel_summary_keeps_previous_summary(self):
        p=self.root/'20261229-100011-summary';p.mkdir();self.w.folder=p
        self.w.data=dict(title='Тест',date='2026-12-29T10:00:00',rows=[[.1,'Вы','Слова']],notes=[],summary='Существующее саммари',pending=False,recording_state='completed');self.w.save();self.w.conf['remote']=False
        started=threading.Event();proceed=threading.Event()
        def slow_summary(snapshot,kind,progress,remote=None,*,template_snapshot=None):
            self.assertIsNone(remote);self.assertIsNotNone(template_snapshot)
            started.set();proceed.wait(5);progress('Следующий блок');return 'НЕ ДОЛЖНО СОХРАНИТЬСЯ'
        with patch.object(main,'summary',side_effect=slow_summary):
            self.w.summarize();self.assertTrue(started.wait(5));self.w.cancel_current();proceed.set();self._wait_idle()
        self.assertEqual(read(p/'meeting.json')['summary'],'Существующее саммари');self.assertEqual(self.w.data['summary'],'Существующее саммари');self.assertTrue(self.w.cancelBtn.isHidden())

    def test_processing_failure_preserves_pending_and_existing_rows(self):
        p=self.root/'20261229-100002-test';p.mkdir();raw=b'\x01\x00'*16000;(p/'app.raw').write_bytes(raw);self.w.folder=p
        self.w.data=dict(title='Тест',date='2026-12-29T10:00:00',rows=[[.1,'Вы','Старые слова']],notes=[],summary='Старое саммари',pending=True,recording_state='pending');self.w.save()
        def syncworker(job,finish,on_error=None):
            try:finish(job())
            except Exception as e:on_error(e)
        with patch.object(self.w,'worker',side_effect=syncworker),patch.object(main,'finalize',side_effect=RuntimeError('synthetic model failure')):self.w.process()
        d=read(p/'meeting.json');self.assertTrue(d['pending']);self.assertEqual(d['recording_state'],'error');self.assertEqual(d['rows'][0][2],'Старые слова');self.assertEqual(d['summary'],'Старое саммари');self.assertEqual((p/'app.raw').read_bytes(),raw)


if __name__=='__main__':unittest.main()
