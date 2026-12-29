"""Actual Qt review UI with local synthetic report/audio identities; no ASR or playback."""
import hashlib,json,os,sys,time,types,unittest
from copy import deepcopy
from pathlib import Path
from unittest.mock import patch,Mock
import test_ui_timeline as timeline
main=timeline.main
from review_ui import ReviewDialog,checked_items


def signature(folder,data):
    return hashlib.sha256(json.dumps([data.get('rows'),data.get('row_timing'),(folder/'app.raw').stat().st_size],ensure_ascii=False).encode()).hexdigest()


class ReviewUI(unittest.TestCase):
    setUpClass=classmethod(timeline.TimelineUI.setUpClass.__func__)
    tearDown=timeline.TimelineUI.tearDown
    check_inside=timeline.TimelineUI.check_inside

    def setUp(self):
        timeline.TimelineUI.setUp(self)
        self.w.data.update(recording_state='completed',pending=False,asr_engine=main.ASR_STANDARD,
                           summary='Синтетическое саммари',row_timing=[])
        self.w.data['rows']=[[1.0,'Вы','Трубопровод 50 мм'],[2.0,'Ирина','Второй слой 15 м²'],[3.0,'Вы','Проверить лист']]
        self.w.data['row_timing']=[dict(start=t,end=t+.2,speaker=s,text=x,channel='mic' if i==0 else 'app',overlap=False) for i,(t,s,x) in enumerate(self.w.data['rows'])]
        (self.case/'app.raw').write_bytes(b'\0\0'*16000*4)
        (self.case/'mic.raw').write_bytes(b'\0\0'*16000*4)
        (self.case/'play.wav').write_bytes(b'synthetic no playback')
        self.w.save();self.w.render(); self.app.processEvents()
        self.report=dict(schema=1,primary_engine=main.ASR_STANDARD,alternate_engine=main.ASR_GIGA,
            source_signature=signature(self.case,self.w.data),raw_sha256='0'*64,
            stats=dict(total_rows=3,candidate_rows=3,checked_rows=3,skipped_rows=0,invalid_rows=0,windows_checked=2,audio_seconds=2.2),items=[dict(id='second',row_indices=[1,2],start=2.0,end=3.3,channel='app',
                primary='Второй слой 15 м² Проверить лист',alternate='Второй слой 50 м². Проверить лист',reasons=['number','unit']),
                dict(id='first',row_indices=[0],start=1.0,end=1.9,channel='mic',primary='Трубопровод 50 мм',
                     alternate='Трубопровод 15 мм',reasons=['number'])])
        self.backend=types.SimpleNamespace(alternate_engine=lambda _:main.ASR_GIGA,
            review_valid=lambda folder,data,report:report['source_signature']==signature(folder,data),
            run_review=Mock(return_value=deepcopy(self.report)))
        patcher=patch.dict(sys.modules,{'review_asr':self.backend});patcher.start();self.addCleanup(patcher.stop)

    def persist(self):
        main.write(self.case/'review.json',self.report)

    def test_explicit_opt_in_and_model_gate(self):
        self.assertTrue(self.w.reviewBtn.isVisible())
        with patch.object(main,'giga_ready',return_value=False),patch.object(self.w,'_download_giga') as install:
            self.w.reviewBtn.click();install.assert_called_once_with(review_only=True);self.backend.run_review.assert_not_called()
        with patch.object(main,'giga_ready',return_value=True),patch.object(main.QMessageBox,'question',return_value=main.QMessageBox.No):
            self.w.reviewBtn.click();self.backend.run_review.assert_not_called()
        self.w.data['pending']=True;self.w.render();self.assertFalse(self.w.reviewBtn.isVisible())
        self.w.data['pending']=False;self.w.render()
        times=self.w.data.pop('row_timing')
        with patch.object(self.w,'_start_review') as start:
            self.w.reviewBtn.click();start.assert_not_called()
        self.assertIn('временные границы',self.w.info.text());self.w.data['row_timing']=times
        old=deepcopy(self.w.data)
        def finish_sync(job,finish,*args):finish(job())
        with patch.object(main,'giga_ready',return_value=True),patch.object(main.QMessageBox,'question',return_value=main.QMessageBox.Yes), \
             patch.object(self.w,'worker',side_effect=finish_sync),patch.object(self.w,'_show_review') as display:
            self.w.reviewBtn.click();self.backend.run_review.assert_called_once();display.assert_called_once()
        self.assertEqual(self.w.data,old)
        self.assertEqual(main.read(self.case/'review.json')['items'],self.report['items'])
        self.assertEqual(main.read(self.case/'meeting.json'),old)

    def test_actual_dialog_skip_play_and_stale(self):
        self.persist();before=(self.case/'meeting.json').read_bytes()
        def on_dialog(dlg):
            dlg.setAttribute(main.Qt.WA_DontShowOnScreen,True);dlg.show();self.app.processEvents()
            self.assertEqual(dlg.list.count(),2)
            self.assertEqual(dlg.primary.toPlainText(),'Трубопровод 50 мм')
            self.assertEqual(dlg.alternate.toPlainText(),'Трубопровод 15 мм')
            self.assertTrue(dlg.primary.isReadOnly() and dlg.alternate.isReadOnly())
            self.assertIn('Число',dlg.list.item(0).text())
            dlg.ignore.click();self.assertIn('Пропущено',dlg.list.item(0).text())
            self.assertEqual(main.read(self.case/'review.json')['ignored_ids'],['first'])
            dlg.ignore.click();self.assertEqual(main.read(self.case/'review.json')['ignored_ids'],[])
            dlg.play.click();dlg.hide();return dlg.result()
        with patch.object(ReviewDialog,'exec',on_dialog),patch.object(self.w,'seek') as seek:
            self.w.reviewBtn.click();seek.assert_called_once_with(1.0)
        self.assertEqual(before,(self.case/'meeting.json').read_bytes())
        self.w.data['rows'][0][2]='Ручная правка'
        with patch.object(ReviewDialog,'exec') as show,patch.object(self.w,'seek') as seek:
            self.w._show_review(self.case,self.report);show.assert_not_called();seek.assert_not_called()
        self.assertTrue(any(x in self.w.info.text() for x in ('изменились','не совпадают')))

    def test_manual_multiline_revision_preserves_summary_and_other_rows(self):
        self.persist();before=deepcopy(self.w.data)
        def on_dialog(dlg):
            dlg.list.setCurrentRow(1);dlg.edit.click();return dlg.result()
        def edit_manual(d,l,text):
            if text=='Редактировать':
                choice=d.findChild(main.QComboBox);self.assertEqual(choice.count(),2);choice.setCurrentIndex(1)
            elif text=='Сохранить':
                editor=d.findChild(main.QPlainTextEdit)
                self.assertEqual(editor.toPlainText(),'Проверить лист')
                editor.setPlainText('Проверить лист 12')
            return True
        with patch.object(ReviewDialog,'exec',on_dialog),patch.object(main,'accept',side_effect=edit_manual):
            self.w.reviewBtn.click()
        after=main.read(self.case/'meeting.json');self.assertEqual(after['rows'][:2],before['rows'][:2])
        self.assertEqual(after['rows'][2][2],'Проверить лист 12')
        self.assertEqual(after['summary'],before['summary']);self.assertTrue(after['summary_stale'])
        self.assertTrue(after['transcript_edited']);rev=after['revisions'][-1]
        self.assertEqual(main.read(self.case/'revisions'/rev),before)
        self.assertFalse(self.backend.review_valid(self.case,after,self.report))
        self.assertIn('выполните сверку заново',self.w.info.text())

    def test_manual_failure_and_invalid_report_fail_closed(self):
        old=deepcopy(self.w.data);self.persist()
        def on_dialog(dlg):dlg.edit.click();return dlg.result()
        def edit_manual(d,l,text):d.findChild(main.QPlainTextEdit).setPlainText('не будет сохранено');return True
        with patch.object(ReviewDialog,'exec',on_dialog),patch.object(main,'accept',side_effect=edit_manual), \
             patch.object(main,'save_revision',side_effect=OSError('synthetic disk failure')):
            self.w.reviewBtn.click()
        self.assertEqual(self.w.data,old);self.assertEqual(main.read(self.case/'meeting.json'),old)
        self.assertIn('предыдущую версию',self.w.info.text())
        broken=deepcopy(self.report);broken['items'][0]['row_indices']=[999]
        with patch.object(ReviewDialog,'exec') as show:self.w._show_review(self.case,broken);show.assert_not_called()
        with self.assertRaises(ValueError):checked_items(broken,self.w.data['rows'])

    def test_cancelled_worker_and_linked_sidecar_leave_meeting_intact(self):
        old=(self.case/'meeting.json').read_bytes()
        self.backend.run_review.side_effect=main.OperationCancelled()
        with patch.object(main,'giga_ready',return_value=True),patch.object(main.QMessageBox,'question',return_value=main.QMessageBox.Yes):
            self.w.reviewBtn.click();deadline=time.monotonic()+3
            while self.w.busy and time.monotonic()<deadline:
                self.app.processEvents();time.sleep(.01)
        self.assertFalse(self.w.busy);self.assertFalse((self.case/'review.json').exists())
        self.assertEqual((self.case/'meeting.json').read_bytes(),old)
        original=Path.is_symlink
        with patch.object(Path,'is_symlink',lambda path:path.name=='review.json' or original(path)),              patch.object(self.w,'_start_review') as start:
            self.w.reviewBtn.click();start.assert_not_called()
        self.assertIn('символическая ссылка',self.w.info.text())

    def test_expand_is_explicit_bounded_and_preserves_old_ignore_intersection(self):
        self.report['stats'].update(candidate_rows=3,checked_rows=1,skipped_rows=2)
        self.report['ignored_ids']=['first','second'];self.persist()
        original=(self.case/'review.json').read_bytes()
        def expand(dlg):
            self.assertEqual(dlg.repeat.text(),'Проверить больше')
            dlg.repeat.click();return dlg.result()
        with patch.object(ReviewDialog,'exec',expand),patch.object(main,'giga_ready',return_value=True), \
             patch.object(main.QMessageBox,'question',return_value=main.QMessageBox.No):
            self.w.reviewBtn.click();self.backend.run_review.assert_not_called()
        self.assertEqual((self.case/'review.json').read_bytes(),original)
        # A failed/cancelled expanded run must leave the complete quick report.
        self.backend.run_review.side_effect=main.OperationCancelled()
        with patch.object(ReviewDialog,'exec',expand),patch.object(main,'giga_ready',return_value=True), \
             patch.object(main.QMessageBox,'question',return_value=main.QMessageBox.Yes) as dialog:
            self.w.reviewBtn.click();deadline=time.monotonic()+3
            while self.w.busy and time.monotonic()<deadline:
                self.app.processEvents();time.sleep(.01)
            self.assertFalse(self.w.busy)
            self.assertIn('до 10 минут',dialog.call_args.args[2]);self.assertIn('128 фрагментов',dialog.call_args.args[2])
        self.assertEqual((self.case/'review.json').read_bytes(),original)
        self.assertEqual(self.backend.run_review.call_args.kwargs['max_audio_seconds'],600)
        self.assertEqual(self.backend.run_review.call_args.kwargs['max_windows'],128)
        # Success replaces only the review sidecar and retains still-present IDs.
        self.backend.run_review.side_effect=None
        report=deepcopy(self.report);report['items']=[report['items'][1]]
        report['stats'].update(checked_rows=2,skipped_rows=1,windows_checked=3)
        self.backend.run_review.return_value=report
        def finish_sync(job,finish,*args):finish(job())
        with patch.object(main,'giga_ready',return_value=True),patch.object(main.QMessageBox,'question',return_value=main.QMessageBox.Yes), \
             patch.object(self.w,'worker',side_effect=finish_sync),patch.object(self.w,'_show_review') as display:
            self.w._start_review(expanded=True,previous_report=self.report)
            display.assert_called_once()
        saved=main.read(self.case/'review.json');self.assertTrue(saved['expanded'])
        self.assertEqual(saved['ignored_ids'],['first']);self.assertEqual(saved['items'],report['items'])
        with patch.object(main.QMessageBox,'question') as confirm:
            self.w._start_review(expanded=True,previous_report=saved);confirm.assert_not_called()
        dlg=ReviewDialog(self.w,checked_items(saved,self.w.data['rows']),['first'],True,'Zipformer','GigaAM v3',lambda *_:None,saved['stats'],expanded=True)
        dlg.setAttribute(main.Qt.WA_DontShowOnScreen,True);dlg.show();self.app.processEvents()
        self.assertFalse(dlg.repeat.isVisible());self.assertFalse(dlg.repeat.isEnabled())
        self.assertTrue(any('всё ещё не проверена' in x.text() for x in dlg.findChildren(main.QLabel)))
        dlg._done('expand');self.assertIsNone(dlg.action);dlg.reject()

    def test_real_native_dialog_adaptive_navigation_capture(self):
        for width in (720,650):
            self.w.resize(width,720);self.app.processEvents();self.check_inside(self.w.reviewBtn,self.w)
        items=checked_items(self.report,self.w.data['rows'])
        for theme in (1,2):
            self.w.conf['theme']=theme;self.w.theme();self.w.render();self.app.processEvents()
            dlg=ReviewDialog(self.w,items,[],True,'Zipformer','GigaAM v3',lambda *_:None,self.report['stats'])
            dlg.setAttribute(main.Qt.WA_DontShowOnScreen,True);dlg.show();self.app.processEvents()
            area=dlg.screen().availableGeometry()
            self.assertLessEqual(dlg.width(),area.width());self.assertLessEqual(dlg.height(),area.height())
            for b in (dlg.play,dlg.edit,dlg.ignore,dlg.repeat):self.check_inside(b,dlg)
            self.assertGreater(dlg.list.height(),40)
            dlg.list.setCurrentRow(1);self.assertEqual(dlg.alternate.toPlainText(),self.report['items'][0]['alternate'])
            if os.environ.get('KIWI_REVIEW_CAPTURE'):
                p=Path(os.environ['KIWI_REVIEW_CAPTURE']);p.mkdir(exist_ok=True,parents=True)
                dlg.grab().save(str(p/f'Kiwi-Review-{theme}.png'))
            dlg.reject();dlg.deleteLater();self.app.processEvents()

if __name__=='__main__':unittest.main(verbosity=2)
