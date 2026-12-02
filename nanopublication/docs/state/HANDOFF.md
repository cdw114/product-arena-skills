# Nanopublication handoff

This file holds the shared baseline and a copyable template. For each run, create a separate case work directory and keep the filled handoff, user inputs, drafts, outputs and logs there. For a batch, use one directory per case.

## Baseline

- **Requirements.** Produce atomic claims with verbatim evidence and reproducible source locators. Cover the supplied questions and conform to the requested output contract. Preserve missing or unverified evidence in the bundle.
- **Decisions.** Preserve the original extraction for offsets. Use stable assertion IDs. Keep missing evidence explicit and use `partial` while required work remains. JSON is sufficient for the bundled sample.
- **Current stage and last verification.** Ready for a supplied case. On 2026-12-01 the bundled synthetic passage passed extraction, preflight, finalisation and separate validation. Recreate the command log and evidence using the [sample procedure](../../references/minimal-example.md).
- **Open issues.** No user case is attached to this baseline. The sample covers plain text and JSON. PDF layout, OCR, source-specific fidelity, and optional RDF export require verification when applicable.
- **Next step.** Record the requested coverage and contract in the case directory, extract the source, and inspect extraction diagnostics before drafting assertions.

## Case record template

Copy these prompts into the case work directory and fill them when handing off or resuming.

| Field | Fill in for this case |
| --- | --- |
| Requirements | Case ID, source paths or identifiers, requested pages and questions, expected contract and bundle location |
| Decisions | Physical page scope, OCR and layout decisions, important stable assertion IDs, and decisions about uncertain evidence |
| Current stage and last verification | Stage and bundle status, logged command and exit status, evidence paths, last verified claim or question |
| Open issues | Unread pages, unresolved questions or evidence, failed checks and what is needed to resolve them |
| Next step | Concrete next action, relevant input paths and intended output path |

Before resuming, compare the existing extraction metadata and source with the task descriptor. If source or scope changed, rebuild the extraction and revalidate affected locators. Use a fresh finalisation log for the next attempt.
