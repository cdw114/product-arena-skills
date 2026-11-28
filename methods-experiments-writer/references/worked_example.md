# Worked example

The bundled PolymerSplit inputs are a synthetic example. The reference draft follows the research story from model and dataset through training and evaluation. Run `python3 scripts/selftest.py` to regenerate the evidence and reports.

- The config gives weight decay as `0.01`. The run log records `0.1` and names the command-line override. The reference draft cites the config and log separately. The author question asks which run produced the reported result. A linked run log would answer that question.
- The entry point is a stub that parses options and sets seeds. Inspect it before claiming that configuration validation happens, that a model is trained, or that checkpoints are selected. The reference draft asks how the checkpoint was selected and where to find the complete implementation.
- The dataset notes say the test metric is averaged over repeats and reported with a standard deviation. The reference draft reports that protocol. A threshold for significance or equivalence would require a separate source.
- The audit checks numerical citations and leaves the incomplete methods visible in the coverage report. The author notes become questions in `open_questions.md`. The output contract fields can all be delivered while some research details still need author confirmation.
