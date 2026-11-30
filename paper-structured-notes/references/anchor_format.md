# Anchor format and verification

| Form | Location |
|---|---|
| `p7:b12` | PDF or document page 7, extracted text block 12 |
| `p7` | Page 7 |
| `s3.2`, `h2` | Section identifier stored in `skeleton.json` |
| `F2`, `T1` | Figure or table identifier stored in `skeleton.json` |

Page numbers start at 1. Block indices start at 0. Use the IDs from the same
extraction. Copy a verbatim excerpt from a single block:
- **English / Latin**: 12–300 characters after normalization.
- **Chinese (≥4 CJK characters)**: 6–300 characters after normalization.

The checker normalizes:
- Unicode NFC, soft hyphens (`\u00ad`), and zero-width spaces;
- Typographic ligatures (`ﬁ`→`fi`, `ﬂ`→`fl`, etc.), curly quotes (`’`/`‘`→`'`, `“`/`”`→`"`), micro sign (`µ`→`μ`), fullwidth `＋`/`％`, and dash glyphs (`−`/`–`/`—`→`-`);
- Spurious spaces inserted between CJK characters across PDF line breaks.

It **preserves** hard hyphens, leading signs (`+` vs `-`), equality and
inequality operators, decimal separators, trailing digits (`12.5` will not match
`12.57`), and percentages (`%`).

Each evidence entry reports `location_exists`, `quote_matched`, and `verified`:

| Value | Meaning |
|---|---|
| `ok` | Existing block with a matching excerpt |
| `location_only` | Existing page, section, figure/table, or block without an excerpt |
| `failed` | Unknown location or a supplied block excerpt that fails to match |

When a block quote fails, `validation.json` checks other blocks and adds
`suggested_anchor` if an exact match exists elsewhere. You can also run:

```bash
python3 "$SKILL_DIR/scripts/run.py" locate /app/work "exact phrase from paper"
```

A key claim needs at least one matched block excerpt. For quantitative findings
marked `review: "supported"`, the validator also checks that the numeric `value`
appears in the matched evidence text (recorded under `fidelity_issues` if not).
