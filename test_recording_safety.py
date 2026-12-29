"""Synthetic regression tests: no physical microphones, calls, cloud or user data."""
import io
import json
import hashlib
import tempfile
import threading
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch, MagicMock
import numpy as np
import audio
import storage
import model_integrity


def meeting(**kw):
    return dict(title='Тест',date='2026-12-29T10:00:00',rows=[],notes=[],**kw)


class StorageTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.root=Path(self.tmp.name)
        self.addCleanup(self.tmp.cleanup)

    def test_write_backup_and_atomic_error(self):
        p=self.root/'meeting.json';storage.write(p,meeting(old=True));old=p.read_bytes()
        storage.write(p,meeting(new=True));self.assertEqual((self.root/'meeting.json.bak').read_bytes(),old)
        new=p.read_bytes()
        with patch.object(storage.os,'replace',side_effect=OSError('disk error')):
            with self.assertRaises(OSError):storage.write(p,meeting(failed=True))
        self.assertEqual(p.read_bytes(),new)
        self.assertFalse(list(self.root.glob('.*.tmp')))

    def test_orphan_and_odd_byte_recovery_no_duplicate(self):
        p=self.root/'20261229-100000-a';p.mkdir();raw=b'\x01\x02'*16000+b'\xff';(p/'app.raw').write_bytes(raw)
        self.assertEqual(storage.reconcile_recordings(self.root),(1,0))
        d=storage.read(p/'meeting.json');self.assertEqual(d['duration'],1);self.assertTrue(d['pending']);self.assertEqual(d['recording_state'],'pending')
        self.assertEqual(storage.reconcile_recordings(self.root),(0,0));self.assertEqual((p/'app.raw').read_bytes(),raw)
        self.assertEqual(len(list(self.root.glob('20*/meeting.json'))),1)

    def test_active_after_crash_keeps_text_and_raw(self):
        p=self.root/'20261229-100001-a';p.mkdir();raw=b'\x09\x00'*32000;(p/'mic.raw').write_bytes(raw)
        d=meeting(recording_state='recording',pending=True,duration=.1);d['rows']=[[0,'Вы','Тестовая реплика']];d['notes']=[[.2,'Заметка','сохранено']]
        storage.write(p/'meeting.json',d);self.assertEqual(storage.reconcile_recordings(self.root),(1,0))
        r=storage.read(p/'meeting.json');self.assertEqual(r['rows'],d['rows']);self.assertEqual(r['notes'],d['notes']);self.assertEqual(r['duration'],2);self.assertEqual((p/'mic.raw').read_bytes(),raw)

    def test_corrupt_primary_recovers_backup_preserves_bytes(self):
        p=self.root/'20261229-100002-a';p.mkdir();(p/'app.raw').write_bytes(b'\x01\x00'*8)
        d=meeting(recording_state='recording',pending=True);d['rows']=[[0,'Вы','очень важная запись']];storage.write(p/'meeting.json',d);storage.write(p/'meeting.json',meeting(recording_state='processing',pending=True));broken=b'{';(p/'meeting.json').write_bytes(broken)
        self.assertEqual(storage.reconcile_recordings(self.root),(1,0));r=storage.read(p/'meeting.json');self.assertEqual(r['rows'],d['rows']);self.assertEqual(next(p.glob('meeting.json.corrupt-*')).read_bytes(),broken)

    def test_corrupt_settings_safe_recovery(self):
        p=self.root/'settings.json';storage.write(p,dict(theme=2,auto=2,remote=True,days=1,dict='Test=ok'));storage.write(p,dict(theme=1));p.write_bytes(b'{')
        data,warning=storage.load_settings(self.root);self.assertTrue(warning);self.assertEqual(data['theme'],2);self.assertEqual((data['auto'],data['remote'],data['days']),(0,False,0));self.assertEqual(next(self.root.glob('settings.json.corrupt-*')).read_bytes(),b'{');self.assertEqual(storage.read(p),data)

    def test_invalid_settings_types_safe(self):
        p=self.root/'settings.json';storage.write(p,dict(theme=[],auto='2',remote=1,days='5',speakers=999,color='red',dict=None))
        data,warning=storage.load_settings(self.root);self.assertTrue(warning);self.assertNotIn('theme',data);self.assertNotIn('speakers',data);self.assertEqual((data['auto'],data['remote'],data['days']),(0,False,0))

    def test_empty_started_record_is_visible_error(self):
        p=self.root/'20261229-100003-a';p.mkdir();storage.write(p/'meeting.json',meeting(recording_state='starting',pending=True));self.assertEqual(storage.reconcile_recordings(self.root),(1,0));self.assertEqual(storage.read(p/'meeting.json')['recording_state'],'error')

    def test_completed_expired_record_not_recreated(self):
        p=self.root/'20261229-100004-a';p.mkdir();d=meeting(recording_state='completed',pending=False);d['rows']=[[0,'Вы','Текст']];storage.write(p/'meeting.json',d);before=(p/'meeting.json').read_bytes();self.assertEqual(storage.reconcile_recordings(self.root),(0,0));self.assertEqual((p/'meeting.json').read_bytes(),before);self.assertFalse(storage.has_raw(p))


class ModelTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.root=Path(self.tmp.name);self.addCleanup(self.tmp.cleanup)
        self.content=b'pinned test data';self.h=hashlib.sha256(self.content).hexdigest();self.item=('https://example.invalid/a.bin',self.h,['a.bin'])
        self.patch=patch.dict(model_integrity.MANIFEST,{'a.bin':[len(self.content),self.h]},clear=True);self.patch.start();self.addCleanup(self.patch.stop)

    def test_corrupt_and_zero_length_rejected_repaired(self):
        p=self.root/'a.bin';p.touch();self.assertFalse(model_integrity.ready(self.root,[self.item]));p.write_bytes(b'X'*len(self.content));self.assertFalse(model_integrity.ready(self.root,[self.item]));
        model_integrity.download(self.root,[self.item],lambda *_:None,opener=lambda *a,**kw:io.BytesIO(self.content))
        self.assertTrue(model_integrity.ready(self.root,[self.item],force=True));self.assertEqual(p.read_bytes(),self.content);self.assertEqual(next(self.root.glob('a.bin.corrupt-*')).read_bytes(),b'X'*len(self.content))

    def test_corrupt_download_never_installed(self):
        p=self.root/'a.bin';p.write_bytes(b'old')
        with self.assertRaises(ValueError):model_integrity.download(self.root,[self.item],lambda *_:None,opener=lambda *a,**kw:io.BytesIO(b'invalid'))
        self.assertEqual(p.read_bytes(),b'old');self.assertFalse(model_integrity.ready(self.root,[self.item]))

    def test_cache_invalidates_same_size_changed_model(self):
        p=self.root/'a.bin';p.write_bytes(self.content);self.assertTrue(model_integrity.ready(self.root,[self.item]));p.write_bytes(b'X'*len(self.content));self.assertFalse(model_integrity.ready(self.root,[self.item],force=True))

    def test_zip_duplicate_member_rejected(self):
        buf=io.BytesIO()
        with zipfile.ZipFile(buf,'w') as z:z.writestr('folder/a.bin',self.content);z.writestr('other/a.bin',self.content)
        payload=buf.getvalue();item=('https://example.invalid/a.zip',hashlib.sha256(payload).hexdigest(),['a.bin'])
        with self.assertRaises(ValueError):model_integrity.download(self.root,[item],lambda *_:None,opener=lambda *a,**kw:io.BytesIO(payload))
        self.assertFalse((self.root/'a.bin').exists())

    def test_native_model_guard_blocks_loading_corrupt_files(self):
        import engine
        with patch.object(engine,'MODELS',self.root),patch.object(engine.so.OfflineRecognizer,'from_transducer') as load:
            with self.assertRaises(ValueError):engine.model(True)
            load.assert_not_called()

    def test_unknown_module_fails_closed(self):
        self.assertFalse(model_integrity.ready(self.root,[('x','digest',['unknown'])]))


class RecorderTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.root=Path(self.tmp.name);self.addCleanup(self.tmp.cleanup)

    def test_resampler_chunked_equals_whole_and_antialias(self):
        t=np.arange(48001)/48000;x=(np.sin(2*np.pi*1000*t)*5000).astype('<i2')
        a=audio.PCMDownsampler().feed(x);r=audio.PCMDownsampler();b=np.concatenate([r.feed(x[i:i+127]) for i in range(0,len(x),127)]);self.assertEqual(len(a),len(x)//3);np.testing.assert_array_equal(a,b)
        hi=audio.PCMDownsampler().feed((np.sin(2*np.pi*13000*t)*5000).astype('<i2'))[100:];self.assertLess(np.std(hi),np.std(a[100:])*.1)

    def test_stop_failure_keeps_state_and_files_retryable_no_truncate(self):
        r=audio.Recorder(self.root);r._started=True;r.offset=.1
        raw=b'\x01\x02'*16000
        for i,n in enumerate(['mic.raw','app.raw']):
            (self.root/n).write_bytes(raw);r.files[i]=(self.root/n).open('ab',buffering=0)
        stream=MagicMock();stream.active=True;stream.close.side_effect=OSError('simulated close failure');r.mic=stream
        with self.assertRaises(audio.RecordingStopError):r.stop()
        self.assertFalse(r.stopped);self.assertEqual(r.state.value,2);self.assertTrue(all(f.closed for f in r.files.values()));self.assertEqual((self.root/'app.raw').read_bytes(),raw)
        stream.close.side_effect=None;r.stop();self.assertTrue(r.stopped);self.assertEqual((self.root/'app.raw').read_bytes(),raw)
        r.stop() # idempotent

    def test_pause_no_leak_two_channels(self):
        r=audio.Recorder(self.root);r._started=True;r.files={i:(self.root/n).open('xb',buffering=0) for i,n in enumerate(['mic.raw','app.raw'])};clock=[1000.]
        with patch.object(audio.time,'monotonic',side_effect=lambda:clock[0]):
            r.pause();clock[0]+=1;r.store(0,np.full(16000,1234,dtype='<i2'));r.store(1,np.full(16000,-1234,dtype='<i2'));r.pause();clock[0]+=20;r.store(0,np.full(16000,2222,dtype='<i2'));r.store(1,np.full(16000,-2222,dtype='<i2'));r.pause();clock[0]+=1;r.store(0,np.full(16000,3333,dtype='<i2'));r.store(1,np.full(16000,-3333,dtype='<i2'));r.stop()
        self.assertEqual(r.elapsed(),2)
        for i,n in enumerate(['mic.raw','app.raw']):
            x=np.fromfile(self.root/n,'<i2');self.assertEqual(len(x),32000);self.assertTrue(np.all(x[:16000]==(1234 if i==0 else -1234)));self.assertTrue(np.all(x[16000:]==(3333 if i==0 else -3333)))

    def test_failed_mic_preflight_never_falls_back(self):
        import sounddevice as sd
        r=audio.Recorder(self.root)
        with patch.object(sd,'check_input_settings',side_effect=RuntimeError('missing device')),patch.object(sd,'RawInputStream') as stream:
            with self.assertRaisesRegex(RuntimeError,'Только приложение'):r.start(42,None)
            stream.assert_not_called();self.assertFalse(r.files)


if __name__=='__main__':unittest.main()
