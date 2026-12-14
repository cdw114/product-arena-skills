#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
env_discover.py — Stage 0 discovery for G04 scientific figure typography tasks.

Reads /input/case.json, task.md, environment/resources.yaml, input files,
image metadata (pure stdlib header parser + optional Pillow), installed fonts,
available CLI/Python helpers, and writes /app/work/case_manifest.json plus an
optional honest initial partial /app/output/result.json.

Never prints or writes secret environment variable values. Python 3.9+ stdlib.
"""
from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import os
import re
import shutil
import struct
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from contract_io import build_result_json, parse_output_contract, read_json, write_json

IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".webp", ".bmp", ".tif", ".tiff", ".svg"}
TEXT_EXTS = {".md", ".txt", ".json", ".yaml", ".yml", ".csv", ".tsv", ".toml"}

_ENV_HINT_PATTERN = re.compile(r"\b([A-Z][A-Z0-9_]{3,}(?:KEY|TOKEN|URL|BASE|ENDPOINT|MODEL|HOST|API))\b")


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def probe_image_metadata(path: Path) -> Dict[str, Any]:
    """Read image format, width, height, aspect ratio using stdlib + optional Pillow."""
    info: Dict[str, Any] = {
        "path": str(path),
        "name": path.name,
        "ext": path.suffix.lower(),
        "size_bytes": path.stat().st_size,
        "sha256": sha256_file(path),
        "width": None,
        "height": None,
        "aspect_ratio": None,
        "mode": None,
        "format": None,
        "dpi": None,
    }

    # Try Pillow first if installed
    try:
        from PIL import Image  # type: ignore

        with Image.open(path) as im:
            info["width"], info["height"] = im.size
            info["mode"] = im.mode
            info["format"] = im.format
            dpi = im.info.get("dpi")
            if isinstance(dpi, (tuple, list)) and len(dpi) >= 2:
                info["dpi"] = [round(float(dpi[0]), 2), round(float(dpi[1]), 2)]
    except Exception:
        pass

    # Pure-stdlib header parsing fallback
    if info["width"] is None or info["height"] is None:
        ext = path.suffix.lower()
        try:
            with open(path, "rb") as f:
                head = f.read(65536)
            if head.startswith(b"\x89PNG\r\n\x1a\n") and len(head) >= 24:
                w, h = struct.unpack(">II", head[16:24])
                info["width"], info["height"] = w, h
                info["format"] = info["format"] or "PNG"
            elif head.startswith(b"\xff\xd8"):
                # Parse JPEG SOF markers
                i = 2
                while i + 9 < len(head):
                    if head[i] != 0xFF:
                        i += 1
                        continue
                    marker = head[i + 1]
                    if marker in (0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7, 0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF):
                        h, w = struct.unpack(">HH", head[i + 5 : i + 9])
                        info["width"], info["height"] = w, h
                        info["format"] = info["format"] or "JPEG"
                        break
                    if marker in (0xD8, 0xD9, 0x01) or (0xD0 <= marker <= 0xD7):
                        i += 2
                        continue
                    if i + 4 > len(head):
                        break
                    seg_len = struct.unpack(">H", head[i + 2 : i + 4])[0]
                    if seg_len < 2:
                        break
                    i += 2 + seg_len
            elif head.startswith(b"RIFF") and head[8:12] == b"WEBP" and len(head) >= 30:
                chunk = head[12:16]
                info["format"] = info["format"] or "WEBP"
                if chunk == b"VP8X":
                    w = 1 + int.from_bytes(head[24:27], "little")
                    h = 1 + int.from_bytes(head[27:30], "little")
                    info["width"], info["height"] = w, h
                elif chunk == b"VP8 " and len(head) >= 30:
                    w = struct.unpack("<H", head[26:28])[0] & 0x3FFF
                    h = struct.unpack("<H", head[28:30])[0] & 0x3FFF
                    info["width"], info["height"] = w, h
                elif chunk == b"VP8L" and len(head) >= 25:
                    b0, b1, b2, b3 = head[21:25]
                    w = 1 + (((b1 & 0x3F) << 8) | b0)
                    h = 1 + (((b3 & 0x0F) << 10) | (b2 << 2) | ((b1 & 0xC0) >> 6))
                    info["width"], info["height"] = w, h
            elif ext == ".svg":
                text = head.decode("utf-8", errors="ignore")
                info["format"] = "SVG"
                vb = re.search(r'viewBox\s*=\s*["\']\s*[\d.\-]+\s+[\d.\-]+\s+([\d.]+)\s+([\d.]+)', text)
                if vb:
                    info["width"] = int(round(float(vb.group(1))))
                    info["height"] = int(round(float(vb.group(2))))
        except Exception:
            pass

    if info["width"] and info["height"]:
        info["aspect_ratio"] = round(info["width"] / info["height"], 4)
    return info


def find_existing_file(explicit: Optional[str], candidates: List[Path]) -> Optional[Path]:
    if explicit:
        p = Path(explicit)
        if p.is_file():
            return p
    for c in candidates:
        if c.is_file():
            return c
    return None


def parse_resources_yaml(path: Optional[Path]) -> Dict[str, Any]:
    """Safely parse resources.yaml without requiring PyYAML or exposing secret values."""
    if not path or not path.is_file():
        return {"found": False, "path": None, "env_vars_status": {}, "raw_lines": 0}

    raw = path.read_text(encoding="utf-8-sig", errors="replace")
    parsed: Any = None
    try:
        import yaml  # type: ignore

        parsed = yaml.safe_load(raw)
    except Exception:
        # Lightweight line-oriented fallback for key: value inspection
        parsed = {"raw_preview": raw[:8000]}

    # Check presence (boolean ONLY, never value!) of referenced environment variables
    mentioned_envs = sorted(set(_ENV_HINT_PATTERN.findall(raw)))
    env_status = {var: bool(os.environ.get(var)) for var in mentioned_envs}

    # Detect keywords suggesting image generation / editing / VLM resources
    low = raw.lower()
    hints = {
        "mentions_image_gen": any(
            k in low for k in ("image", "imagen", "nano", "banana", "dall", "gpt-image", "flux", "seedream", "qwen-image", "生图", "绘图")
        ),
        "mentions_vlm_or_vision": any(k in low for k in ("vision", "vlm", "multimodal", "ocr", "gemini", "gpt-4o")),
        "mentions_fonts": "font" in low or "字体" in raw,
    }
    return {
        "found": True,
        "path": str(path),
        "raw_lines": len(raw.splitlines()),
        "env_vars_status": env_status,
        "capability_hints": hints,
        "content": parsed,
    }


def detect_target_language(case: Dict[str, Any], task_text: str) -> Dict[str, Any]:
    """
    Detect locked target output language from case.json first (authoritative),
    then task.md phrasing. Never confuses Chinese prompt wording with Chinese output!
    """
    evidence: List[str] = []
    explicit_keys = (
        "target_language", "output_language", "language_version",
        "language", "lang", "figure_language", "bilingual_mode",
    )

    def _norm_lang(val: Any) -> Optional[str]:
        if not isinstance(val, str):
            return None
        s = val.strip().lower()
        if s in ("zh-en", "zh_en", "chinese-english", "zh+en", "中英", "中英双语", "中英文"):
            return "zh-en"
        if s in ("en-zh", "en_zh", "english-chinese", "en+zh", "英中", "英中双语", "英中文"):
            return "en-zh"
        if s in ("bilingual", "dual", "双语", "中英双语排版"):
            return "bilingual"
        if s in ("en", "english", "en-us", "en-gb", "英文", "英语", "纯英文", "保持英文"):
            return "en"
        if s in ("zh", "zh-cn", "chinese", "中文", "纯中文", "简体中文"):
            return "zh"
        return None

    for k in explicit_keys:
        if k in case:
            norm = _norm_lang(case[k])
            if norm:
                evidence.append(f"case.json[{k}]={case[k]!r}")
                return {"target_language": norm, "confidence": "high", "evidence": evidence}
        # Also search one level nested (e.g., case.requirements / case.constraints / case.spec)
        for subk in ("requirements", "constraints", "spec", "config", "typography", "layout"):
            sub = case.get(subk)
            if isinstance(sub, dict) and k in sub:
                norm = _norm_lang(sub[k])
                if norm:
                    evidence.append(f"case.json[{subk}][{k}]={sub[k]!r}")
                    return {"target_language": norm, "confidence": "high", "evidence": evidence}

    # Carefully scan task text ONLY for explicit output-language instructions
    patterns = [
        ("zh-en", r"(?:输出|生成|改为|制作|保持)[^。\n]{0,20}(?:中英双语|中英文双语|中文为主[^\n。]{0,10}英文)"),
        ("en-zh", r"(?:输出|生成|改为|制作|保持)[^。\n]{0,20}(?:英中双语|英文为主[^\n。]{0,10}中文)"),
        ("bilingual", r"(?:输出|生成|改为|制作|要求)[^。\n]{0,20}(?:双语版本|bilingual)"),
        ("en", r"(?:保持英文|纯英文|英文版本|English[- ]only|keep[^\n.]{0,20}English)"),
        ("zh", r"(?:输出中文|改为中文|纯中文|中文版本|Chinese[- ]only)"),
    ]
    for lang_code, pat in patterns:
        m = re.search(pat, task_text, re.IGNORECASE)
        if m:
            evidence.append(f"task_text:{m.group(0)!r}")
            return {"target_language": lang_code, "confidence": "medium", "evidence": evidence}

    return {
        "target_language": "unknown",
        "confidence": "low",
        "evidence": ["No explicit target_language field found; inspect case.json & task.md carefully before editing."],
    }


def detect_font_requirements(case: Dict[str, Any], task_text: str) -> List[str]:
    fonts: List[str] = []
    for k in ("font", "fonts", "font_family", "typography", "font_requirements"):
        val = case.get(k)
        if isinstance(val, str) and val.strip():
            fonts.append(val.strip())
        elif isinstance(val, list):
            fonts.extend(str(x).strip() for x in val if str(x).strip())
        elif isinstance(val, dict):
            for v in val.values():
                if isinstance(v, str) and v.strip():
                    fonts.append(v.strip())
    # Scan task.md for common scientific font names
    known = [
        "Arial", "Helvetica", "Times New Roman", "Calibri", "DejaVu Sans",
        "Liberation Sans", "Noto Sans CJK", "Noto Serif CJK", "Source Han Sans",
        "Source Han Serif", "SimHei", "SimSun", "Microsoft YaHei", "PingFang",
        "黑体", "宋体", "微软雅黑", "思源黑体", "思源宋体", "无衬线", "衬线",
    ]
    for name in known:
        if re.search(re.escape(name), task_text, re.IGNORECASE) and name not in fonts:
            fonts.append(name)
    return fonts


def check_fonts_fc_match(font_names: List[str]) -> Dict[str, Any]:
    fc = shutil.which("fc-match")
    if not fc:
        return {"fc_match_available": False, "matches": {}}
    matches: Dict[str, str] = {}
    probe = list(dict.fromkeys(font_names + ["Arial", "Noto Sans CJK SC", "DejaVu Sans"]))
    for name in probe:
        try:
            res = subprocess.run([fc, name], capture_output=True, text=True, timeout=5)
            matches[name] = res.stdout.strip() or res.stderr.strip()
        except Exception as e:
            matches[name] = f"error: {e}"
    return {"fc_match_available": True, "matches": matches}


def _has_module(name: str) -> bool:
    try:
        return importlib.util.find_spec(name) is not None
    except (ModuleNotFoundError, ValueError, ImportError):
        return False


def check_runtime_tools() -> Dict[str, Any]:
    cli_tools = [
        "fc-match", "fc-list", "tesseract", "convert", "magick",
        "rsvg-convert", "inkscape", "pdftoppm", "curl", "python3",
    ]
    py_mods = [
        "PIL", "numpy", "cv2", "matplotlib", "cairosvg", "yaml",
        "pytesseract", "rapidocr_onnxruntime", "easyocr", "requests",
        "openai", "google.genai",
    ]
    return {
        "python_version": sys.version.split()[0],
        "cli": {t: bool(shutil.which(t)) for t in cli_tools},
        "python_packages": {m: _has_module(m) for m in py_mods},
    }


def inventory_input_dir(input_dir: Path) -> Dict[str, Any]:
    images: List[Dict[str, Any]] = []
    texts: List[Dict[str, Any]] = []
    others: List[Dict[str, Any]] = []
    if not input_dir.exists():
        return {"images": images, "texts": texts, "others": others}

    for p in sorted(input_dir.rglob("*")):
        if not p.is_file():
            continue
        ext = p.suffix.lower()
        if ext in IMAGE_EXTS:
            images.append(probe_image_metadata(p))
        elif ext in TEXT_EXTS:
            texts.append({"path": str(p), "name": p.name, "size_bytes": p.stat().st_size})
        else:
            others.append({"path": str(p), "name": p.name, "size_bytes": p.stat().st_size})
    return {"images": images, "texts": texts, "others": others}


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="Stage 0 discovery for G04 figure typography tasks.")
    ap.add_argument("--case", default="/input/case.json", help="Path to case.json")
    ap.add_argument("--input-dir", default="", help="Input directory (defaults to parent of --case)")
    ap.add_argument("--task", default="", help="Path to task.md (optional; auto-discovered if omitted)")
    ap.add_argument("--resources", default="", help="Path to environment/resources.yaml (auto-discovered)")
    ap.add_argument("--out-manifest", required=True, help="Output path for case_manifest.json")
    ap.add_argument("--init-result", default="", help="Optional path to write initial honest partial result.json")
    args = ap.parse_args(argv)

    case_path = Path(args.case)
    if not case_path.is_file():
        sys.stderr.write(f"ERROR: case.json not found at {case_path}\n")
        return 1

    input_dir = Path(args.input_dir) if args.input_dir else case_path.parent
    case = read_json(case_path)

    task_path = find_existing_file(args.task, [
        input_dir / "task.md",
        Path("/input/task.md"),
        Path("/app/task.md"),
        Path("task.md"),
    ])
    task_text = task_path.read_text(encoding="utf-8-sig", errors="replace") if task_path else ""

    res_path = find_existing_file(args.resources, [
        Path("/app/environment/resources.yaml"),
        Path("/environment/resources.yaml"),
        input_dir / "environment" / "resources.yaml",
        input_dir / "resources.yaml",
        Path("environment/resources.yaml"),
    ])

    contract_specs, req_artifacts, add_allowed = parse_output_contract(case)
    lang_info = detect_target_language(case, task_text)
    font_reqs = detect_font_requirements(case, task_text)
    inventory = inventory_input_dir(input_dir)

    manifest = {
        "schema_version": "g04-case-manifest/v1",
        "case_id": case.get("case_id", ""),
        "case_json_path": str(case_path),
        "task_md_path": str(task_path) if task_path else None,
        "input_dir": str(input_dir),
        "language_detection": lang_info,
        "font_requirements": font_reqs,
        "font_matches": check_fonts_fc_match(font_reqs),
        "output_contract_parsed": {
            "required_fields": contract_specs,
            "required_artifacts": req_artifacts,
            "additional_properties_allowed": add_allowed,
        },
        "resources_yaml": parse_resources_yaml(res_path),
        "runtime_tools": check_runtime_tools(),
        "input_inventory": inventory,
        "case_top_level_keys": sorted(list(case.keys())) if isinstance(case, dict) else [],
    }

    write_json(args.out_manifest, manifest)

    if args.init_result:
        init_res = build_result_json(
            case,
            context={
                "case_id": manifest["case_id"],
                "status": "in_progress",
                "target_language": lang_info["target_language"],
                "output_image": "",
                "warnings": ["Initial honest partial result written during Stage 0 discovery."],
                "summary_text": "Stage 0 discovery complete; image editing not yet executed.",
            },
        )
        write_json(args.init_result, init_res)

    print(json.dumps({
        "case_id": manifest["case_id"],
        "target_language": lang_info,
        "input_images": [{"name": i["name"], "width": i["width"], "height": i["height"], "format": i["format"]} for i in inventory["images"]],
        "resources_yaml_found": manifest["resources_yaml"]["found"],
        "required_fields": list(contract_specs.keys()),
        "required_artifacts": req_artifacts,
        "manifest_path": args.out_manifest,
    }, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
