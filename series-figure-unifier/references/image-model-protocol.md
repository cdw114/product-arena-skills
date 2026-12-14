# Image-Generation Model Protocol & Style-Locking Rules

## 1. Discovering Available Image Models

Check in this exact order before invoking any image model:

1. **Harness Native Tools**: Check whether the execution harness provides a built-in image generation/editing tool (for example `generate_image`, `edit_image`, `text_to_image`, or an MCP image tool).
2. **`environment/resources.yaml` & Environment Variables**: Run:
   ```bash
   python3 -B "$SKILL_DIR/scripts/image_gen_client.py" discover --resources /app/environment/resources.yaml
   ```
   Supported protocols:
   - `openai_images` (`POST {base_url}/images/generations` and multipart `POST {base_url}/images/edits` with reference/asset images)
   - `openai_chat_image` (`POST {base_url}/chat/completions` with base64 reference image inputs and `modalities: ["image", "text"]`)
   - `gemini` (`POST {base_url}/models/{model}:generateContent` with inline reference images)
   - `local_cli` (any container-provided CLI tool declared in `environment/resources.yaml`)

Never read, print, or copy raw API keys or tokens into prompts, logs, `result.json`, or config files.

## 2. Style-Locked Prompt Compilation

Before calling either a Harness tool or `image_gen_client.py generate`, compile a deterministic prompt from the locked `style_config.json` and `asset_mapping.json`:

```bash
python3 -B "$SKILL_DIR/scripts/image_gen_client.py" build-prompt \
  --style /app/work/style_config.json \
  --mapping /app/work/asset_mapping.json \
  --spec /app/work/target_fig.json \
  --mode figure \
  --out /app/work/target_prompt.json
```

Choose `--mode` deliberately:
- `asset_icon`: Generate one reusable, **text-free** scientific object icon on a solid pure white (`#FFFFFF`) background with uniform stroke weight and locked palette. Embed the output PNG in `asset_mapping.json` so every figure in the series reuses the exact same asset.
- `hybrid_panel`: Generate a **text-free** illustration panel conditioned on the reference style + asset images, then composite crisp editable SVG typography, arrows, badges, and preserved scientific formulas on top via `render_series.py`. This eliminates AI text garbling while delivering genuine editable SVG + PNG preview.
- `figure`: Generate or restyle a complete raster figure when the case explicitly asks for full image-model rendering. Always attach the reference style image, provided asset images, and draft figure via `--ref` (or native multi-image input).

## 3. Calling the API & Visual Quality Gate

```bash
python3 -B "$SKILL_DIR/scripts/image_gen_client.py" generate \
  --resources /app/environment/resources.yaml \
  --prompt-file /app/work/target_prompt.json \
  --ref /input/reference_style.png \
  --ref /input/assets/catalyst.png \
  --size 1536x1024 \
  --out /app/work/gen_fig1.png \
  --ledger /app/work/image_gen_ledger.json
```

After every image-model generation, check **all five** gates before accepting:
1. **Asset accuracy**: Does every required object/asset appear with the requested count and matching drawing style?
2. **Orientation & node count**: Does the generated figure keep the exact flow direction and exact number of nodes/stages?
3. **Palette & line-weight unity**: Do background, strokes, and accents visually match the reference style and sibling figures?
4. **Scientific text legibility**: Are all scientific terms, symbols, and units spelled accurately with no garbled glyphs? (If text garbling persists after 1 retry, switch to `hybrid_panel` + editable SVG typography overlay if allowed by the case.)
5. **Provenance honesty**: Keep `/app/work/image_gen_ledger.json` intact. If no image-generation backend exists or a call fails, record the exact status honestly in `result.json["limitations"]` — never fabricate an image-model run.
