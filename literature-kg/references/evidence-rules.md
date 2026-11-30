# Evidence and alignment

## Evidence

Use an excerpt that supports the specific claim. A sentence mentioning two materials supports their presence but cannot establish that one outperforms the other. A review reporting a result supports the attributed report. Keep the original authors' measurement separate from the paper that cites it. Preserve conditions and negation in the excerpt.

The paragraph store uses `(source_id, paragraph_id)` as the lookup key. Check the paper's identifier or manifest before treating alternate formats as different sources. When an excerpt contains a flattened formula, cite the stored text. Use an alternate JATS copy (`WORK/jats-verification/`) to check it, and record any uncertainty in `WORK/uncertainties.json`.

## Review each candidate pair

`align_candidates.py` surfaces cross-paper pairs using `exact_alias`, `acronym_match`, `containment`, `jaccard`, `same_type_token`, and `cross_type_exact`, together with each node's definition, first quote, and `reports_value` entries. Already-decided pairs (`merge` or `keep_separate`) are skipped by default on incremental runs (pass `--include-decided` to re-inspect them; new nodes paired against existing nodes are still surfaced). You may also add manual pairs directly to `alignment.json` when two concepts warrant an explicit `keep_separate` audit (e.g., distinct mechanisms or model-vs-class pairs) even if `align_candidates.py` did not surface them. Evaluate each pair with T1–T4:

1. **Identity (`T1`).** Look for a defining citation, version, name, acronym expansion, or sample that identifies the same real-world object. A matching acronym alone is weak evidence. Reconcile `cross_type_exact` mismatches before merging.
2. **Conditions (`T2`).** Keep comparison conditions and sample populations with their observations. If the conditions define the entity itself, as with study-specific cohorts, preserve separate nodes.
3. **Definition (`T3`).** Use both papers' evidence to distinguish an object from a family, a method from its implementation, or a dataset from a subset.
4. **Values (`T4`).** Preserve both paper-local observations. `conflicting_values()` compares `(metric, unit, conditions)` tuples after normalizing trailing zeros (`90` == `90.0`) and casing, so distinct metrics (e.g., `test error` vs `accuracy`) or conditions do not trigger false conflicts. Add a contradiction only when comparable results genuinely disagree. Document the gap in comparability when units or conditions differ. Record within-paper inconsistencies or preprint revision notes in `WORK/uncertainties.json`.

Record `merge` with a nonempty `merge_basis` and the evidence from both papers (optionally pass `"canonical_name": "..."` on a merge pair to rename the surviving node and move its previous name into `aliases`). If comparable measurements disagree and the entity identity is still established, add a `conflict` explanation before using `--allow-conflict`. Record `keep_separate` or `uncertain` with a `reason`. A relation between kept-separate nodes requires an explicit `relation` (`related_to`, `instance_of`, `contradicts`, `compared_with`, `extends`, or `outperforms`) and a verified `relation_evidence` array (pass `--para-dir WORK/paragraphs` to `apply_alignment.py` to enforce verbatim checks). `apply_alignment.py` preserves prior `alignment_summary` audit records across incremental updates and upgrades `cited` (`As reported by ...`) definitions when merged with primary `author` evidence. Preserve the original IDs and decisions in the audit data.
# PDF and numeric extraction

`inspect_inputs.py` accepts PDF through installed `pdftotext` or `pypdf`. It preserves all extracted lines, including lone capital letters, H/D rows and numeric-only rows. Page text, isotope-row candidates, table labels and missing numeric lines are saved in `WORK/pdf-extraction/*/coverage.json`. This checks extraction-to-store preservation. Check the PDF image for column order, row assignments, detached figure labels and missing text. Record uncertainties and keep partial when a required value cannot be resolved.

Keep exact source quotes. Unicode minus is accepted in values. Store complete ranges such as `80-90` with `%` in unit, and complete mean±error expressions. Numeric grounding requires each pair to occur as one expression in a quote, preserving order and relation. Two measurements under separate conditions cannot establish a range. Unreadable expressions stay unresolved, with their page and table recorded.

