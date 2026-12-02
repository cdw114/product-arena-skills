# Case handoff

Copy this file into the case's own `work/` directory when continuity matters. Keep case details, paths, evidence, decisions and run logs outside the shared skill directory. Give each run its own workspace.

| Item | Initial state and fields to update |
| --- | --- |
| Requirements | No case loaded. Record case ID, input directory, requested language and section, contract keys and attachments. Link the task and case control files. |
| Decisions | No case decisions recorded. Record each source conflict, chosen scope or override, its evidence IDs and locators, and any author ruling still needed. |
| Current stage | Before `prepare`. After preparation, use `work/scan_report.md`, `work/evidence.json` and `out/result.json` to record the checkpoint. Update the stage when drafting, auditing or validating resumes. |
| Last verification | None for this case. Record the date, stage, exit code, case result and audit verdict. Link the run summary, log, `out/result.json` and relevant entries in `out/audit.json` or the corresponding manifest. |
| Open issues | Case inputs and contract still need to be read. Replace this with missing records, draft audit blockers and outstanding author questions, each with a source or requested record. |
| Next step | Read the task and case files and run `prepare` in separate work and output directories. On resume, use `execution.stage` and `execution.issues` to pick the next action. After draft or evidence changes, finalize again, then validate. |

The bundled synthetic case provides a pipeline baseline. Its YAML weight decay is `0.01`, and the logged override is `0.1`. See [its sources and expected draft](../../references/worked_example.md). A case's own records establish its progress.
