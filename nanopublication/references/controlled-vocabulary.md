# Controlled vocabulary — nanopub-skill/1.0

Every enum field must use exactly one value from this file. Unknown values fail `Q14_enums`.

## claim_type

| Value | Use for |
|---|---|
| `observation` | Something measured or seen (spectra, counts, images) |
| `definition` | A term or quantity defined by the authors |
| `method` | Procedure, material, instrument, parameter choice |
| `result` | A measured or computed outcome compared to nothing or to a comparator |
| `interpretation` | Authors' explanation of a result (mechanism, reason) |
| `limitation` | Stated weakness or caveat |
| `hypothesis` | Proposed explanation not tested here |
| `question` | Open question posed by the authors |
| `other` | None of the above (say why in `confidence_reason`) |

## narrative_role

`background`, `gap`, `objective`, `method`, `result`, `conclusion`, `limitation`, `future_work`, `other`

When a claim interprets a result, use `claim_type: interpretation`. Assign its actual role in the argument to `narrative_role`, such as `conclusion`, or omit that optional field.

## evidence.relation

| Value | Meaning |
|---|---|
| `direct` | S-P-O, numbers, units and conditions each appear in the quote |
| `inferred` | Needs reasoning steps using only source facts + arithmetic/logic; `inference_chain` required |
| `not_reported` | Source does not say it; listed in `unresolved` |

## predicate (relation between claims)

| Value | Direction convention | Example |
|---|---|---|
| `supports` | subject is evidence for object | A3 (dose-response) supports A1 (efficacy) |
| `contradicts` | subject and object cannot both hold as stated | abstract vs body numbers |
| `refines` | subject narrows object in scope or precision | If the source says adding observations tightens an estimate of the same parameter, the updated estimate refines the baseline. |
| `qualifies` | subject states a condition under which object holds | A condition restricts the scope of a result |
| `depends_on` | subject depends on the method, input or result in object | An estimate depends on a measurement method |
| `same_as` | same scientific fact, including referent and conditions | Restatements about the same experiment may link across document versions. Identical numbers or quotes from independent experiments do not establish identity. |
| `derived_from` | subject is calculated from object | A9 (fold change) derived_from A8 (raw values) |
| `extends` | subject generalises object beyond its stated scope | A11 extends A10 |
| `part_of` | subject is a component of object | A12 part_of A13 |
| `compared_to` | subject is measured against object | A14 compared_to A15 |

A proposed explanation and the observation it discusses can be stored as separate claims. Add `qualifies` only when the subject limits the target's scope or evidential strength. A missing measurement may limit a proposed explanation while leaving the observed value intact. If the relation spans adjacent clauses, quote enough of both to identify the link. Omit an edge when no predicate represents the source's relation.

For an explicit erratum, preserve the old statement with its version, identify the corrected value and cite the correction in the change record. Replacement of a mistaken value does not by itself establish a refinement in precision.

## confidence

| Value | Condition (all of) |
|---|---|
| `high` | `direct`, `quote_verbatim=true`, no hedge, numbers/units verbatim |
| `medium` | `direct` with hedge; or `inferred` with chain using only source facts + arithmetic/logic; or abstract-only evidence |
| `low` | `inferred` with an assumption; or `not_reported`; or unresolved conflict |

## hedge words

`may`, `might`, `could`, `can`, `suggest`, `suggests`, `suggested`, `likely`, `unlikely`, `possible`, `possibly`, `appear`, `appears`, `tends`, `relatively`, `somewhat`, `putative`, `potentially`, `reportedly`, `whether`, `remains unclear`

Read `can` in context. A method capability retains the stated scope. A possible effect or source of error retains the author’s uncertainty.

## unresolved.reason

| Value | Use when |
|---|---|
| `not_reported` | Task asks for something the material does not state |
| `ambiguous` | Material is unclear (unreadable table, conflicting wording) |
| `out_of_scope` | Requested item lies outside the reading scope given in task.md |
| `conflicting_evidence` | Two passages disagree and cannot be resolved from the text |
| `source_unavailable` | Material missing or unreadable |
| `quote_not_found` | A submitted quote could not be located in the extracted text |
| `unsupported_inference` | A deduction lacks an acyclic chain of claims grounded in source evidence |
| `supplement_unavailable` | A cited supplement is absent from the supplied files. Record which evidence this prevents checking. |
| `not_extracted` | Requested material is available and its evidence extraction remains incomplete. |
| `not_verified` | An item was not verified. Use a detail and `review_required: false` only for a documented optional limitation. |
| `text_quality` | The text layer prevents reliable verification. Use a detail and `review_required: false` only for a documented optional limitation. |

## Split triggers (when a sentence must be split)

| Trigger | Example | Result |
|---|---|---|
| multiple subjects | "X and Y both increased" | 2 claims |
| multiple predicates | "X increased and caused Y" | 2 claims |
| causal chain | "A causes B causes C" | A->B, B->C |
| coordinated clauses | two distinct conditions on separate procedures | 2 claims |
| condition as finding | a stated prerequisite | own claim + `qualifies` |
| contrast with values | two group values in one comparison | one bound comparison if the figures describe a single contrast. Split independent propositions and retain the relevant comparator. |
