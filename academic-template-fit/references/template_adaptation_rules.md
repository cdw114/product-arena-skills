# Academic Slide Template Adaptation Rules

Reference specification for `academic-template-fit` (`deck.py` + `verify.py`).

## 1. Byte-Exact Master, Layout & Theme Inheritance

- `deck.py build` uses the target `.pptx` or `.potx` package as the base archive, strips only template sample slides/extensions/thumbnails via reachability pruning, and leaves `ppt/slideMasters/*.xml`, `ppt/slideLayouts/*.xml`, and `ppt/theme/*.xml` byte-for-byte intact.
- `.potx` templates automatically have their main `[Content_Types].xml` override converted from `presentationml.template.main+xml` to `presentationml.presentation.main+xml`.
- If the template omits a `notesMaster`, `deck.py` synthesizes a valid `notesMaster1.xml` plus a separate `ppt/theme/notesTheme.xml` (never altering `theme1.xml`) and orders `[Content_Types].xml` `Default` entries ahead of `Override` entries so Microsoft PowerPoint and LibreOffice open the file cleanly.
- Both `deck.py build` and `verify.py` compute SHA-256 digests of every `slideMaster`, `slideLayout`, and `theme` XML part (`template_fidelity`) and verify the slide → layout → master → theme relationship chain.

## 2. Placeholder Mapping & Collision-Free `idx` Resolution

| Placeholder Family | OOXML `type` Values | Binding Rule |
|---|---|---|
| Title | `title`, `ctrTitle` | Always bound first (`idx=0` when omitted on layout) |
| Body / Visual | `body`, `obj`, `subTitle`, `pic`, `chart`, `tbl`, `media` | Assigned unique non-colliding `idx` (`>=1`, matched against master if omitted in layout XML) |
| Footer / Page Number | `ftr`, `sldNum`, `dt` | Pure `{page}` / `{page} / {total}` binds to `sldNum`; text + `{page}` splits across `ftr` + `sldNum`; text-only binds `ftr` or avoids `sldNum` without overlap |

- When a layout omits `idx` on a `body` placeholder, `deck.py` assigns a non-colliding `idx` (never duplicating `title idx=0`) and writes explicit `<a:xfrm>` coordinates so PowerPoint and LibreOffice preserve exact geometry.
- Content bottom margin automatically reserves at least `6 pt` above any detected `ftr`/`sldNum`/`dt` zone unless `style.bottom` is explicitly overridden.

## 3. Aspect Ratio & Multi-Figure Side-by-Side Scaling

- **4:3 (`720x540 pt`) ↔ 16:9 (`960x540 pt`) migration**: `template_mapping_report.json` records source vs. target canvas dimensions, aspect ratio shift, source layout/element counts, and every target placeholder binding.
- **Single figure**: Scaled uniformly (`factor = min(box_w / img_w, box_h / img_h)`) and centered in the visual slot; aspect ratio distortion is strictly `0.0`. Effective resolution `< 100 ppi` triggers a blocking flag.
- **Side-by-side figures (`two_figures` / `figures: [img1, img2]` / `visuals: [v1, v2]` with `cols=2`)**: When all images in a single horizontal row are valid PNG/JPEG and have balanced aspect ratios (each share `>= 18%`), `deck.py` computes a common visual height `H_common = min(H_img_avail, W_avail / sum(ar_i))` and proportional widths `rw_i = H_common * ar_i` so both figures share identical height, exact natural aspect ratios (`ar_diff == 0.0`), horizontal centering, and aligned multi-line caption baselines.

## 4. Dark/Light Theme WCAG Contrast & Wide Tables

- `inspect` resolves `<p:clrMap>` (`bg1`, `tx1`, `bg2`, `accent1`) plus any explicit master or per-layout `<p:bg>` solid fill to classify each layout as dark (`luminance(bg1) < 0.35`) or light.
- **WCAG 2.1 thresholds**: Body/table text `>= 4.5:1`; large titles `>= 3.0:1`.
  - **Dark themes**: Table headers blend `bg1` + `accent1` into a deep dark header fill (never pale `<a:tint>`) paired with high-contrast light text (`#F8FAFC` / resolved `tx1`); body rows alternate `bg2` and `bg1` with explicit high-contrast text.
  - **Light themes**: Light header/zebra fills paired with contrast-verified dark text (`#111827` / resolved `tx1`).
  - OOXML `CT_TableCellProperties` order is strictly enforced (`a:lnT`/`a:lnB` before `a:solidFill`).
- **Wide tables (`>= 7` columns)**:
  - Horizontal cell padding tightens from `4.0 pt` to `2.5 pt` (`31750` EMU) on both `a:tcPr` and `a:bodyPr`.
  - Column widths reserve minimum unbroken header-token widths at `min_table` (default `12 pt`) before distributing remaining width proportionally.
  - Font size steps down from `table_pt` (`16 pt`) to `min_table` (`12 pt`) to satisfy BOTH vertical row height AND single-line non-breaking widths for header tokens and short numeric metrics. If an ultra-wide table still overflows horizontally at `min_table`, it stays at `min_table` and logs a non-blocking advisory.

## 5. Font Pre-Check & Image Format Conversion

- Check requested template fonts on Linux with `fc-match -f '%{family}\n' '<FontName>'` (automated inside `deck.py render` and logged under `font_substitutions` in `render.json`).
- Convert non-PNG/JPEG source figures to high-DPI PNG (`>= 300 DPI`) before `build`:
  - **SVG**: `rsvg-convert -d 300 -p 300 -o fig.png input.svg` (or `inkscape` / `cairosvg`)
  - **WebP / TIFF / BMP**: `python3 -B -c "from PIL import Image; Image.open('in.webp').save('fig.png')"` (or `magick`)
  - **PDF figure crop**: `pdftoppm -png -r 300 -f 1 -l 1 fig.pdf fig` (or PyMuPDF `page.get_pixmap(dpi=300, clip=rect)`)
