import copy
import hashlib
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
import numpy as np
import engine
import review_asr as review
from storage import OperationCancelled


def meeting(spec, primary=engine.ASR_STANDARD):
    rows=[]; timing=[]
    for start,end,ch,text,*flags in spec:
        who='Вы' if ch=='mic' else 'Спикер 1'
        rows.append([start,who,text]);timing.append(dict(start=start,end=end,channel=ch,speaker=who,text=text,overlap=bool(flags and flags[0])))
    return dict(rows=rows,row_timing=timing,asr_engine=primary)


class ReviewComparisonTests(unittest.TestCase):
    def test_numeric_decimal_and_units(self):
        for a,b in [('одна целая пять десятых киловатта','1,5 кВт'),('два процента','2%'),('ноль целых шестнадцать сотых миллиметра','0.16 мм'),('двести двадцать вольт','220 В'),('пятьдесят шесть миллиметров','56 мм'),('три четверти','0,75'),('полтора часа','1.5 часа'),('десять ампер','10 А'),('два метра','2 м'),('DN100','DN 100'),('не менее 5 мм','≥5 мм')]:
            with self.subTest(a=a,b=b):
                self.assertEqual(review.disagreements(a,b),[])
        self.assertIn('numeric_difference',review.disagreements('1,5 кВт','15 кВт'))
        self.assertIn('unit_difference',review.disagreements('1,5 кВт','1,5 кг'))
        self.assertIn('numeric_difference',review.disagreements('два миллиметра','миллиметра'))
        # Unspoken punctuation-free sequences are not silently reinterpreted
        # as decimal values, times, or serial identifiers.
        self.assertIn('numeric_difference',review.disagreements('один пять','15'))
        self.assertIn('numeric_difference',review.disagreements('один и пять','1,5'))
        self.assertIn('numeric_difference',review.disagreements('двенадцать три','123'))
        self.assertIn('numeric_difference',review.disagreements('двадцать пятнадцать','35'))
        self.assertEqual(review.disagreements('ноль тысяч','0'),[])
        self.assertIn('numeric_difference',review.disagreements('ноль тысяч','1000'))
        self.assertEqual(review.disagreements('два миллиона три тысячи','2003000'),[])
        self.assertIn('numeric_difference',review.disagreements('123456789012345678901234567890','123456789012345678901234567891'))
        self.assertIn('numeric_difference',review.disagreements('123456789012345678901234567890.1','123456789012345678901234567890.2'))
        self.assertEqual(review.disagreements('123456789012345678901234567890 целых одна десятая','123456789012345678901234567890.1'),[])
        self.assertIn('numeric_difference',review.disagreements('нулевой критерий','иной критерий'))
        self.assertIn('identifier_difference',review.disagreements('DN100','DN150'))
        self.assertIn('identifier_difference',review.disagreements('R12','R11'))
        self.assertIn('identifier_difference',review.disagreements('Ø250','Ø200'))
        self.assertIn('identifier_difference',review.disagreements('DN100','Ø100'))
        self.assertIn('unit_difference',review.disagreements('10 А','10'))
        self.assertIn('numeric_bound_difference',review.disagreements('не менее 5 мм','не более 5 мм'))
        self.assertIn('numeric_bound_difference',review.disagreements('±5 мм','5 мм'))
        self.assertIn('numeric_bound_difference',review.disagreements('прежнее значение 5 мм','текущее значение 5 мм'))

    def test_negation_names_roles_and_punctuation(self):
        self.assertIn('negation_difference',review.disagreements('Не утверждаем паспорт','Утверждаем паспорт'))
        self.assertIn('negation_difference',review.disagreements('Не утверждаем паспорт, принимаем схему','Утверждаем паспорт, не принимаем схему'))
        self.assertIn('negation_difference',review.disagreements('Не утверждаем вариант А; утверждаем Б','Утверждаем А; не утверждаем вариант Б'))
        self.assertIn('name_difference',review.disagreements('Ирина проверит паспорт','Мария проверит паспорт'))
        self.assertIn('responsibility_difference',review.disagreements('Инженер проверит паспорт','Подрядчик проверит паспорт'))
        self.assertIn('task_difference',review.disagreements('Ирина проверит паспорт','Ирина отправит паспорт'))
        self.assertEqual(review.disagreements('Ирина, проверьте паспорт!','Ирине проверить паспорт.', ['task','name']),[])
        self.assertEqual(review.disagreements('2 %; не менять','2 процента не менять'),[])
        self.assertEqual(review.disagreements('Значение 15 кВт','Значение 15 кВт'),[]) # agreement is not a correctness guarantee
        self.assertIn('alternate_empty',review.disagreements('Срок 12 часов',''))
        self.assertIn('overlap',review.cues('Необычный комментарий',True))


class ReviewPlanningTests(unittest.TestCase):
    def test_channels_bounds_dedup_and_complete_rows(self):
        d=meeting([(1.,3.,'app','2 процента'),(3.1,4.0,'app','Не утверждаем'),(4.0,6.,'mic','5 мм'),(4.15,5.6,'app','Ирина проверит'),(8.,26.,'app','15 кВт')])
        win,stats=review.plan_review(d,{'app':30,'mic':30})
        self.assertEqual(stats['candidate_rows'],5)
        self.assertEqual(stats['checked_rows'],4)
        self.assertEqual(stats['skipped_rows'],1)
        self.assertEqual(len(win),2)
        self.assertEqual([x['row_indices'] for x in win],[[0,1,3],[2]])
        for w in win:self.assertLessEqual(w['end']-w['start'],review.MAX_WINDOW)
        self.assertTrue(all(w['end']<=30 for w in win))

    def test_budget_balanced_temporal_thirds(self):
        d=meeting([(1.,2.,'app','1 мм'),(3.,4.,'app','2 мм'),(45.,46.,'app','3 мм'),(80.,81.,'app','4 мм')])
        win,stats=review.plan_review(d,{'app':90,'mic':90},max_windows=3,max_audio_seconds=4)
        self.assertEqual([w['row_indices'][0] for w in win],[0,2,3])
        self.assertEqual(stats['checked_rows'],3)
        self.assertEqual(stats['skipped_rows'],1)

    def test_invalid_timing_and_bounds(self):
        d=meeting([(1.,2.,'app','1 мм'),(5.,6.,'mic','2 мм')])
        d['row_timing'][0]['text']='wrong'
        win,stats=review.plan_review(d,{'app':10,'mic':10})
        self.assertEqual(stats['invalid_rows'],1)
        self.assertEqual([w['row_indices'] for w in win],[[1]])
        d['row_timing'][1]['start']=float('nan')
        with self.assertRaises(ValueError):review.plan_review(d,{'app':10,'mic':10})
        with self.assertRaises(ValueError):review.plan_review(meeting([]),{'app':10,'mic':10},max_audio_seconds=1000)
        with self.assertRaises(ValueError):review.plan_review(meeting([]),{'app':10,'mic':10},max_windows=1000)


class ReviewExecutionTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup);self.folder=Path(self.tmp.name)
        t=np.arange(4*16000)/16000
        x=(1000*np.sin(2*np.pi*180*t)+500*np.sin(2*np.pi*360*t)).astype('<i2')
        x.tofile(self.folder/'app.raw');(self.folder/'play.wav').write_bytes(b'unchanged')
        self.data=meeting([(0.1,2.1,'app','1,5 кВт')])
    def test_readonly_exact_alternate_and_invalidated_on_edit(self):
        class Result:
            text='15 кВт';tokens=['15',' кВт'];timestamps=[.2,.7]
        before=copy.deepcopy(self.data);raw=(self.folder/'app.raw').read_bytes()
        with patch.object(engine,'giga_model',return_value=object()) as giga,patch.object(engine,'model') as primary,patch.object(engine,'download') as fetch,patch.object(engine,'mix') as mix,patch.object(engine,'_asr_result',return_value=Result()):
            r=review.run_review(self.folder,self.data)
        giga.assert_called_once_with();primary.assert_not_called();fetch.assert_not_called();mix.assert_not_called()
        self.assertEqual(self.data,before);self.assertEqual((self.folder/'app.raw').read_bytes(),raw)
        self.assertEqual((self.folder/'play.wav').read_bytes(),b'unchanged')
        self.assertEqual(r['raw_sha256']['app'],hashlib.sha256(raw).hexdigest());self.assertEqual(r['schema'],1)
        self.assertEqual(r['items'][0]['row_indices'],[0]);self.assertEqual(r['items'][0]['primary'],'1,5 кВт');self.assertEqual(r['items'][0]['alternate'],'15 кВт');self.assertIn('numeric_difference',r['items'][0]['reasons'])
        self.assertTrue(review.review_valid(self.folder,self.data,r))
        corrupt=copy.deepcopy(r);corrupt['items'][0]['row_indices']=[999]
        self.assertFalse(review.review_valid(self.folder,self.data,corrupt))
        corrupt=copy.deepcopy(r);corrupt['items'][0]['primary']='unrelated text'
        self.assertFalse(review.review_valid(self.folder,self.data,corrupt))
        self.data['rows'][0][2]='15 кВт'
        self.assertFalse(review.review_valid(self.folder,self.data,r))
        self.data=before;self.assertTrue(review.review_valid(self.folder,self.data,r))
        (self.folder/'app.raw').write_bytes(raw+b'\x00\x00')
        self.assertFalse(review.review_valid(self.folder,self.data,r))

    def test_reverse_model_and_cancel_no_download(self):
        self.data['asr_engine']=engine.ASR_GIGA
        self.assertEqual(review.alternate_engine(self.data),engine.ASR_STANDARD)
        with patch.object(engine,'model',return_value=object()) as factory,patch.object(engine,'giga_model') as gala,patch.object(engine,'_asr_result',return_value=None):
            r=review.run_review(self.folder,self.data)
        factory.assert_called_once_with(True);gala.assert_not_called()
        self.assertIn('alternate_empty',r['items'][0]['flags'])
        with patch.object(engine,'model') as factory:
            with self.assertRaises(OperationCancelled):review.run_review(self.folder,self.data,cancelled=lambda:True)
        factory.assert_not_called()
        def stop(_):raise OperationCancelled()
        with self.assertRaises(OperationCancelled):review.run_review(self.folder,self.data,stop)
        self.assertEqual((self.folder/'play.wav').read_bytes(),b'unchanged')

    def test_source_change_mid_review_rejected(self):
        def changed(*_):
            self.data['rows'][0][2]='mutated';return None
        with patch.object(engine,'giga_model',return_value=object()),patch.object(engine,'_asr_result',side_effect=changed):
            with self.assertRaisesRegex(ValueError,'Source changed'):review.run_review(self.folder,self.data)

    def test_missing_model_fails_closed(self):
        with patch.object(engine,'giga_model',side_effect=ValueError('bad model')) as factory,patch.object(engine,'download') as download:
            with self.assertRaises(ValueError):review.run_review(self.folder,self.data)
        factory.assert_called_once();download.assert_not_called()

    def test_unsafe_source_rejected_before_decoder(self):
        with patch.object(review,'_unsafe_path',return_value=True),patch.object(engine,'giga_model') as factory:
            with self.assertRaises(ValueError):review.run_review(self.folder,self.data)
        factory.assert_not_called()

if __name__=='__main__':unittest.main()
