"""Small counterexamples for inference, group adjustment, answer evidence and array bounds."""
import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from io_contract import validate_contract_schema
from run_analysis import _requested_models, _run_ols, run_pipeline, sp_stats
from verify_replay import _verify_model


class ScientificChecks(unittest.TestCase):
    def test_nested_array_limit(self):
        schema = {"type":"object", "additionalProperties":False, "properties":{
            "brief":{"type":"object", "additionalProperties":False, "required":["models"],
                     "properties":{"models":{"type":"array","maxItems":1}}}}}
        self.assertFalse(validate_contract_schema({"brief":{"models":[1]}}, schema))
        self.assertIn("maxItems", str(validate_contract_schema({"brief":{"models":[1,2]}}, schema)))

    def test_missing_evidence(self):
        with tempfile.TemporaryDirectory() as tmp:
            d=Path(tmp)
            (d/"in").mkdir()
            (d/"in/data.csv").write_text("value\n1\n2\n3\n",encoding="utf8")
            (d/"spec.json").write_text(json.dumps({"analysis":{"questions":{"Q2":["/regressions/0/r2"]}}}),encoding="utf8")
            result=run_pipeline(d/"in",d/"work",d/"out",spec_path=d/"spec.json")
            self.assertFalse(result["delivery_ready"])
            self.assertIn("Q2",str(result["review"]["analysis_failures"]))

    @unittest.skipIf(sp_stats is None,"requires scientific dependencies")
    def test_units_leverage_and_independent_check(self):
        def fit(factor):
            data=[{"nums":{"dose":x,"y":v*factor},"_raw_row_idx":i+1}
                  for i,(x,v) in enumerate(zip([1,2,3,4,5,6,7,8,80],[4,7,6,5,4,5,7,6,25]))]
            model=_run_ols(data,"y",["dose"])
            return model,{r["_raw_row_idx"]:r["nums"] for r in data}
        reg,raw=fit(1.)
        scaled,_=fit(1.e-9)
        self.assertAlmostEqual(reg["terms"][1]["p_hc3"],0.105231544069,places=9)
        for key in ["f_stat","p_value","max_cooks_d"]:
            self.assertAlmostEqual(scaled[key]/reg[key],1.,places=8)
        _verify_model(reg,raw)
        reg["terms"][1]["se_hc3"] *= .9
        with self.assertRaisesRegex(ValueError,"HC3"):
            _verify_model(reg,raw)
        for xs in [[0,0,0,0,0,1],list(range(6))]:
            rows=[{"nums":{"x":x,"y":i},"_raw_row_idx":i+1} for i,x in enumerate(xs)]
            self.assertIsNone(_run_ols(rows,"y",["x"]))

    @unittest.skipIf(sp_stats is None,"requires scientific dependencies")
    def test_adjusted_models_share_rows_and_evidence(self):
        request = "Check OLS predictors of signal. Compare marker before and after adjustment for batch, controlling for temperature."
        model = _requested_models(request, ["irrelevant","marker","temperature","signal"], ["batch"])
        self.assertEqual(model, [{"target":"signal","features":["marker","temperature"]}])
        with tempfile.TemporaryDirectory() as tmp:
            d=Path(tmp)
            (d/"in").mkdir()
            rows=["batch,marker,signal"]+[f"{g},{i+offset},{offset+v}" for g,offset in [("A",0),("B",10)]
                                          for i,v in enumerate([1,3,2,2,3,1])]+[",90,900"]
            (d/"in/data.csv").write_text("\n".join(rows)+"\n",encoding="utf8")
            (d/"in/task.md").write_text("Fit OLS predicting signal from marker. Compare before and after adjustment for batch.",encoding="utf8")
            def run(analysis):
                (d/"spec.json").write_text(json.dumps({"analysis":analysis,"visual":{"disable_matplotlib":True}}),encoding="utf8")
                return run_pipeline(d/"in",d/"work",d/"out",spec_path=d/"spec.json")
            result=run({"questions":{"Q1":["/regressions/1/r2","/within_groups/0/within_r"]}})
            self.assertTrue(result["delivery_ready"])
            self.assertEqual([m["n"] for m in result["review"]["ols"]],[12,12])
            corr=result["review"]["within_groups"][0]
            self.assertGreater(corr["pooled_r"],.85)
            self.assertAlmostEqual(corr["within_r"],0.)
            spec={"target":"signal","features":["marker"]}
            self.assertFalse(run({"regressions":[spec]})["delivery_ready"])
            self.assertTrue(run({"regressions":[dict(spec,adjust_for="batch")]})["delivery_ready"])
