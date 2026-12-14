#!/usr/bin/env python3
"""make_demo_template.py — Synthesize a clean master/layout-based academic .pptx template for local testing."""
from __future__ import annotations

import argparse
from pathlib import Path
from xml.sax.saxutils import escape


def _add_master_rect(spTree, shape_id: int, name: str, left_in: float, top_in: float, w_in: float, h_in: float, fill_hex: str) -> None:
    from pptx.oxml import parse_xml  # type: ignore
    from pptx.oxml.ns import nsdecls  # type: ignore

    l = int(round(left_in * 914400))
    t = int(round(top_in * 914400))
    w = int(round(w_in * 914400))
    h = int(round(h_in * 914400))
    xml = (
        f'<p:sp {nsdecls("a", "p")}>'
        f'<p:nvSpPr><p:cNvPr id="{shape_id}" name="{escape(name)}"/><p:cNvSpPr/><p:nvPr/></p:nvSpPr>'
        f'<p:spPr><a:xfrm><a:off x="{l}" y="{t}"/><a:ext cx="{w}" cy="{h}"/></a:xfrm>'
        f'<a:prstGeom prst="rect"><a:avLst/></a:prstGeom>'
        f'<a:solidFill><a:srgbClr val="{fill_hex}"/></a:solidFill>'
        f'<a:ln><a:noFill/></a:ln></p:spPr>'
        f'</p:sp>'
    )
    spTree.append(parse_xml(xml))


def _add_master_textbox(spTree, shape_id: int, name: str, left_in: float, top_in: float, w_in: float, h_in: float, text: str, pt_size: float = 9.5, color_hex: str = "606E80") -> None:
    from pptx.oxml import parse_xml  # type: ignore
    from pptx.oxml.ns import nsdecls  # type: ignore

    l = int(round(left_in * 914400))
    t = int(round(top_in * 914400))
    w = int(round(w_in * 914400))
    h = int(round(h_in * 914400))
    sz = int(round(pt_size * 100))
    xml = (
        f'<p:sp {nsdecls("a", "p")}>'
        f'<p:nvSpPr><p:cNvPr id="{shape_id}" name="{escape(name)}"/><p:cNvSpPr txBox="1"/><p:nvPr/></p:nvSpPr>'
        f'<p:spPr><a:xfrm><a:off x="{l}" y="{t}"/><a:ext cx="{w}" cy="{h}"/></a:xfrm>'
        f'<a:prstGeom prst="rect"><a:avLst/></a:prstGeom><a:noFill/></p:spPr>'
        f'<p:txBody><a:bodyPr wrap="square"/><a:lstStyle/>'
        f'<a:p><a:r><a:rPr lang="en-US" sz="{sz}"><a:solidFill><a:srgbClr val="{color_hex}"/></a:solidFill></a:rPr>'
        f'<a:t>{escape(text)}</a:t></a:r></a:p></p:txBody>'
        f'</p:sp>'
    )
    spTree.append(parse_xml(xml))


def create_academic_template(out_path: Path, institution: str = "Academic Research Seminar") -> Path:
    from pptx import Presentation  # type: ignore
    from pptx.util import Inches  # type: ignore

    prs = Presentation()
    prs.slide_width = Inches(13.333)
    prs.slide_height = Inches(7.5)

    # Real master-level branding (top navy bar, footer hairline, institution tag)
    spTree = prs.slide_masters[0].shapes._spTree
    _add_master_rect(spTree, 9001, "MasterTopAccentBar", 0.0, 0.0, 13.333, 0.10, "17375E")
    _add_master_rect(spTree, 9002, "MasterFooterDivider", 0.55, 7.02, 12.233, 0.018, "C6D2E0")
    _add_master_textbox(spTree, 9003, "MasterInstitutionFooter", 0.55, 7.06, 8.5, 0.32, institution, pt_size=9.5, color_hex="606E80")

    # Tune layout placeholder geometries cleanly for 16:9 widescreen margins
    for layout in prs.slide_layouts:
        for ph in layout.placeholders:
            tname = str(ph.placeholder_format.type).split("(")[0].split(".")[-1].strip()
            if tname == "TITLE":
                ph.left = Inches(0.6)
                ph.top = Inches(0.26)
                ph.width = Inches(12.13)
                ph.height = Inches(0.92)
            elif tname == "CENTER_TITLE":
                ph.left = Inches(0.8)
                ph.top = Inches(1.85)
                ph.width = Inches(11.73)
                ph.height = Inches(1.8)
            elif tname == "SUBTITLE":
                ph.left = Inches(0.8)
                ph.top = Inches(3.85)
                ph.width = Inches(11.73)
                ph.height = Inches(1.6)
            elif tname in ("BODY", "OBJECT"):
                w_in = float(ph.width) / 914400.0
                l_in = float(ph.left) / 914400.0
                if w_in > 7.5:
                    ph.left = Inches(0.6)
                    ph.top = Inches(1.36)
                    ph.width = Inches(12.13)
                    ph.height = Inches(5.38)
                elif l_in < 4.0:
                    ph.left = Inches(0.6)
                    ph.top = Inches(1.36)
                    ph.width = Inches(5.85)
                    ph.height = Inches(5.38)
                else:
                    ph.left = Inches(6.78)
                    ph.top = Inches(1.36)
                    ph.width = Inches(5.95)
                    ph.height = Inches(5.38)

    out_path.parent.mkdir(parents=True, exist_ok=True)
    prs.save(str(out_path))
    return out_path


def main() -> int:
    ap = argparse.ArgumentParser(description="Create a clean 16:9 academic .pptx template for local testing.")
    ap.add_argument("--out", required=True, help="Output .pptx path")
    ap.add_argument("--institution", default="Academic Research Seminar")
    args = ap.parse_args()
    p = create_academic_template(Path(args.out), institution=args.institution)
    print(f"Created demo template: {p.resolve()}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
