"""Optional ASR engine must not change default processing or fetch automatically."""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
import hashlib, gc
import numpy as np
import engine
import model_integrity

class AlternateAsrTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.addCleanup(gc.collect)
        self.root=Path(self.temp.name)
        self.addCleanup(patch.stopall)

    def test_explicit_engine_ids_and_pinned_separate_manifest(self):
        self.assertEqual(engine.asr_engine({}),engine.ASR_STANDARD)
        for value in (None,'gigaam','GIGAAM_V3',False,42):
            self.assertEqual(engine.asr_engine({'asr_engine':value}),engine.ASR_STANDARD)
        self.assertEqual(engine.asr_engine({'asr_engine':engine.ASR_GIGA}),engine.ASR_GIGA)
        names=[n for _,_,ns in engine.GIGA_FILES for n in ns]
        self.assertEqual(len(names),4)
        self.assertEqual(len(set(names)),4)
        self.assertTrue(all(n.startswith('giga-v3-') for n in names))
        self.assertFalse(set(names)&{n for _,_,ns in engine.FILES for n in ns})
        self.assertEqual(sum(model_integrity.MANIFEST[n][0] for n in names),229343109)
        for url,digest,names in engine.GIGA_FILES:
            self.assertIn('/resolve/0424d62637b37d8b7b1eb0f75a04d78dec55fdcc/',url)
            self.assertEqual(model_integrity.expected((url,digest,names))[names[0]][1],digest)

    def test_missing_alternate_does_not_download_fallback_or_rewrite_audio(self):
        (self.root/'app.raw').write_bytes(b'\x11\x00'*16000)
        (self.root/'play.wav').write_bytes(b'unchanged')
        with patch.object(engine,'MODELS',self.root/'missing'), patch.object(engine,'download') as fetch, patch.object(engine,'model') as default, patch.object(engine,'mix') as mix:
            self.assertFalse(engine.giga_ready(force=True))
            with self.assertRaises(ValueError):
                engine.finalize(self.root,{'asr_engine':engine.ASR_GIGA},lambda _:None)
            fetch.assert_not_called(); default.assert_not_called(); mix.assert_not_called()
        self.assertEqual((self.root/'play.wav').read_bytes(),b'unchanged')
        self.assertEqual((self.root/'app.raw').stat().st_size,32000)

    def test_giga_factory_uses_only_exact_pinned_files(self):
        with patch.object(engine,'MODELS',self.root), patch.object(engine,'require_models') as required, patch.object(engine.so.OfflineRecognizer,'from_transducer',return_value='giga') as create:
            self.assertEqual(engine.giga_model(),'giga')
        required.assert_called_once_with(engine.GIGA_FILES)
        create.assert_called_once_with(*[str(self.root/item[2][0]) for item in engine.GIGA_FILES],
            num_threads=2,model_type='nemo_transducer',decoding_method='modified_beam_search')

    def test_finalize_default_and_explicit_alternate_use_different_models(self):
        (self.root/'app.raw').write_bytes(np.zeros(16000,dtype='<i2').tobytes())
        for selected,expected in ((engine.ASR_STANDARD,'standard'),(engine.ASR_GIGA,'giga')):
            with self.subTest(selected=selected), patch.object(engine,'mix'), patch.object(engine,'require_models') as integrity, patch.object(engine,'_activity',side_effect=lambda x,*a,**k:[(0.,.9)] if len(x) else []), patch.object(engine,'diarize',return_value=[(0.,.9,0)]), patch.object(engine,'model',return_value='standard') as standard, patch.object(engine,'giga_model',return_value='giga') as giga, patch.object(engine,'_recognize',return_value=('word',.1,.5)) as recognize:
                t=[]
                rows=engine.finalize(self.root,{'asr_engine':selected},lambda _:None,timing=t)
                self.assertEqual(len(rows),1)
                self.assertEqual(recognize.call_args.args[0],expected)
                if selected==engine.ASR_STANDARD:
                    standard.assert_called_once_with(True);giga.assert_not_called();integrity.assert_not_called()
                else:
                    standard.assert_not_called();giga.assert_called_once_with();integrity.assert_called_once_with(engine.GIGA_FILES)
    def test_optional_missing_corrupt_and_repair_are_not_default_activation(self):
        names=[n for _,_,ns in engine.GIGA_FILES for n in ns]
        manifest={}
        items=[]
        for i,name in enumerate(names):
            data=('fixture-'+str(i)).encode()
            manifest[name]=[len(data),hashlib.sha256(data).hexdigest()]
            items.append(('https://example.invalid/'+name,manifest[name][1],[name]))
            (self.root/name).write_bytes(data)
        with patch.dict(model_integrity.MANIFEST,manifest,clear=True):
            self.assertTrue(model_integrity.ready(self.root,items,force=True))
            (self.root/names[1]).write_bytes(b'corrupt')
            self.assertFalse(model_integrity.ready(self.root,items,force=True))
            # The normal download guard refuses insufficient space before any I/O.
            with patch.object(model_integrity.shutil,'disk_usage',return_value=type('Disk',(),{'free':0})()), patch('urllib.request.urlopen') as opener:
                with self.assertRaises(OSError):
                    model_integrity.download(self.root,items,lambda _:None,opener=opener)
                opener.assert_not_called()
            self.assertEqual((self.root/names[1]).read_bytes(),b'corrupt')
            self.assertEqual(engine.asr_engine({}),engine.ASR_STANDARD)
if __name__=='__main__':unittest.main()
