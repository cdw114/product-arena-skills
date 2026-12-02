import sys
from pathlib import Path
import unittest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"scripts"))
from numeric_context import candidates
from engines import check_excerpt_page, page_text


class NumericContextTest(unittest.TestCase):
    def test_literal_excerpt_and_physical_page_are_checked_independently(self):
        pages=[page_text(p) for p in ["Opening text.","We ﬁnd\na difference.","We find a difference."]]
        evidence={"excerpt":"We find a difference."}
        self.assertEqual(check_excerpt_page(pages,evidence,1),{"status":"wrong_page","submitted_page":1,"matching_pages":[2,3]})
        self.assertEqual(check_excerpt_page(pages,evidence,3)["status"],"matches_page")
        self.assertEqual(check_excerpt_page(pages,{"excerpt":"The study finds a difference."},2)["status"],"excerpt_not_found")
        self.assertEqual(check_excerpt_page(pages,evidence,False)["status"],"invalid_submitted_page")

    def test_retrieves_different_conditions_without_inferring_results(self):
        text=["The big model had an RMSE score of 1.2 under condition A.",
              "Table 4: RMSE scores for condition A and condition B\nmodel\nA\nB\nbig\n1.2\n2.4"]
        result=candidates(text,text[0])
        self.assertEqual(result["RMSE"]["text_windows"][0]["page"],1)
        self.assertEqual(result["RMSE"]["table_windows"][0]["page"],2)
        self.assertIn("1.2\n2.4",result["RMSE"]["table_windows"][0]["excerpt"])
        self.assertNotIn("verdict",result["RMSE"])
        self.assertEqual(candidates(text,"There are two conditions."),{})
        phrase=candidates(["We found a residual error\nrate of 2.5%."],"residual error rate",["residual error rate"])
        self.assertEqual(phrase["residual error rate"]["text_windows"][0]["page"],1)
