# Literature KG handoff

This checked-in template describes the skill's starting state. Actual project decisions, interruptions, and evidence belong in the operator's per-run WORK directory. If useful, copy this file to WORK/HANDOFF.md and fill it in there. Start each independent run with fresh WORK and OUTPUT directories outside the skill tree.

| Field | Baseline and what to record |
|---|---|
| Requirements | Use the supplied corpus as the evidence boundary. Preserve question IDs and wording, anchor graph elements in verbatim source passages, and honor the requested result contract. Record the active case, input location, requested paths/observations, and expected output files. |
| Decisions | Preserve source identities and paper-local measurements. Record the extraction engine, source identifiers, acceptance criteria, and any reviewed alignment decisions with their basis. The single-paper workflow can use the draft graph directly. |
| Current stage | Ready to inventory a new corpus. Record the last completed stage, WORK and OUTPUT paths, and the next command. Point to the latest usable draft, alignment, query spec, or partial result as applicable. |
| Last validation and evidence | The bundled baseline is the three-case [synthetic benchmark](../../references/benchmark.md). The expected skill-side results are zero validator errors and self-loops, plus full quote, value, and alignment scores on all three cases. Record your own command, exit status, log and report paths, and the corpus validation summary when available. |
| Open issues | Initially pending the actual corpus, task scope, extraction coverage, and question requirements. Track unresolved passages, table cell assignments, alignment ambiguities, and unanswered questions in WORK. |
| Next step | Run inventory and save an early partial result under the run's OUTPUT directory. On recovery, compare the inventory and extraction settings against the current inputs before reusing paragraph or graph files. Continue from the recorded checkpoint, replay queries after graph changes, and revalidate the result. |
