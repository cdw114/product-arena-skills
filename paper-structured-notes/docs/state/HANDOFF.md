# Paper structured notes handoff

Copy this template to `HANDOFF.md` in the paper's own run directory when recording a handoff. Keep paper data, notes, verification logs, and this run's updates there.

| Field | Starting state for a new run | Run update |
| --- | --- | --- |
| Requirements | Standard deliverables are `result.json`, `notes.md`, and `validation.json`. The case governs requested language, exact question IDs, and custom output fields. | Record the case ID, paper and supplement paths, required questions or manifest path, and deliverables. |
| Decisions | `prepare` generates `notes_draft.template.json` and `questions.json` under the supplied work path. The skill's `SKILL.md` defines the source-alignment and status rules. | Record the primary source choice, extraction backend, any OCR use, and interpretation decisions with source anchors. |
| Current phase | A blank run starts before preparation. | Record the current phase and what has been completed. |
| Last verification and evidence | A blank run has no case validation. The skill's `docs/verification.md` explains how to write fresh logs and artifacts using the retained draft and skeleton. | Record the command, exit codes, validation status, evidence path, and any visual checks completed. |
| Open issues | Confirm the primary source and exact question manifest at intake. | List missing source material, evidence gaps, unreviewed formulas or tables, and any failed contract checks. |
| Next step | Run `prepare` with case-specific paths and review the case summary with the source. | Give the next command or source review and the corresponding file path. |
