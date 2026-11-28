# Methods and Experiments outline

Use the topics below to review the draft. Combine related topics and order them by the study's actual workflow. Use the section names and format requested in the task. Cite the evidence immediately after the supported statement.

| Topic | Training and evaluation | Numerical simulation |
|---|---|---|
| Procedure | Preprocessing, model fitting, checkpoint selection and test evaluation | Model or governing equations, numerical scheme, stopping or convergence criterion |
| Setup | Relevant hardware, runtime, seeds and repeated runs | Solver and runtime, discretization, relevant hardware and stochastic settings if used |
| Parameters | Model, optimization and evaluation settings that affect the result | Physical parameters, initial values, grid or time step and tolerances |
| Inputs | Dataset version, exclusions, split method and subset roles | Initial conditions, boundary conditions, units and input files |
| Comparisons | Baselines, comparison conditions, metrics and aggregation | Analytical or reference solution, mesh refinement or other validation, and error measure |
| Reproducibility and limitations | Version, command, data access, and supported scope | Version, invocation, input files, validation range and any known failure conditions |

For each statement, reopen the source that supports the actual claim. A declared parameter supports what the configuration specifies. A log can support what a specific run recorded. A claim that a check or operation actually occurred needs the relevant implementation or run evidence.

When a missing detail affects the reported result, ask the author a concrete question in a separate paragraph. Example:

**TO-CONFIRM [steps] — Checkpoint selection.** Which checkpoint-selection rule produced the test result? Check the evaluation code and the corresponding run record.
