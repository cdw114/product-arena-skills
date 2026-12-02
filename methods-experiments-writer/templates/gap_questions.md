# Author questions

Ask for the missing decision or record. Include the exact file, run, checkpoint or result that would establish the answer.

- Logged override. Identify the input, execution and source location that establish which setting governed the reported result.
- Unexplained disagreement. “These two records name different inputs for the reported run. Which input revision appears in its manifest?”
- Missing implementation. “Which checkpoint-selection rule produced the test result? Check the evaluation code and run record.”

For an author question to appear in both the draft and the exported question list, add a separate paragraph with the coverage key:

**TO-CONFIRM [steps] — Checkpoint selection.** Which checkpoint-selection rule produced the test result? Check the evaluation code and run record.

Use one of `steps`, `setup`, `params`, `datasets`, `baselines`, `repro`, or `limitations`. Keep the question scoped to a decision the author can answer.
