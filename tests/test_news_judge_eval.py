"""Synthetic controls; never import an answer key, network client or model in these tests."""
import unittest
import json
from tests.news_judge_eval import grade_answer, sample, score


class JudgeEvalTests(unittest.TestCase):
    def setUp(self):
        docs = [dict(source_id=str(i),source_info=f"Item {i}. End.",task_type="Summary") for i in range(36)]
        answers = [dict(source_id=d["source_id"],id=f"{d['source_id']}/{j}",quality="good",split="test",
                        labels=[dict(text="bad",start=0,end=3)] if j%2 else [],
                        response=("bad" if j%2 else "yes")+f". Report {j}.") for d in docs for j in range(4)]
        self.inputs,self.key = sample(docs,answers,"fixed")
        self.pred = {k:{x:([dict(quote="bad",reason="Control")] if "bad" in row[x] else []) for x in "AB"}
                     for k,row in self.inputs.items()}

    def test_blind_inputs_and_disjoint_base_events(self):
        self.assertEqual(len(self.inputs),40)
        self.assertEqual(len(set(q["source"] for q in self.key.values())),30)
        self.assertTrue(all(set(row)=={"article","A","B"} for row in self.inputs.values()))
        self.assertNotIn("labels",json.dumps(self.inputs))
        result = score(self.inputs,self.key,self.pred)
        self.assertTrue(result["passed"])
        self.assertEqual(result["errors"]["wrong"],30)
        self.assertEqual(result["errors"]["clean"],30)

    def test_absence_is_not_silence_or_a_free_retry(self):
        one = next(k for k,v in self.key.items() if v["kind"]=="layout")
        self.pred[one]=None
        rows=score(self.inputs,self.key,self.pred)
        self.assertFalse(rows["passed"])
        self.assertEqual(rows["counts"]["layout"],3)
        del self.pred[one]
        with self.assertRaises(ValueError):
            score(self.inputs,self.key,self.pred)

    def test_out_of_contract_answers_cannot_earn_credit(self):
        one = next(k for k,v in self.key.items() if v["kind"]=="layout")
        self.pred[one]["other"] = []
        rows = score(self.inputs,self.key,self.pred)
        self.assertEqual(rows["errors"]["invalid_pairs"],1)
        self.assertFalse(rows["passed"])
        with self.assertRaises(ValueError):
            grade_answer("Sales rose.",[[6,10]],[dict(quote="rose",reason="wrong",other="ignored")])

    def test_invariant_but_useless_judge_fails(self):
        for k in self.pred:
            self.pred[k]={"A":[],"B":[]}
        rows=score(self.inputs,self.key,self.pred)
        self.assertFalse(rows["passed"])
        self.assertEqual(rows["counts"]["mixed"],0)
        self.assertEqual(rows["errors"]["miss"],30)
        self.assertEqual(rows["counts"]["reverse"],6)

    def test_wrong_location_and_wholesale_quotes_get_no_credit(self):
        text="Sales rose 8% last year. "+("More information. "*10)
        def grade(fragment):
            return grade_answer(text,[[11,13]],[dict(quote=fragment,reason="unsupported")])
        self.assertTrue(grade("rose 8%")["correct"])
        self.assertFalse(grade("last year")["correct"])
        self.assertFalse(grade(text)["correct"])
        with self.assertRaises(ValueError):
            grade("never present")

    def test_order_artifact_fails_even_if_main_scores_pass(self):
        for k,v in self.key.items():
            if v["kind"]=="reverse":
                self.pred[k]=None
        rows=score(self.inputs,self.key,self.pred)
        self.assertEqual(rows["counts"]["mixed"],24)
        self.assertFalse(rows["passed"])

    def test_threshold_cannot_be_rescued_by_repeat_credit(self):
        repeated = {row["parent"] for row in self.key.values()}
        mixed = [i for i,row in self.key.items() if i not in repeated and row["kind"]=="mixed"]
        for n,k in enumerate(mixed[:5],1):
            self.pred[k] = {"A":[],"B":[]}
            result=score(self.inputs,self.key,self.pred)
            self.assertEqual(result["counts"]["mixed"],24-n)
            self.assertEqual(result["passed"],n<=4)

    def test_same_source_cannot_leak_repeated_labels_across_primary_cases(self):
        ids = set()
        for k,row in self.key.items():
            if row["parent"]:
                self.assertEqual(row["source"],self.key[row["parent"]]["source"])
            else:
                self.assertNotIn(row["source"],ids)
                ids.add(row["source"])

    def test_no_credit_for_vague_or_ambiguous_criticism(self):
        with self.assertRaises(ValueError):
            grade_answer("Sales rose. Costs rose.",[[18,22]],[dict(quote="rose",reason="unclear")])
        with self.assertRaises(ValueError):
            grade_answer("Sales rose.",[[6,10]],[dict(quote="rose",reason="")])
        self.assertFalse(grade_answer("Sales rose.",[[6,10]],[])["correct"])
