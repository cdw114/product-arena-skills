import copy
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
from np_build import bind_evidence, locate, normalise_assertion
from np_extract import diagnose_pages
from np_fidelity import claim_differences, numeric_tokens
from np_validate import bound_quote, validate, _words_in


class DifficultEvidenceTests(unittest.TestCase):
    def test_search_preserves_raw_offsets(self):
        for raw, query in [('ﬁrst', 'first'), ('dexametha\u00adsone', 'dexamethasone'),
                           ('supersymme-\ntries', 'supersymmetries'),
                           ('English-to-\nGerman', 'English-to-German')]:
            text = '=== page 2 ===\n' + raw
            evidence = {'quote': query}
            self.assertTrue(bind_evidence(evidence, text, 'A1', 'test', []))
            self.assertEqual(evidence['quote'], raw)
            self.assertTrue(bound_quote(text, evidence))
            self.assertTrue(_words_in(query, raw))
        self.assertFalse(locate('5In writing', 'In writing')[0])
        self.assertFalse(locate('firstly', 'first')[0])

    def test_fragment_order_and_tampering(self):
        text = '=== page 8 ===\nRadiological outcomes were\nFigure 3 caption\n=== page 9 ===\nnot collected.'
        evidence = {'fragments': [{'quote': 'Radiological outcomes were'}, {'quote': 'not collected.'}],
                    'continuation_note': 'Reviewed sentence continuation around Figure 3.'}
        self.assertTrue(bind_evidence(evidence, text, 'A1', 'test', []))
        self.assertTrue(bound_quote(text, evidence))
        assertion = {'id': 'A1', 'claim_type': 'limitation', 'subject': 'Radiological outcomes',
                     'predicate': 'were not', 'object': 'collected', 'confidence': 'high',
                     'text': 'Radiological outcomes were not collected.',
                     'evidence': {**evidence, 'relation': 'direct', 'quote_verbatim': True}}
        self.assertFalse(claim_differences(assertion, text))
        self.assertTrue(all(c['passed'] for c in validate({'assertions': [assertion]}, text)[0]))
        damaged = copy.deepcopy(evidence)
        damaged['fragments'][1]['quote'] = 'collected.'
        self.assertFalse(bound_quote(text, damaged))
        evidence['fragments'].reverse()
        self.assertFalse(bound_quote(text, evidence))

    def trial(self):
        left = '123 (19%) of 659 patients allocated to higher dose corticosteroids'
        right = '75 (12%) of 613 patients allocated to usual care'
        effect = 'rate ratio 1·59 [95% CI 1·20–2·10]; p=0·0012'
        quote = left + ' versus ' + right + ' died within 28 days (' + effect + ').'
        assertion = normalise_assertion({'id': 'A1', 'claim_type': 'result', 'subject': 'higher dose corticosteroids',
            'predicate': 'compared with', 'object': 'usual care', 'text': quote,
            'quote': quote, 'confidence': 'high',
            'result_binding': {'arms': [
                {'label': 'higher dose corticosteroids', 'events': '123', 'total': '659', 'percent': '19', 'evidence': {'quote': left}},
                {'label': 'usual care', 'events': '75', 'total': '613', 'percent': '12', 'evidence': {'quote': right}}],
                'effect': {'measure': 'rate ratio', 'estimate': '1.59', 'level': '95', 'lower': '1.20', 'upper': '2.10', 'p': '0.0012', 'evidence': {'quote': effect}}}})
        return quote, assertion

    def test_trial_preserves_arms_and_interval(self):
        quote, assertion = self.trial()
        self.assertFalse(claim_differences(assertion, quote))
        self.assertEqual(numeric_tokens('1·59 p=0·0012'), {'1.59', '0.0012'})
        swapped = copy.deepcopy(assertion)
        arms = swapped['result_binding']['arms']
        arms[0]['label'], arms[1]['label'] = arms[1]['label'], arms[0]['label']
        self.assertTrue(claim_differences(swapped, quote))
        assertion['result_binding']['effect']['lower'] = '2.10'
        self.assertIn('effect estimate', ' '.join(claim_differences(assertion, quote)))

    def test_dates_units_and_association(self):
        base = {'claim_type': 'method', 'subject': 'mortality', 'confidence': 'high',
                'text': '28 days mortality was measured on May 11, 2022.',
                'evidence': {'quote': '28-day mortality was measured on May 11, 2022.'}}
        self.assertFalse(claim_differences(base, base['evidence']['quote']))
        base.update(text='Treatment may affect mortality.', evidence={'quote': 'Treatment may affect mortality.'})
        self.assertIn('hedged evidence', ' '.join(claim_differences(base, base['evidence']['quote'])))
        base.update(text='Treatment was associated with mortality.', evidence={'quote': 'Treatment was associated with mortality.'})
        self.assertFalse(claim_differences(base, base['evidence']['quote']))
        base['text'] = 'Treatment caused mortality.'
        self.assertIn('association wording', ' '.join(claim_differences(base, base['evidence']['quote'])))

    def test_punctuation_keeps_comparator(self):
        base = {'claim_type': 'method', 'text': 'Error compared to the model values was smaller.',
                'evidence': {'quote': 'Error (compared to the model values) was smaller.'}}
        self.assertFalse(claim_differences(base, base['evidence']['quote']))
        base['text'] = 'Error was smaller.'
        self.assertIn('missing scope', ' '.join(claim_differences(base, base['evidence']['quote'])))

    def test_final_text_cannot_swap_arms(self):
        quote, assertion = self.trial()
        assertion["text"] = quote.replace("123 (19%) of 659", "TMP").replace("75 (12%) of 613", "123 (19%) of 659").replace("TMP", "75 (12%) of 613")
        self.assertIn("trial arm not supported", " ".join(claim_differences(assertion, quote)))

    def test_comparison_cannot_drop_binding(self):
        quote, assertion = self.trial()
        del assertion["result_binding"]
        self.assertIn("needs result_binding", " ".join(claim_differences(assertion, quote)))

    def test_month_year_and_math_product(self):
        quote = "The method was used in May 2022."
        assertion = {"claim_type": "method", "text": quote, "confidence": "high", "evidence": {"quote": quote}}
        self.assertFalse(claim_differences(assertion, quote))
        assertion.update(claim_type="definition", text="The expression x equals 3.7.", evidence={"quote": "The expression x equals 3·7."})
        self.assertIn("mathematical product", " ".join(claim_differences(assertion, assertion["evidence"]["quote"])))

    def test_second_fragment_is_checked_and_counted(self):
        from np_build import coverage
        source = "=== page 8 ===\nOutcomes were\n=== page 9 ===\nnot ... collected."
        evidence = {"fragments": [{"quote": "Outcomes were"}, {"quote": "not ... collected."}],
                    "continuation_note": "Source-text continuation reviewed."}
        self.assertTrue(bind_evidence(evidence, source, "A1", "outcomes", []))
        evidence.update(relation="direct", quote_verbatim=True)
        assertion = {"id": "A1", "text": "Outcomes were not collected.", "claim_type": "limitation",
                     "subject": "Outcomes", "predicate": "were not", "object": "collected", "confidence": "high", "evidence": evidence}
        checks, stats = validate({"assertions": [assertion]}, source)
        self.assertFalse(next(c["passed"] for c in checks if c["id"] == "Q6_no_ellipsis"))
        self.assertEqual(stats["avg_quote_words"], 4)
        self.assertEqual(coverage(source, [assertion])["paragraphs_with_assertion"], 2)

    def test_text_snapshot_rejects_changed_source(self):
        import hashlib
        text = "=== page 1 ===\nOriginal source."
        data = {"unresolved": [{"item": "reading", "reason": "not_reported"}],
                "text_hashes": [hashlib.sha256(text.encode("utf-8")).hexdigest()]}
        checks, _ = validate(data, text)
        self.assertTrue(next(c["passed"] for c in checks if c["id"] == "Q21_source_snapshot"))
        checks, _ = validate(data, text.replace("Original", "Revised"))
        self.assertFalse(next(c["passed"] for c in checks if c["id"] == "Q21_source_snapshot"))

    def test_page_diagnostics_leave_unknown_glyphs_visible(self):
        raw = 'ﬁrst dexametha\u00adsone 41\uf0a0±\uf0a02'
        diagnostics = diagnose_pages({2: raw}, '', 'text')
        self.assertEqual({i['kind'] for i in diagnostics[0]['issues']},
                         {'ligature', 'soft_hyphen', 'private_use'})
        self.assertIn('\uf0a0', raw)


if __name__ == '__main__':
    unittest.main()
