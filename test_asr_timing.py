
import os, tempfile, unittest, wave
from pathlib import Path
from unittest.mock import patch
import numpy as np
_TMP=tempfile.TemporaryDirectory()
os.environ.setdefault("KIWI_DATA",_TMP.name)
import engine

class TimingTests(unittest.TestCase):
    def test_activity_silence_and_late_speech(self):
        x=np.zeros(16000*9,dtype="f")
        x[16000*3:16000*4]=.08
        x[16000*7:16000*8]=.06
        spans=engine._activity(x)
        self.assertEqual(len(spans),2)
        self.assertAlmostEqual(spans[0][0],2.90,places=2)
        self.assertAlmostEqual(spans[1][1],8.10,places=2)
        self.assertEqual(engine._activity(np.zeros(16000*5,dtype="f")),[])
    def test_token_time_and_fallback(self):
        class Result:
            text=" тест"; timestamps=[0.78,1.10]
        class Stream:
            result=Result()
            def accept_waveform(self,*_): pass
        class Asr:
            def create_stream(self):return Stream()
            def decode_stream(self,st):pass
        x=np.full(32000,.04,dtype="f")
        self.assertEqual(engine.transcribe(Asr(),x),"Тест")
        text,a,b=engine._recognize(Asr(),x)
        self.assertAlmostEqual(a,.78)
        self.assertAlmostEqual(b,1.14)
        Result.timestamps=[float("nan"),-3,99]
        self.assertEqual(engine._recognize(Asr(),x),("Тест",None,None))
    def test_cluster_forced_and_auto(self):
        # Three distinguishable repeated voices, including two similar.
        x=np.array([[1,0,0],[.98,.02,0],[0,1,0],[0,.99,.02],
                    [.45,.1,.888],[.43,.12,.89]],dtype="f")
        x/=np.linalg.norm(x,axis=1,keepdims=True)
        for k in (-1,3):
            labs=engine._cluster_embeddings(list(x),k)
            self.assertEqual(len(set(labs)),3)
            self.assertEqual(labs[0],labs[1])
            self.assertEqual(labs[2],labs[3])
            self.assertEqual(labs[4],labs[5])
        self.assertEqual(len(set(engine._cluster_embeddings(list(x[:2]),5))),2)
    def test_cluster_cap_and_empty(self):
        self.assertEqual(engine._cluster_embeddings([],3),[])
        rng=np.random.default_rng(42)
        v=rng.normal(size=(600,16)).astype("f")
        v/=np.linalg.norm(v,axis=1,keepdims=True)
        labs=engine._cluster_embeddings(list(v),7,limit=40)
        self.assertEqual(len(labs),len(v))
        self.assertEqual(len(set(labs)),7)
    def test_overlap_disjoint(self):
        for spans in ([(0,3,1),(2,5,2)],[(0,10,1),(1,8,2),(4,6,3),(5,12,4)]):
            out=engine._disjoint(spans)
            self.assertTrue(all(b<=c for (_,b,_),(c,_,_) in zip(out,out[1:])))
            self.assertAlmostEqual(sum(b-a for a,b,_ in out),max(b for a,b,_ in spans)-min(a for a,b,_ in spans))
    def test_overlap_recognized_once_and_complete_words_attributed(self):
        class Result:
            text = " alpha beta gamma delta"
            tokens = [" al", "pha", " ", "beta", " gam", "ma", " delta"]
            timestamps = [.20,.30,.65,.80,1.30,1.40,1.80]
        x = np.full(32000,.04,dtype="f")
        spans = [(0.,1.2,0),(.8,2.,1)]
        with patch.object(engine,"_asr_result",return_value=Result()) as decode:
            rows=engine._recognize_overlap(object(),x,0.,spans,"")
        decode.assert_called_once()
        self.assertEqual([(r[0],r[1]) for r in rows],[(0,"Alpha beta"),(1,"Gamma delta")])
        self.assertEqual(len(engine._overlap_groups(spans)),1)

    def test_chunk_sizes_and_content(self):
        x=np.arange(700000,dtype="f")
        for size in (.5,1.0,2.0,16):
            parts=list(engine.chunks(x,size=size))
            self.assertTrue(np.array_equal(x,np.concatenate([y for _,y in parts])))
    def test_mix_missing_and_truncated_preserve_raw(self):
        with tempfile.TemporaryDirectory() as td:
            p=Path(td)
            raw=np.arange(10000,dtype="<i2").tobytes()+b"\x80"
            (p/"mic.raw").write_bytes(raw)
            engine.mix(p)
            self.assertEqual((p/"mic.raw").read_bytes(),raw)
            self.assertFalse((p/"app.raw").exists())
            with wave.open(str(p/"play.wav"),"rb") as w:
                self.assertEqual(w.getnframes(),10000)
                self.assertEqual(w.readframes(10000),raw[:-1])
            self.assertEqual(len(engine.samples(p/"mic.raw")),10000)
            self.assertEqual(len(engine.samples(p/"app.raw")),0)
    def test_empty_finalization_no_model(self):
        with tempfile.TemporaryDirectory() as td:
            p=Path(td)
            with patch.object(engine,"model",side_effect=AssertionError("not needed")):
                self.assertEqual(engine.finalize(p,{},lambda *_:None),[])
            with wave.open(str(p/"play.wav"),"rb") as w:self.assertEqual(w.getnframes(),0)
    def test_finalize_relative_token_and_timing(self):
        with tempfile.TemporaryDirectory() as td:
            p=Path(td)
            x=np.zeros(10*16000,dtype="<i2")
            x[5*16000:6*16000]=1000
            x.tofile(p/"mic.raw")
            timing=[]
            with patch.object(engine,"model",return_value=object()),patch.object(engine,"_recognize",return_value=("Тест",4.80,5.70)):
                rows=engine.finalize(p,{},lambda *_:None,timing=timing)
            self.assertEqual(len(rows),1)
            self.assertEqual(rows[0][1:],"Вы Тест".split())
            self.assertGreater(rows[0][0],4.8)
            self.assertGreaterEqual(timing[0]["start"],4.96)
            self.assertAlmostEqual(timing[0]["end"],5.70,places=2)
            self.assertEqual(timing[0]["start"],rows[0][0])
            self.assertFalse(timing[0]["overlap"])
class UncertaintyOutputTests(unittest.TestCase):
    def test_overlap_output_retains_source_rows_without_false_certainty(self):
        data={'rows':[[1.5,'Спикер 1','Тестовая реплика'],[3.0,'Спикер 2','Другой текст']], 'notes':[], 'row_timing':[{'overlap':True},{'overlap':False}]}
        before=[row.copy() for row in data['rows']]
        text=engine.transcript(data)
        self.assertIn('перекрытие голосов; спикер условный',text)
        self.assertEqual(data['rows'],before)
        self.assertIn('Спикер 2: Другой текст',text)


if __name__=="__main__": unittest.main()
