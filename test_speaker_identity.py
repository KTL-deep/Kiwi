"""Russian naming tests; no model, cloud, mic or real people/meetings."""
from copy import deepcopy
import random
import unittest

from speaker_identity import analyze, apply_automatic, _cross_overlap


def fixture(turns):
    rows=[];timing=[]
    for start,end,speaker,text,channel,overlap in turns:
        rows.append([start,speaker,text])
        timing.append(dict(start=start,end=end,speaker=speaker,text=text,
                           channel=channel,overlap=overlap,extra="Retain"))
    return rows,timing


class SpeakerIdentityTests(unittest.TestCase):
    def make(self,*turns,known_names=(),allow_auto=True):
        rows,timing=fixture(turns)
        report=analyze(rows,timing,known_names,allow_auto=allow_auto)
        return rows,timing,report

    def test_explicit_introduction_assigns_only_generic_app_and_keeps_source(self):
        rows,timing,report=self.make(
            (0,2,"Спикер 1","Добрый день, меня зовут Роман, я инженер.","app",False),
            (3,5,"Вы","Очень приятно.","mic",False),
            (6,7,"Спикер 1","Проверить срок.","app",False),
            (8,10,"Спикер 2","Я Ольга.","app",False),
            (11,13,"Мария","Меня зовут Мария.","app",False))
        before=deepcopy((rows,timing))
        self.assertEqual([(i["speaker"],i["name"],i["status"]) for i in report["items"]],
                         [("Спикер 1","Роман","automatic"),("Спикер 2","Ольга","automatic")])
        new,meta,applied=apply_automatic(rows,timing,report)
        self.assertEqual((rows,timing),before)
        self.assertEqual([r[1] for r in new],["Роман","Вы","Роман","Ольга","Мария"])
        self.assertEqual([r[2] for r in new],[r[2] for r in rows])
        self.assertEqual(applied[0]["evidence"][0]["quote"],rows[0][2])
        self.assertEqual(applied[0]["evidence"][0]["start"],0)
        self.assertEqual(applied[0]["target_row_index"],0)
        for i,t in enumerate(meta):
            self.assertEqual(t,dict(timing[i],speaker=new[i][1]))

    def test_case_and_recognized_spelling_not_invented(self):
        rows,timing,r=self.make((0,2,"Спикер 1","меня зовут петр я работаю","app",False))
        self.assertEqual(r["items"][0]["name"],"Петр")
        self.assertEqual(r["items"][0]["status"],"automatic")

    def test_address_reply_suggestion_targets_responder_never_addresser(self):
        rows,timing,r=self.make((0,2,"Спикер 1","Роман, подтверди срок.","app",False),
                                (2.4,4,"Спикер 2","Да, проверю.","app",False))
        self.assertEqual(len(r["items"]),1)
        item=r["items"][0]
        self.assertEqual((item["speaker"],item["name"],item["status"]),("Спикер 2","Роман","suggestion"))
        self.assertEqual(item["target_row_index"],1)
        self.assertEqual([e["kind"] for e in item["evidence"]],["direct-address","reply"])
        self.assertEqual(apply_automatic(rows,timing,r),(rows,timing,[]))

    def test_suggestion_from_question_or_unpunctuated_imperative(self):
        for phrase in ("Роман, когда срок?","Роман скажите срок"):
            with self.subTest(phrase=phrase):
                _,_,r=self.make((0,2,"Вы",phrase,"mic",False),
                                (2.5,4,"Спикер 1","У нас срок до вторника.","app",False))
                self.assertEqual(len(r["items"]),1)
                self.assertEqual(r["items"][0]["status"],"suggestion")

    def test_third_person_and_inflection_no_assignments(self):
        for text in ("Роман говорил Олегу о спецификации.","Я Роману передал материалы.",
                     "Меня зовут роман читать","Меня зовут не Роман.","Я роман прочитал.",
                     "Роман как говорил Олегу","Олегом это не утверждено.",
                     "Скажите Роману, что смета готова.","Это Роман объяснил всем.",
                     "Он сказал: меня зовут Роман","«Меня зовут Роман» — цитата."):
            with self.subTest(text=text):
                _,_,r=self.make((0,2,"Спикер 1",text,"app",False),
                                (2.5,4,"Спикер 2","Да, согласовано.","app",False))
                self.assertEqual(r["items"],[])

    def test_attribution_is_review_only(self):
        for phrase in ("Это Роман.","Роман на связи."):
            with self.subTest(phrase=phrase):
                _,_,r=self.make((0,2,"Спикер 1",phrase,"app",False))
                self.assertEqual(r["items"][0]["status"],"suggestion")

    def test_history_unknown_name_is_only_suggestion(self):
        _,_,r=self.make((0,2,"Спикер 1","Меня зовут Аделина.","app",False),known_names=["Аделина"])
        self.assertEqual(r["items"][0]["status"],"suggestion")
        _,_,r=self.make((0,2,"Спикер 1","Меня зовут Аделина.","app",False))
        self.assertEqual(r["items"],[])

    def test_overlap_self_review_and_conflicting_isolation(self):
        rows,timing,r=self.make((0,3,"Спикер 1","Меня зовут Роман.","app",True))
        self.assertEqual(r["items"][0]["status"],"suggestion")
        self.assertEqual(apply_automatic(rows,timing,r),(rows,timing,[]))
        _,_,r=self.make((0,3,"Спикер 1","Меня зовут Роман.","app",False),
                        (1,2,"Вы","Одновременная фраза.","mic",False))
        self.assertEqual(r["items"][0]["status"],"suggestion")
        _,_,r=self.make((0,3,"Спикер 1","Меня зовут Роман.","app",False),
                        (4,7,"Спикер 1","Меня зовут Олег.","app",True))
        self.assertEqual({i["status"] for i in r["items"]},{"conflict"})

    def test_ambiguous_adjacent_responder_overlap_or_long_gap_not_suggested(self):
        for start,overlap in ((1.5,False),(3,True),(12,False)):
            with self.subTest(start=start,overlap=overlap):
                _,_,r=self.make((0,2,"Спикер 1","Роман, подтверди срок.","app",False),
                                (start,start+1,"Спикер 2","Да, проверю.","app",overlap))
                self.assertEqual(r["items"],[])
        _,_,r=self.make((0,2,"Спикер 1","Роман, подтверди срок.","app",False),
                        (2.5,4,"Спикер 3","Сторонняя тема.","app",False),
                        (4.5,6,"Спикер 2","Да, проверю.","app",False))
        self.assertEqual(r["items"],[])

    def test_multiple_claims_same_row_and_corrections_never_auto(self):
        _,_,r=self.make((0,4,"Спикер 1","Меня зовут Роман. Меня зовут Олег.","app",False))
        self.assertEqual({i["status"] for i in r["items"]},{"conflict"})
        for phrase in ("Меня зовут Роман, точнее Олег.","Меня зовут Роман?","Меня зовут Роман, сказал Олег."):
            _,_,r=self.make((0,4,"Спикер 1",phrase,"app",False))
            self.assertNotIn("automatic",[i["status"] for i in r["items"]])

    def test_duplicate_existing_names_and_mic_label_never_auto(self):
        _,_,r=self.make((0,2,"Спикер 1","Я Роман.","app",False),
                        (3,5,"Спикер 2","Меня зовут Роман.","app",False))
        self.assertEqual({i["status"] for i in r["items"]},{"conflict"})
        _,_,r=self.make((0,2,"Спикер 1","Я Роман.","app",False),
                        (3,5,"Роман Петров","Проверить.","app",False))
        self.assertEqual(r["items"][0]["status"],"conflict")
        _,_,r=self.make((0,2,"Вы","Меня зовут Роман.","mic",False))
        self.assertEqual(r["items"],[])
        _,_,r=self.make((0,2,"Спикер 1","Я Роман.","app",False),
                        (3,5,"Спикер 1","Слова.","mic",False))
        self.assertEqual(r["items"][0]["status"],"conflict")

    def test_existing_processed_record_only_suggestion_and_no_auto_apply(self):
        rows,timing,r=self.make((0,2,"Спикер 1","Меня зовут Роман.","app",False),allow_auto=False)
        self.assertEqual(r["items"][0]["status"],"suggestion")
        with self.assertRaises(ValueError):
            apply_automatic(rows,timing,r)

    def test_stale_bad_aligned_and_forged_report_rejected(self):
        rows,timing,r=self.make((0,2,"Спикер 1","Меня зовут Роман.","app",False))
        corrupted=deepcopy(r);corrupted["items"][0]["name"]="Олег"
        with self.assertRaises(ValueError):
            apply_automatic(rows,timing,corrupted)
        changed=deepcopy(rows);changed[0][2]="Подмена."
        with self.assertRaises(ValueError):
            apply_automatic(changed,timing,r)
        self.assertEqual(analyze(rows,[])["items"],[])
        bad=deepcopy(timing);bad[0]["overlap"]="false"
        self.assertIsNone(analyze(rows,bad)["source_signature"])

    def test_cross_overlap_sweep_matches_pairwise_reference(self):
        rng=random.Random(9217)
        aligned=[]
        for i in range(300):
            a=rng.randrange(1000)/20
            b=a+rng.randrange(100)/20
            aligned.append(dict(start=a,end=b,row_index=i,speaker=str(rng.randrange(9)),channel=rng.choice(("app","mic"))))
        expected=set()
        for a in aligned:
            if any(a["row_index"]!=b["row_index"] and (a["speaker"],a["channel"])!=(b["speaker"],b["channel"])
                   and min(a["end"],b["end"])-max(a["start"],b["start"])>0.15 for b in aligned):
                expected.add(a["row_index"])
        self.assertEqual(_cross_overlap(aligned),expected)
