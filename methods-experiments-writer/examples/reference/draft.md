<!-- Synthetic fixture for the writing pipeline. No experiment was conducted. -->

# Methods and Experiments

## Model and dataset

The configuration specifies a GINEConv model [E0025] for scalar regression on PolymerSplit [E0018], release v1.2 [E0003]. We used the scaffold split described in the dataset notes [E0001]. The log records 10000 structures [E0042]: 8000 for training [E0048], 1000 for validation [E0049], and 1000 for testing [E0050]. The split seed was 7 [E0043] and the run seed was 42 [E0040].

## Training and evaluation

The training configuration specifies AdamW [E0010], a learning rate of 0.0003 [E0011], and a batch size of 64 [E0012]. It lists a schedule of 120 epochs [E0013], gradient accumulation of 2 steps [E0016], and bf16 precision [E0017]. The run log records an NVIDIA A100 [E0035] and the software environment as Python 3.10.13 [E0032], PyTorch 2.1.2 [E0031], CUDA 12.1 [E0033], and cuDNN 8.9.2 [E0034].

| Parameter | Value | Unit | Source |
|---|---|---|---|
| Weight decay | 0.01 | 1 | Configuration [E0014] |
| Weight decay | 0.1 | 1 | Logged run, command-line override [E0045] |

The configuration sets weight decay to 0.01 [E0014]. The captured run used weight decay of 0.1 [E0045] after applying the command-line override recorded in the log [E0045]. The run record establishes the setting for that execution.

The experiment notes describe retraining the baseline from the original paper with the same accelerator class and training schedule [E0005]. The evaluation reports the mean and standard deviation of test-set MAE across 3 repeats [E0002].

## Author draft notes

**TO-CONFIRM [steps] — Checkpoint selection.** Which rule selected the checkpoint used for test evaluation? Check the training and evaluation implementations associated with `materials/train-log.txt`.

**TO-CONFIRM [repro] — Code, command and data access.** Identify the revision with the complete training loop, the exact invocation for the reported run, and how readers obtain the dataset. Compare the entry point `materials/train.py` with the run record and the dataset notes in `materials/README.md`.

**TO-CONFIRM [limitations] — Evaluated scope.** Which evaluation records establish the scope of the reported comparison? Confirm any known out-of-scope conditions using the split and evaluation notes in `materials/README.md` and the associated result tables.
