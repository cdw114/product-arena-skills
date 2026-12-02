# Paper structured notes operator guide

- **First use.** Follow [SKILL.md](SKILL.md). Keep each paper's inputs, work, and output in its own run directory. Start with `prepare`, then fill the generated draft template using the [draft schema](references/notes_draft_schema.md).
- **Maintenance or resumption.** Copy the [handoff template](docs/state/HANDOFF.md) into the current run directory as needed. Use the retained question manifest, skeleton, draft, and prior validation to determine where to resume. For extractor and evidence issues, see [troubleshooting](references/troubleshooting.md).
- **Acceptance.** Follow the [verification guide](docs/verification.md) to replay validation and audit for the case and retain the outputs in a fresh evidence directory. Recheck the paper as required by [SKILL.md](SKILL.md). The optional replay and handoff are operator tools. The normal entry point remains [run.py](scripts/run.py).
