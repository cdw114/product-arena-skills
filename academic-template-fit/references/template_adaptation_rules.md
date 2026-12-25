# Template Adaptation Rules

## 1. Master Inheritance & Dual-Mode Slide Preservation
- **Byte-exact inheritance**: `deck.py build` prunes only sample slides/thumbnails from the target `.pptx`/`.potx` (converting `.potx` main content type to `.pptx`), preserving `ppt/slideMasters/*.xml`, `ppt/slideLayouts/*.xml`, and `ppt/theme/*.xml` byte-for-byte (`verify.py --template` checks SHA-256). Missing `notesMaster` is synthesized cleanly without touching `theme1.xml`.
- **Built-in fallback (`__builtin__`)**: If no external template or starting deck is supplied, `deck.py` uses a clean built-in 16:9 academic master using detected Linux container fonts and records the missing external template in `missing_materials`.
- **Cross-template native preservation (`adapt_existing_slide: N`)**: Collision-safely imports native charts, embedded `.xlsx`, diagrams, and media onto target layouts, strips old font/color overrides, checks 4-quadrant source/target/chart-ink contrast (placing `#F8FAFC` or `#1E293B` `ChartBackdropCard` behind transparent charts without altering chart XML bytes; override via `chart_backdrop`), scales uniformly, writes `<a:fld type="slidenum">` and `<a:noAutofit/>`, and emits `comparison.json`.
- **In-place preservation (`keep_existing_slide: N`)**: When `template == starting`, clones slide XML, media, and remapped internal/external hyperlinks verbatim (`from: [N]`).

## 2. Geometry, Contrast & Linux Rendering
- **Header & obstacle safety**: `inspect()` detects real non-placeholder shapes (`right_obstacle_x`) on masters/layouts. `draw_slide_header()` honors valid `title_slot` positions and expands leftover 4:3 slots (`<75%` width on 16:9) only when no right-header obstacle exists and `respect_template_title_box` is false. Content reserves `>= 6 pt` above `ftr`/`sldNum`/`dt`.
- **Aspect-ratio-locked figures & WCAG tables**: Single and `two_figures` layouts preserve exact natural aspect ratios (`ar_diff == 0.0`, `< 100 ppi` flagged). Tables enforce WCAG `>= 4.5:1` on dark and light themes and tighten padding on `>= 7` columns.
- **Linux container isolation**: Fontconfig selects installed Linux fonts (`Carlito`/`Liberation Sans`/`DejaVu Sans` + `Noto Sans CJK SC`/`WenQuanYi`) with width safety multipliers; headless LibreOffice runs with isolated `HOME`/`XDG_*` and `SAL_USE_VCLPLUGIN=svp`, followed by `pdffonts`, `pdftohtml`, and blank-page checks.
