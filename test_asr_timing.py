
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
        x[16000*3:16000*4]=.08*np.sin(2*np.pi*200*np.arange(16000)/16000)
        x[16000*7:16000*8]=.06*np.sin(2*np.pi*200*np.arange(16000)/16000)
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
        t=np.arange(32000)/16000
        x=(.04*np.sin(2*np.pi*200*t)+.02*np.sin(2*np.pi*400*t)).astype("f")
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

    def test_overlap_preserves_phrase_dictionary_and_short_partition(self):
        class Result:
            text=" alpha beta gamma delta"
            tokens=[" alpha"," beta"," gamma"," delta"]
            timestamps=[.2,.6,1.3,1.8]
        x=np.ones(32000,dtype="f")*.04
        with patch.object(engine,"_asr_result",return_value=Result()) as decode:
            rows=engine._recognize_overlap(object(),x,0.,[(0.,1.2,0),(.8,2.,1)],"beta gamma=joined")
        decode.assert_called_once()
        self.assertEqual(len(rows),1)
        self.assertEqual(rows[0][1],"Alpha joined delta")
        with patch.object(engine,"_asr_result",return_value=Result()):
            rows=engine._recognize_overlap(object(),x,0.,[(.1,.16,0),(.12,.18,1)],"")
        self.assertEqual([r[1] for r in rows],["Alpha beta gamma delta"])

    def test_distinct_local_overlap_survives_forced_global_count(self):
        self.assertEqual(engine._distinct_overlap_intervals([(0.,1.,0),(.5,1.4,1),(.1,.2,0)]),[(.5,1.)])
        self.assertEqual(engine._distinct_overlap_intervals([(0.,1.,0),(.5,1.4,0)]),[])
        with tempfile.TemporaryDirectory() as td:
            p=Path(td)
            t=np.arange(32000)/16000
            x=(1000*np.sin(2*np.pi*180*t)+500*np.sin(2*np.pi*360*t)).astype("<i2")
            x[1000:3000]=0
            x.tofile(p/"app.raw")
            # Global count=1 collapses two locally concurrent speakers;
            # row text/label stay unchanged, but uncertainty must survive.
            spans=engine.DiarizationSpans([(0.,2.,0)],[(.5,1.)])
            timing=[]
            with patch.object(engine,"model",return_value=object()),patch.object(engine,"diarize",return_value=spans) as diarize,patch.object(engine,"_recognize",return_value=("Words",.2,1.8)) as recognize:
                rows=engine.finalize(p,{"speakers":1},lambda *_:None,timing=timing)
                diarize.reset_mock();recognize.reset_mock()
            self.assertEqual(len(rows),1)
            self.assertEqual(rows[0][2],"Words")
            self.assertTrue(timing[0]["overlap"])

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
            x[5*16000:6*16000]=(1000*np.sin(2*np.pi*200*np.arange(16000)/16000)).astype("<i2")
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
class SpeechEvidenceTests(unittest.TestCase):
    def test_quiet_noise_and_isolated_click_do_not_decode(self):
        rng=np.random.default_rng(814)
        x=rng.normal(0,.00050,16000*12).astype("f")
        x[16000*5:16000*5+10]=.04
        self.assertEqual(engine._activity(x,padding=0),[])
        from unittest.mock import Mock
        asr=Mock()
        self.assertIsNone(engine._asr_result(asr,x))
        asr.create_stream.assert_not_called()

    def test_stationary_loud_noise_and_dc_do_not_decode(self):
        rng=np.random.default_rng(817)
        x=rng.normal(0,.03,16000*2).astype("f")
        self.assertEqual(engine._activity(x,padding=0),[])
        self.assertEqual(engine._activity(np.full(32000,.02,dtype="f")),[])
        t=np.arange(32000)/16000
        hum=(.03*np.sin(2*np.pi*100*t)+rng.normal(0,.0001,len(t))).astype("f")
        self.assertEqual(engine._activity(hum,padding=0),[])

    def test_quiet_short_voiced_activity_survives_and_normalizes_copy(self):
        rng=np.random.default_rng(818)
        x=rng.normal(0,.00013,16000*3).astype("f")
        t=np.arange(16000*.18)/16000
        x[16000:16000+len(t)]+=.0017*np.sin(2*np.pi*180*t)
        orig=x.copy()
        self.assertTrue(engine._activity(x,padding=0))
        from unittest.mock import Mock
        asr=Mock()
        asr.create_stream.return_value.result=object()
        result=engine._asr_result(asr,x)
        self.assertIsNotNone(result)
        fed=asr.create_stream.return_value.accept_waveform.call_args.args[1]
        self.assertGreater(float(np.max(np.abs(fed))),float(np.max(np.abs(x))))
        self.assertTrue(np.array_equal(x,orig))

    def test_short_cluster_reattaches_with_distinctive_acoustic_evidence(self):
        vectors=np.array([[1,0,0],[.98,.02,0],[0,1,0],[0,.99,.02],[.60,.15,.78],
                          [0,0,1],[.60,.15,.78],[.60,.15,.78]],dtype="f")
        vectors/=np.linalg.norm(vectors,axis=1,keepdims=True)
        spans=[(0,5),(6,10),(12,17),(18,23),(10.02,10.8),
               (10.9,11.5),(30,30.7),(1,1.8)]
        labels=[0,0,1,1,2,3,4,5]
        result=engine._reattach_short_clusters(list(vectors),list(range(len(vectors))),spans,labels)
        self.assertEqual(result,[0,0,1,1,0,3,0,3])
        # The last short speaker is not collapsed into its concurrent
        # stable voice 0; independent relative-nearest evidence supports 3.
        self.assertNotEqual(result[7],0)
        self.assertEqual(labels,[0,0,1,1,2,3,4,5])

    def test_rare_pair_preserved_without_merging_into_other_speakers(self):
        vectors=np.array([[1,0,0,0,0],[.99,.01,0,0,0],[0,1,0,0,0],
                          [0,.99,.01,0,0],[0,0,1,0,0],[0,0,.50,.866,0],
                          [0,0,0,0,1]],dtype="f")
        vectors/=np.linalg.norm(vectors,axis=1,keepdims=True)
        spans=[(0,4),(5,9),(11,15),(16,19),(20,21),(27,28),(29,29.8)]
        labels=[0,0,1,1,2,3,4]
        result=engine._reattach_short_clusters(list(vectors),list(range(7)),spans,labels)
        self.assertEqual(result,[0,0,1,1,2,2,4])

    def test_mic_speech_regions_split_timing_without_duplicate_decode(self):
        class Result:
            text=" alpha beta gamma delta"
            tokens=[" alpha"," beta"," gamma"," delta"]
            timestamps=[1.05,1.5,6.1,6.7]
        part=np.zeros(8*16000,dtype="f")
        with patch.object(engine,"_asr_result",return_value=Result()) as decode:
            rows=engine._recognize_mic_regions(object(),part,[(1.,2.),(6.,7.)],"")
        decode.assert_called_once()
        self.assertEqual([x[1] for x in rows],["Alpha beta","Gamma delta"])
        self.assertLessEqual(rows[0][3],2.04)
        self.assertGreaterEqual(rows[1][2],5.96)
        self.assertEqual(len(engine._mic_groups([(1.,2.),(2.14,3.)])),1)

    def test_mic_split_preserves_dictionary_and_malformed_tokens(self):
        class Result:
            text=" one two"
            tokens=[" one"," two"]
            timestamps=[1.05,6.1]
        part=np.zeros(8*16000,dtype="f")
        with patch.object(engine,"_asr_result",return_value=Result()):
            rows=engine._recognize_mic_regions(object(),part,[(1.,2.),(6.,7.)],"one two=both")
        self.assertEqual([x[1] for x in rows],["Both"])
        Result.tokens=[" one"," three"]
        with patch.object(engine,"_asr_result",return_value=Result()):
            rows=engine._recognize_mic_regions(object(),part,[(1.,2.),(6.,7.)],"")
        self.assertEqual([x[1] for x in rows],["One two"])
        Result.tokens=[" one"," two"]
        Result.timestamps=[6.1,1.05]
        with patch.object(engine,"_asr_result",return_value=Result()):
            rows=engine._recognize_mic_regions(object(),part,[(1.,2.),(6.,7.)],"")
        self.assertEqual([x[1] for x in rows],["One two"])

    def test_isolated_unrepresented_quiet_voice_retried_without_replacing_words(self):
        class Result:
            text=" first final"
            tokens=[" first"," final"]
            timestamps=[1.05,6.1]
        part=np.zeros(8*16000,dtype="f")
        t=np.arange(12800)/16000
        part[3*16000:3*16000+len(t)]=.003*np.sin(2*np.pi*180*t)+.002*np.sin(2*np.pi*360*t)
        with patch.object(engine,"_asr_result",return_value=Result()) as decode,patch.object(engine,"_recognize",return_value=("Quiet",.25,.78)) as retry:
            rows=engine._recognize_mic_regions(object(),part,[(1.,2.),(3.,3.8),(6.,7.)],"")
        decode.assert_called_once();retry.assert_called_once()
        self.assertEqual([x[1] for x in rows],["First","Quiet","Final"])
        self.assertGreaterEqual(rows[1][2],2.96)
        self.assertLessEqual(rows[1][3],3.84)
        part[3*16000:3*16000+len(t)]=.003*np.random.default_rng(819).normal(size=len(t))
        with patch.object(engine,"_asr_result",return_value=Result()),patch.object(engine,"_recognize") as retry:
            rows=engine._recognize_mic_regions(object(),part,[(1.,2.),(3.,3.8),(6.,7.)],"")
        retry.assert_not_called();self.assertEqual([x[1] for x in rows],["First","Final"])

class UncertaintyOutputTests(unittest.TestCase):
    def test_overlap_output_retains_source_rows_without_false_certainty(self):
        data={'rows':[[1.5,'Спикер 1','Тестовая реплика'],[3.0,'Спикер 2','Другой текст']], 'notes':[], 'row_timing':[{'overlap':True},{'overlap':False}]}
        before=[row.copy() for row in data['rows']]
        text=engine.transcript(data)
        self.assertIn('возможное перекрытие голосов; спикер условный',text)
        self.assertEqual(data['rows'],before)
        self.assertIn('Спикер 2: Другой текст',text)


if __name__=="__main__": unittest.main()
