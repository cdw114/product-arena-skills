#!/usr/bin/env python3
"""
image_gen_client.py — Style-locked image-generation prompt compiler & API client.

Supports:
1. discover     — Inspects environment/resources.yaml and environment variables for configured
                  image-generation endpoints/models/CLIs without exposing secret values.
2. build-prompt — Compiles a deterministic style-locked prompt from style_config.json,
                  asset_mapping.json, and a target figure/asset spec. Useful both for
                  Harness native image-gen tools and HTTP APIs.
3. generate     — Calls a configured image-generation endpoint (OpenAI-compatible
                  /images/generations, /images/edits with reference/asset conditioning,
                  multimodal /chat/completions, Gemini REST, or local CLI declared in
                  resources.yaml) and records an honest provenance ledger.
"""
from __future__ import annotations

import argparse
import base64
import json
import mimetypes
import os
import re
import shlex
import subprocess
import sys
import time
import urllib.error
import urllib.request
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

from common import (
    encode_file_data_uri,
    inspect_image_file,
    read_json,
    read_yaml_or_json,
    sha256_text,
    write_json,
)


def _now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _resolve_secret(val: Optional[str]) -> Optional[str]:
    if not val:
        return None
    s = str(val).strip()
    if s.startswith("${") and s.endswith("}"):
        return os.environ.get(s[2:-1])
    if s.startswith("$") and len(s) > 1:
        return os.environ.get(s[1:])
    if re.fullmatch(r"[A-Z][A-Z0-9_]{2,}", s) and os.environ.get(s):
        return os.environ.get(s)
    return s


def discover_backends(resources_path: Optional[Path] = None) -> List[Dict[str, Any]]:
    """Return list of candidate image-generation backends (secrets never serialized)."""
    backends: List[Dict[str, Any]] = []

    if resources_path and resources_path.exists():
        data = read_yaml_or_json(resources_path)

        def scan(obj: Any, trail: str = "") -> None:
            if isinstance(obj, dict):
                low_keys = {str(k).lower(): k for k in obj.keys()}
                blob = json.dumps(obj, ensure_ascii=False).lower()
                is_img = any(
                    w in blob
                    for w in ("image", "draw", "vision", "dall", "imagen", "flux", "wanx", "seedream", "banana", "生图")
                )
                if is_img and any(
                    k in low_keys for k in ("base_url", "api_base", "endpoint", "url", "command", "cli", "model")
                ):
                    base = obj.get("base_url") or obj.get("api_base") or obj.get("endpoint") or obj.get("url")
                    model = obj.get("model") or obj.get("model_name") or obj.get("default_model")
                    key_env = obj.get("api_key_env") or obj.get("key_env") or obj.get("token_env")
                    raw_key = obj.get("api_key") or obj.get("token")
                    cmd = obj.get("command") or obj.get("cli")
                    protocol = str(obj.get("protocol") or obj.get("api_type") or obj.get("provider") or "").lower()
                    if not protocol:
                        if cmd:
                            protocol = "local_cli"
                        elif base and "generativelanguage.googleapis.com" in str(base):
                            protocol = "gemini"
                        elif base and "chat/completions" in str(base):
                            protocol = "openai_chat_image"
                        else:
                            protocol = "openai_images"
                    backends.append(
                        {
                            "source": f"resources.yaml:{trail or 'root'}",
                            "protocol": protocol,
                            "base_url": str(base).rstrip("/") if base else None,
                            "model": str(model) if model else None,
                            "api_key_env": str(key_env) if key_env else None,
                            "has_api_key": bool(
                                (key_env and os.environ.get(str(key_env)))
                                or _resolve_secret(raw_key)
                                or os.environ.get("IMAGE_API_KEY")
                                or os.environ.get("OPENAI_API_KEY")
                            ),
                            "cli_command": str(cmd) if cmd else None,
                        }
                    )
                for k, v in obj.items():
                    scan(v, f"{trail}.{k}" if trail else str(k))
            elif isinstance(obj, list):
                for i, item in enumerate(obj):
                    scan(item, f"{trail}[{i}]")

        scan(data)

    # Environment variable fallback discovery
    if os.environ.get("IMAGE_API_BASE") or os.environ.get("IMAGE_API_URL"):
        base = (os.environ.get("IMAGE_API_BASE") or os.environ.get("IMAGE_API_URL") or "").rstrip("/")
        backends.append(
            {
                "source": "env:IMAGE_API_BASE",
                "protocol": "openai_chat_image" if base.endswith("/chat/completions") else "openai_images",
                "base_url": base,
                "model": os.environ.get("IMAGE_MODEL") or "gpt-image-1",
                "api_key_env": "IMAGE_API_KEY" if os.environ.get("IMAGE_API_KEY") else "OPENAI_API_KEY",
                "has_api_key": bool(os.environ.get("IMAGE_API_KEY") or os.environ.get("OPENAI_API_KEY")),
                "cli_command": None,
            }
        )
    elif os.environ.get("OPENAI_API_KEY"):
        base = (os.environ.get("OPENAI_BASE_URL") or os.environ.get("OPENAI_API_BASE") or "https://api.openai.com/v1").rstrip("/")
        backends.append(
            {
                "source": "env:OPENAI_API_KEY",
                "protocol": "openai_images",
                "base_url": base,
                "model": os.environ.get("OPENAI_IMAGE_MODEL") or os.environ.get("IMAGE_MODEL") or "gpt-image-1",
                "api_key_env": "OPENAI_API_KEY",
                "has_api_key": True,
                "cli_command": None,
            }
        )
    if os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY"):
        key_name = "GEMINI_API_KEY" if os.environ.get("GEMINI_API_KEY") else "GOOGLE_API_KEY"
        backends.append(
            {
                "source": f"env:{key_name}",
                "protocol": "gemini",
                "base_url": "https://generativelanguage.googleapis.com/v1beta",
                "model": os.environ.get("GEMINI_IMAGE_MODEL") or "gemini-2.5-flash-image-preview",
                "api_key_env": key_name,
                "has_api_key": True,
                "cli_command": None,
            }
        )
    return backends


def compile_style_locked_prompt(
    style_config: Dict[str, Any],
    asset_mapping: Dict[str, Any],
    target_spec: Dict[str, Any],
    mode: str = "figure",
) -> Dict[str, Any]:
    """
    Build a deterministic, style-locked prompt for either:
    - mode="asset_icon": generate a clean text-free reusable scientific object icon/motif
    - mode="figure": generate or restyle a full figure while locking style, assets, counts, and layout
    - mode="hybrid_panel": generate clean text-free scientific illustration panel for SVG overlay
    """
    palette = style_config.get("palette", {})
    typo = style_config.get("typography", {})
    geom = style_config.get("geometry", {})
    rules = style_config.get("rendering_rules", {})

    style_anchor = rules.get("prompt_style_anchor") or (
        f"Clean publication-grade scientific vector-style illustration on flat {palette.get('background_color', palette.get('background', '#FFFFFF'))} background. "
        f"Locked color palette: primary {palette.get('primary', '#2B5B84')}, secondary {palette.get('secondary', '#3B8EA5')}, "
        f"accent {palette.get('accent', '#D96B27')}, neutral fill {palette.get('node_fill', '#F4F7FA')}, "
        f"stroke {palette.get('node_stroke', '#2B5B84')} ({geom.get('node_stroke_width', 1.8)}px uniform line weight). "
        f"Style: {rules.get('icon_style', 'flat_vector')}, crisp geometric edges, zero photorealistic clutter, zero drop-shadow muddiness, zero watermarks."
    )

    lines: List[str] = []
    if mode == "asset_icon":
        obj_name = target_spec.get("object_name") or target_spec.get("label") or target_spec.get("asset_id") or "scientific object"
        obj_desc = target_spec.get("description") or f"Scientific schematic icon representing {obj_name}"
        lines.extend(
            [
                f"TASK: Generate a single reusable scientific schematic icon for '{obj_name}'.",
                f"OBJECT DESCRIPTION: {obj_desc}",
                f"LOCKED SERIES STYLE: {style_anchor}",
                "STRICT CONSTRAINTS:",
                "- Centered single object with generous 15% uniform margin on solid pure white (#FFFFFF) background.",
                "- NO text, NO letters, NO numbers, NO arrows, NO captions, NO frame border.",
                "- Uniform stroke thickness and exact locked palette colors so it matches all other icons in the same figure series.",
            ]
        )
    else:
        fig_id = target_spec.get("figure_id") or "figure"
        title = target_spec.get("title") or fig_id
        orientation = target_spec.get("orientation") or "horizontal"
        nodes = target_spec.get("nodes") or []
        node_count = target_spec.get("expected_node_count") or len(nodes)
        edges = target_spec.get("edges") or []
        preserved = target_spec.get("preserved_elements") or []
        assets_registry = asset_mapping.get("assets", {})

        lines.extend(
            [
                f"TASK: Generate unified scientific series figure '{fig_id}' ({title}).",
                f"LOCKED SERIES STYLE: {style_anchor}",
                f"TYPOGRAPHY RULE: Clean sans-serif ({typo.get('font_family', 'Arial, sans-serif')}), dark ink {palette.get('text_primary', '#1F2937')}, consistent hierarchy across series.",
                f"LAYOUT & STRUCTURE LOCK:",
                f"- Orientation: STRICT {orientation} layout (do NOT rotate or flip flow direction).",
                f"- Exact Node/Stage Count: EXACTLY {node_count} distinct nodes/stages (do NOT add, merge, or omit any node).",
            ]
        )

        if nodes:
            lines.append("NODES & ASSET MAPPING (MUST FOLLOW EXACTLY):")
            for idx, n in enumerate(nodes, 1):
                nid = n.get("id") or f"node_{idx}"
                lbl = n.get("label") or nid
                sub = n.get("sublabel") or ""
                node_assets = n.get("assets") or (
                    [{"asset_id": n["asset_id"], "count": n.get("asset_count", 1)}] if n.get("asset_id") else []
                )
                asset_desc_parts = []
                for a in node_assets:
                    aid = a.get("asset_id")
                    cnt = a.get("count", 1)
                    areg = assets_registry.get(aid, {})
                    adesc = areg.get("description") or areg.get("semantic_role") or aid
                    asset_desc_parts.append(f"{aid} ({adesc}) x{cnt}")
                a_str = "; ".join(asset_desc_parts) if asset_desc_parts else "none"
                sub_str = f" | subtitle: '{sub}'" if sub else ""
                lines.append(f"  {idx}. [{nid}] label='{lbl}'{sub_str} | assets: {a_str}")

        if edges:
            lines.append("CONNECTIONS / FLOW ARROWS:")
            for e in edges:
                elbl = f" (label: '{e.get('label')}')" if e.get("label") else ""
                lines.append(f"  - {e.get('from')} -> {e.get('to')}{elbl}")

        if preserved:
            lines.append("MANDATORY PRESERVED SCIENTIFIC CONTENT (VERBATIM, DO NOT ALTER):")
            for item in preserved:
                lines.append(f"  - {item}")

        if mode == "hybrid_panel":
            lines.append(
                "HYBRID MODE: Render ONLY the clean visual objects/illustrations in their exact layout positions WITHOUT text labels (text will be composited as editable vector SVG typography)."
            )
        else:
            lines.append(
                "TEXT ACCURACY: Render every specified scientific label verbatim with crisp legible spelling, zero overlapping text, and identical visual style to the reference figure."
            )

    prompt_text = "\n".join(lines)
    return {
        "mode": mode,
        "prompt": prompt_text,
        "prompt_sha256": sha256_text(prompt_text),
        "style_locked": True,
        "palette_tokens": {
            k: palette.get(k)
            for k in ("primary", "secondary", "accent", "node_fill", "node_stroke", "background", "text_primary")
            if palette.get(k)
        },
    }


def _encode_multipart(fields: Dict[str, str], files: List[Tuple[str, Path]]) -> Tuple[bytes, str]:
    boundary = f"----SeriesUnifierBoundary{uuid.uuid4().hex}"
    chunks: List[bytes] = []
    for k, v in fields.items():
        chunks.append(f"--{boundary}\r\n".encode("utf-8"))
        chunks.append(f'Content-Disposition: form-data; name="{k}"\r\n\r\n'.encode("utf-8"))
        chunks.append(str(v).encode("utf-8") + b"\r\n")
    for field_name, fpath in files:
        mime = mimetypes.guess_type(fpath.name)[0] or "application/octet-stream"
        chunks.append(f"--{boundary}\r\n".encode("utf-8"))
        chunks.append(
            f'Content-Disposition: form-data; name="{field_name}"; filename="{fpath.name}"\r\n'.encode("utf-8")
        )
        chunks.append(f"Content-Type: {mime}\r\n\r\n".encode("utf-8"))
        chunks.append(fpath.read_bytes() + b"\r\n")
    chunks.append(f"--{boundary}--\r\n".encode("utf-8"))
    return b"".join(chunks), f"multipart/form-data; boundary={boundary}"


def _download_or_decode_image(resp_json: Dict[str, Any], out_path: Path) -> Tuple[bool, str]:
    # OpenAI images format: {"data": [{"b64_json": "..."} | {"url": "..."}]}
    data = resp_json.get("data")
    if isinstance(data, list) and data:
        first = data[0]
        if isinstance(first, dict):
            if first.get("b64_json"):
                out_path.parent.mkdir(parents=True, exist_ok=True)
                out_path.write_bytes(base64.b64decode(first["b64_json"]))
                return True, "b64_json"
            if first.get("url"):
                req = urllib.request.Request(first["url"], headers={"User-Agent": "series-figure-unifier/1.0"})
                with urllib.request.urlopen(req, timeout=60) as r:
                    out_path.parent.mkdir(parents=True, exist_ok=True)
                    out_path.write_bytes(r.read())
                return True, "url_download"

    # OpenAI chat/completions multimodal format
    choices = resp_json.get("choices")
    if isinstance(choices, list) and choices:
        msg = choices[0].get("message", {}) if isinstance(choices[0], dict) else {}
        images = msg.get("images")
        if isinstance(images, list) and images:
            for im in images:
                url = im.get("image_url", {}).get("url") if isinstance(im, dict) else None
                if isinstance(url, str) and url.startswith("data:image/"):
                    b64 = url.split(",", 1)[1]
                    out_path.parent.mkdir(parents=True, exist_ok=True)
                    out_path.write_bytes(base64.b64decode(b64))
                    return True, "chat_images_data_uri"
        content = msg.get("content")
        if isinstance(content, list):
            for part in content:
                if isinstance(part, dict):
                    b64 = part.get("b64_json") or (part.get("inline_data", {}) or {}).get("data")
                    if b64:
                        out_path.parent.mkdir(parents=True, exist_ok=True)
                        out_path.write_bytes(base64.b64decode(b64))
                        return True, "chat_inline_b64"
                    url = (part.get("image_url") or {}).get("url") if isinstance(part.get("image_url"), dict) else None
                    if isinstance(url, str) and url.startswith("data:image/"):
                        out_path.parent.mkdir(parents=True, exist_ok=True)
                        out_path.write_bytes(base64.b64decode(url.split(",", 1)[1]))
                        return True, "chat_content_data_uri"

    # Gemini generateContent / predict format
    candidates = resp_json.get("candidates")
    if isinstance(candidates, list):
        for cand in candidates:
            parts = ((cand.get("content") or {}).get("parts")) or []
            for part in parts:
                inl = part.get("inlineData") or part.get("inline_data")
                if isinstance(inl, dict) and inl.get("data"):
                    out_path.parent.mkdir(parents=True, exist_ok=True)
                    out_path.write_bytes(base64.b64decode(inl["data"]))
                    return True, "gemini_inline_data"

    preds = resp_json.get("predictions")
    if isinstance(preds, list) and preds and isinstance(preds[0], dict) and preds[0].get("bytesBase64Encoded"):
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_bytes(base64.b64decode(preds[0]["bytesBase64Encoded"]))
        return True, "gemini_imagen_b64"

    return False, "no image payload found in response"


def _append_ledger(ledger_path: Path, entry: Dict[str, Any]) -> None:
    records: List[Dict[str, Any]] = []
    if ledger_path.exists():
        try:
            loaded = read_json(ledger_path)
            if isinstance(loaded, list):
                records = loaded
        except Exception:
            records = []
    records.append(entry)
    write_json(ledger_path, records)


def call_image_backend(
    backend: Dict[str, Any],
    prompt: str,
    out_path: Path,
    ref_images: List[Path],
    size: str = "1024x1024",
    timeout: int = 120,
    retries: int = 2,
) -> Dict[str, Any]:
    """Execute one real image-generation API/CLI call with retries and honest reporting."""
    protocol = backend.get("protocol", "openai_images")
    base_url = (backend.get("base_url") or "").rstrip("/")
    model = backend.get("model") or "gpt-image-1"
    api_key = os.environ.get(backend["api_key_env"]) if backend.get("api_key_env") else None
    if not api_key:
        api_key = os.environ.get("IMAGE_API_KEY") or os.environ.get("OPENAI_API_KEY") or os.environ.get("GEMINI_API_KEY")

    entry: Dict[str, Any] = {
        "timestamp": _now_iso(),
        "protocol": protocol,
        "source": backend.get("source"),
        "model": model,
        "endpoint_host": re.sub(r"^https?://([^/]+).*$", r"\1", base_url) if base_url else None,
        "prompt_sha256": sha256_text(prompt),
        "reference_images": [str(p) for p in ref_images],
        "size": size,
        "output_path": str(out_path),
        "status": "failed",
        "error": None,
    }

    if protocol == "local_cli" and backend.get("cli_command"):
        cmd_parts = shlex.split(backend["cli_command"]) + ["--prompt", prompt, "--out", str(out_path)]
        for rimg in ref_images:
            cmd_parts += ["--ref", str(rimg)]
        try:
            proc = subprocess.run(cmd_parts, capture_output=True, text=True, timeout=timeout, check=False)
            if proc.returncode == 0 and out_path.exists() and out_path.stat().st_size > 0:
                entry["status"] = "succeeded"
                entry["image_info"] = inspect_image_file(out_path)
            else:
                entry["error"] = (proc.stderr or proc.stdout or f"exit {proc.returncode}")[:400]
        except Exception as exc:
            entry["error"] = str(exc)
        return entry

    if not base_url:
        entry["error"] = "no base_url configured for image backend"
        return entry

    last_err = "unknown error"
    for attempt in range(retries + 1):
        try:
            if protocol == "openai_images":
                headers = {"User-Agent": "series-figure-unifier/1.0"}
                if api_key:
                    headers["Authorization"] = f"Bearer {api_key}"
                if ref_images:
                    url = base_url if base_url.endswith("/images/edits") else f"{base_url}/images/edits"
                    file_tuples = [("image[]" if len(ref_images) > 1 else "image", p) for p in ref_images]
                    body, ctype = _encode_multipart(
                        {"model": model, "prompt": prompt, "size": size},
                        file_tuples,
                    )
                    headers["Content-Type"] = ctype
                else:
                    url = base_url if base_url.endswith("/images/generations") else f"{base_url}/images/generations"
                    payload = {"model": model, "prompt": prompt, "size": size, "response_format": "b64_json"}
                    body = json.dumps(payload).encode("utf-8")
                    headers["Content-Type"] = "application/json"
                req = urllib.request.Request(url, data=body, headers=headers, method="POST")

            elif protocol == "openai_chat_image":
                url = base_url if base_url.endswith("/chat/completions") else f"{base_url}/chat/completions"
                content: List[Dict[str, Any]] = [{"type": "text", "text": prompt}]
                for rimg in ref_images:
                    content.append({"type": "image_url", "image_url": {"url": encode_file_data_uri(rimg)}})
                payload = {
                    "model": model,
                    "messages": [{"role": "user", "content": content}],
                    "modalities": ["image", "text"],
                }
                headers = {"Content-Type": "application/json", "User-Agent": "series-figure-unifier/1.0"}
                if api_key:
                    headers["Authorization"] = f"Bearer {api_key}"
                req = urllib.request.Request(url, data=json.dumps(payload).encode("utf-8"), headers=headers, method="POST")

            elif protocol == "gemini":
                if not api_key:
                    entry["error"] = "missing GEMINI_API_KEY / GOOGLE_API_KEY"
                    return entry
                url = f"{base_url}/models/{model}:generateContent?key={api_key}"
                parts: List[Dict[str, Any]] = [{"text": prompt}]
                for rimg in ref_images:
                    mime = mimetypes.guess_type(rimg.name)[0] or "image/png"
                    parts.append({"inline_data": {"mime_type": mime, "data": base64.b64encode(rimg.read_bytes()).decode("ascii")}})
                payload = {
                    "contents": [{"parts": parts}],
                    "generationConfig": {"responseModalities": ["IMAGE", "TEXT"]},
                }
                req = urllib.request.Request(
                    url,
                    data=json.dumps(payload).encode("utf-8"),
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
            else:
                entry["error"] = f"unsupported protocol: {protocol}"
                return entry

            with urllib.request.urlopen(req, timeout=timeout) as resp:
                resp_data = json.loads(resp.read().decode("utf-8"))
            ok, source_kind = _download_or_decode_image(resp_data, out_path)
            if ok:
                entry["status"] = "succeeded"
                entry["payload_kind"] = source_kind
                entry["image_info"] = inspect_image_file(out_path)
                entry["error"] = None
                return entry
            last_err = source_kind
        except urllib.error.HTTPError as he:
            err_body = ""
            try:
                err_body = he.read().decode("utf-8", errors="replace")[:300]
            except Exception:
                pass
            last_err = f"HTTP {he.code}: {err_body}"
            if he.code in (429, 500, 502, 503, 504) and attempt < retries:
                time.sleep(2 ** attempt)
                continue
            break
        except Exception as exc:
            last_err = str(exc)
            if attempt < retries:
                time.sleep(1.5)
                continue
            break

    entry["error"] = last_err
    return entry


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="Style-locked image-generation prompt compiler and client.")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_disc = sub.add_parser("discover", help="Discover available image-generation backends.")
    p_disc.add_argument("--resources", default=None, help="Path to environment/resources.yaml")

    p_prompt = sub.add_parser("build-prompt", help="Compile a style-locked prompt JSON.")
    p_prompt.add_argument("--style", required=True, help="Path to style_config.json")
    p_prompt.add_argument("--mapping", required=True, help="Path to asset_mapping.json")
    p_prompt.add_argument("--spec", required=True, help="Path to figure/asset target JSON spec")
    p_prompt.add_argument("--mode", choices=["figure", "asset_icon", "hybrid_panel"], default="figure")
    p_prompt.add_argument("--out", default=None, help="Optional output JSON path")

    p_gen = sub.add_parser("generate", help="Invoke configured image-generation model.")
    p_gen.add_argument("--resources", default=None, help="Path to environment/resources.yaml")
    p_gen.add_argument("--prompt-file", default=None, help="JSON from build-prompt or plain text prompt file")
    p_gen.add_argument("--prompt", default=None, help="Inline prompt string")
    p_gen.add_argument("--ref", action="append", default=[], help="Reference/asset image path (repeatable)")
    p_gen.add_argument("--size", default="1024x1024", help="Target image size (e.g. 1024x1024, 1536x1024)")
    p_gen.add_argument("--out", required=True, help="Output PNG path")
    p_gen.add_argument("--ledger", default="/app/work/image_gen_ledger.json", help="Provenance ledger JSON path")
    p_gen.add_argument("--protocol", default=None, help="Override protocol")
    p_gen.add_argument("--base-url", default=None, help="Override base URL")
    p_gen.add_argument("--model", default=None, help="Override model name")
    p_gen.add_argument("--timeout", type=int, default=120)

    args = ap.parse_args(argv)

    if args.cmd == "discover":
        rpath = Path(args.resources) if args.resources else None
        backends = discover_backends(rpath)
        print(json.dumps({"backends": backends, "count": len(backends)}, ensure_ascii=False, indent=2))
        return 0

    if args.cmd == "build-prompt":
        style = read_json(args.style)
        mapping = read_json(args.mapping)
        spec = read_json(args.spec)
        compiled = compile_style_locked_prompt(style, mapping, spec, mode=args.mode)
        if args.out:
            write_json(args.out, compiled)
        print(json.dumps(compiled, ensure_ascii=False, indent=2))
        return 0

    if args.cmd == "generate":
        prompt_text = args.prompt or ""
        if args.prompt_file:
            pf = Path(args.prompt_file)
            if pf.suffix.lower() == ".json":
                pdata = read_json(pf)
                prompt_text = str(pdata.get("prompt") or "")
            else:
                prompt_text = pf.read_text(encoding="utf-8-sig")
        if not prompt_text.strip():
            print("[image_gen_client] error: empty prompt", file=sys.stderr)
            return 2

        rpath = Path(args.resources) if args.resources else None
        backends = discover_backends(rpath)
        backend: Dict[str, Any]
        if args.base_url:
            backend = {
                "source": "cli_override",
                "protocol": args.protocol or "openai_images",
                "base_url": args.base_url,
                "model": args.model or "gpt-image-1",
                "api_key_env": None,
            }
        elif backends:
            backend = dict(backends[0])
            if args.protocol:
                backend["protocol"] = args.protocol
            if args.model:
                backend["model"] = args.model
        else:
            entry = {
                "timestamp": _now_iso(),
                "status": "skipped_no_backend",
                "output_path": args.out,
                "error": "No image-generation backend configured in environment/resources.yaml or environment variables.",
            }
            _append_ledger(Path(args.ledger), entry)
            print(json.dumps(entry, ensure_ascii=False, indent=2))
            return 1

        refs = [Path(r) for r in args.ref if Path(r).exists()]
        entry = call_image_backend(
            backend=backend,
            prompt=prompt_text,
            out_path=Path(args.out),
            ref_images=refs,
            size=args.size,
            timeout=args.timeout,
        )
        _append_ledger(Path(args.ledger), entry)
        print(json.dumps(entry, ensure_ascii=False, indent=2))
        return 0 if entry["status"] == "succeeded" else 1

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
