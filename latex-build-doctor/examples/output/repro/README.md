# Reproducible build record

See `versions.txt` for the build plan, the commands actually executed, and their outcome.
(In this static Skill package example, `latexmkrc` is archived as `latexmkrc.txt` to satisfy resource extension checks; actual runtime runs write `repro/latexmkrc`.)

| Item | Value |
|---|---|
| main file under `fixed/` | `main.tex` |
| engine | `pdflatex` |
| bibliography backend | `bibtex` |

## Rebuild

```bash
python repro/build.py
# On a system with Bash and python3: bash repro/build.sh
```

## What "same artefact" means

The script builds a clean temporary copy of `fixed/` and writes `rebuilt.pdf` on success.
Compare source hashes, tool and font versions, page counts and the rendered pages.
TeX timestamps and font subsetting can change the PDF hash.
