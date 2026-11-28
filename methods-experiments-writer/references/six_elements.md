# Coverage review

Review the study under the six topics in [the outline](../templates/section_outline.md). Reproducibility and limitations are shown as separate report rows so they can be checked independently.

- Procedure. Verify the sequence, decision rules and reported outputs against the code, protocol or run record. In simulation, include the numerical scheme and the stopping or convergence criterion.
- Setup. Include hardware, software, versions and design settings that affect the reported result. Include seeds and repeated runs when they apply to the design.
- Parameters. Record values, units and scope, especially settings that alter the main output. Use a table when it makes comparisons easier.
- Inputs. For dataset studies, identify the version and explain filtering, selection and any splits. For simulations, give the initial and boundary conditions and identify the input files.
- Comparisons. State the baseline or validation reference and the metric. Describe the conditions needed to interpret the comparison, including how runs were aggregated when relevant.
- Reproducibility and limitations. Pin the available code or solver version, command and inputs. State the scope supported by the materials and identify important unverified conditions.

The automated report uses Chinese and English patterns. Read each result alongside the source. A `TO-CONFIRM` note names what remains open. Use the task or case metadata to identify numerical simulation and review any additional applicability choices in context.
