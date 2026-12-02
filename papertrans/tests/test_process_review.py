import unittest
from papertrans import review


class ProcessReviewTests(unittest.TestCase):
    def test_source_side_focus_and_evidence_based_review(self):
        source="New recipes are proposed by an algorithm that identifies promising reaction pathways."
        target="算法识别有潜力的反应路径，据此提出新配方。"
        seg={"id":"S01","page":2,"role":"body","text":source}
        focus=review.source_checks(seg)
        self.assertIn("process_linkage",focus[0]["checks"])
        candidate=review.candidates(seg,target,target)
        self.assertEqual(focus,candidate["sentences"])
        response={"verdict":"ok","revision":candidate["revision"]}
        self.assertEqual(review.diagnose(candidate,response),"missing_review_fields")
        response.update(source_sentence=source,target_sentence=target,reason="先识别路径，再据此推荐配方。")
        self.assertIsNone(review.diagnose(candidate,response))
        response["source_sentence"]="New recipes"
        self.assertEqual(review.diagnose(candidate,response),"missing_process_linkage_evidence")

    def test_unrelated_sentence_does_not_require_linkage_review(self):
        self.assertEqual(review.source_checks({"role":"body","text":"A fresh sample was collected."}),[])
