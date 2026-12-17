# Exception Handling Playbook (`academic-ppt-studio`)

Every runtime anomaly MUST be classified honestly into the three official structured buckets in `audit_report.json` and `result.json` (`exception_breakdown`):
- `missing_materials`（材料/原图/槽位缺失）
- `cannot_determine`（位图不可取数/OCR 疑字/字体替换等无法判断项）
- `execution_failures`（渲染器缺失或转换/运行失败）

Never hide anomalies, never patch missing inputs with fabricated scientific content or fake renders, and never downgrade a clean PPTX delivery's `status` to `"partial"` solely because LibreOffice is unavailable (`renderer_unavailable`).

## 1. 论文缺图 / 外部图像文件丢失 (`missing_visual`)
- **Detection**: `extract` finds caption references in text but no corresponding figure asset or PDF page, OR `build`/`edit` logs `missing_visual_file`.
- **Action**:
  1. Do NOT insert blank placeholder boxes, stock icons, or fabricated curves.
  2. If the paper reports exact numeric values in text/table for that figure, represent them as a `native_table` (`policy: "native_table"`) and explicitly note `"Source figure unavailable; displaying verified numeric table instead."`
  3. Otherwise present the verified verbal findings concisely in `body` + `notes`, and log the missing figure under `slide.uncertainty` and `result.json`'s `uncertainty` list.

## 2. 图片仅为位图无法取数 (`raster_only_figure`)
- **Detection**: Visual is microscopy, gel/blot, photograph, qualitative diagram, or raster image with no underlying CSV/table in the paper.
- **Action**:
  1. Enforce `policy: "cite_original"` strictly.
  2. Reuse the exact image file / starting-deck media part (`part: "ppt/media/..."`), or crop cleanly from the source PDF at ≥300 DPI via `ppt_studio.py crop`.
  3. Preserve axes, legends, scale bars, and panel labels; keep aspect ratio locked (`fit_aspect_box`).
  4. Never digitize curves by eye or invent synthetic arrays to redraw.

## 3. 模板槽位不足 / 缺少目标版式 (`placeholder_missing`)
- **Detection**: `probe.json` shows the target template lacks a two-column layout, subtitle placeholder, or body placeholder.
- **Action**:
  1. Still inherit the template's real `slideMaster` and closest `slideLayout` (never rebuild or wipe the master).
  2. Place content inside the template's safe printable frame (avoiding master decorations/logos found in `probe.json`), using `build`'s automatic textbox fallback or explicit `boxes` overrides.
  3. Inspect `evidence_map.json` flags (`title_placeholder_missing` / `body_placeholder_missing`) and verify zero overlap via `render` + visual review.

## 4. 指定字体缺失或被系统替换 (`font_substituted`)
- **Detection**: `probe.json` / `render_report.json` `font_checks` shows `substituted: true` (e.g., `Microsoft YaHei` → `Noto Sans CJK SC`, or `Calibri` → `Carlito`/`DejaVu Sans`).
- **Action**:
  1. Record both the requested font and the actual `fc-match` fallback family in `render_report.json` and `result.json`'s `uncertainty`/font notes.
  2. Because fallback metrics can be 8–15% wider, widen text boxes or shorten bullets by ~15%, verify line breaks on exported `preview-*.png`, and never hide font substitution.

## 5. 内容过多导致页数超限或单页溢出 (`slide_count_mismatch` / `body_text_overflow`)
- **Detection**: Draft outline exceeds `count`, or `audit_report.json` reports `body_text_overflow` / `high_text_density`.
- **Action**:
  1. Never add unauthorized extra slides (including unrequested "Thank You" / "Q&A" slides when count is strict).
  2. Never shrink body font below the case's minimum floor (default `min_body: 14pt`) to force raw paragraphs onto a slide.
  3. Merge lower-priority details into speaker `notes`, tighten bullets to crisp claim + number form, record dropped secondary sections in `omissions` with rationale, and rebuild/edit into a new revision.

## 6. 导出渲染器缺失或转换失败 (`render_unavailable` / `render_failed`)
- **Detection**: `render` reports `libreoffice`/`soffice` missing (`status: "unavailable"`) or conversion error (`status: "failed"`).
- **Action**:
  1. Check `environment/resources.yaml` for any alternate `office-renderer` binary path and add it to `PATH` if present.
  2. If no office renderer is genuinely available, deliver the valid editable `deck.pptx` (verified via `inspect` + `audit`), set honest partial/render-unavailable status in `render_report.json` and `result.json`, and list `office_renderer unavailable` under `uncertainty`.
  3. **NEVER** draw fake slide PNGs or synthetic PDFs with matplotlib/PIL to impersonate a LibreOffice export.
  4. If LibreOffice succeeds but `pdftoppm` is missing, `render` automatically falls back to PyMuPDF (`fitz`) to render authentic PNGs directly from the real LibreOffice-exported `deck.pdf`.

## 7. 局部编辑回归或误改受保护内容 (`untouched_slide_modified` / `terminology_violation`)
- **Detection**: `diff_from_prev.json` or `audit_report.json` flags unexpected slide/master mutation, broken terminology/symbols, or visual regression on `preview-*.png`.
- **Action**:
  1. Immediately execute `ppt_studio.py rollback --work-root /app/work --to <prev_rev> --as-rev <next_rev> --reason "..."`.
  2. Fix the offending operation in a fresh `patch.json` targeting exact `slide` + `shape_id` from `inspect`.
  3. Re-apply `edit`, `render`, and `audit` before `promote`.
