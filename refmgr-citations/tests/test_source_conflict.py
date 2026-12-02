import copy
from pathlib import Path
import sys
import unittest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"scripts"))
import engines


class SourceConflictTest(unittest.TestCase):
    def test_only_comparable_distinct_readings_form_a_conflict(self):
        source={"source":"same-edition"}
        x={"source":"same-edition","purpose":"quotation","readings":[
            dict(context="model Q, set S, accuracy %",value="41.0",locator="p.3 text",excerpt="41.0 percent"),
            dict(context="model Q, set S, accuracy %",value="41.8",locator="p.3 table, Q row/S column",excerpt="Q 41.8"),
        ]}
        self.assertEqual(engines.assess_source_conflict(x,source)["status"],"unresolved")
        for change in (dict(value="41",excerpt="Q 41"),dict(context="different dataset"),dict(locator="p.3 text"),
                       dict(source="other edition"),dict(excerpt="Q 141.8")):
            modified=copy.deepcopy(x)
            modified["readings"][1].update(change)
            self.assertEqual(engines.assess_source_conflict(modified,source)["status"],"incomplete")
