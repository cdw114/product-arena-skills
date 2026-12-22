"""Unit tests for multi-encoding I/O, messy headers, pure-stdlib XLSX, read-only SQLite, JOINs, and compare_rows."""

from __future__ import annotations

import sqlite3
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

from io_contract import compare_rows, decode_bytes_audited, inspect_sqlite_readonly, load_table
from run_analysis import run_pipeline


class TestIngestAndSQLite(unittest.TestCase):
    def test_utf16_and_gb18030_decode(self) -> None:
        raw16 = "id,val\n001,1.5\n".encode("utf-16-le")
        txt16, aud16 = decode_bytes_audited(raw16)
        self.assertEqual(aud16["encoding"], "utf-16-le")
        self.assertEqual(aud16["post_decode_nul_chars"], 0)
        self.assertIn("001,1.5", txt16)

        raw_gb = ("# 发酵批次代谢物测定原始导出 — 实验室记录说明：默认单位 mg/L，部分含 ug/L 后缀，确保多中文字符不被误判为西文编码\n"
                  "编号,浓度\n001,2.5\n002,3.1\n备注: 合计2条记录\n").encode("gb18030")
        txt_gb, aud_gb = decode_bytes_audited(raw_gb)
        self.assertEqual(aud_gb["encoding"], "gb18030")
        self.assertIn("发酵批次", txt_gb)

        raw_cp = "id,temp,conc,site\n1,25 °C,10 µg/L,Café ±0.5\n".encode("cp1252")
        txt_cp, aud_cp = decode_bytes_audited(raw_cp)
        self.assertEqual(aud_cp["encoding"], "cp1252")
        self.assertIn("µg/L", txt_cp)

    def test_messy_pandas_headers_and_trailing_comma(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "messy.csv"
            p.write_text(",id,conc,unit,conc,unit,\n0,A,10,mg/L,20,mg/L,\n1,B,15,mg/L,25,mg/L,\n", encoding="utf-8")
            meta, rows = load_table(p)
            self.assertEqual(meta["headers"], ["unnamed_1", "id", "conc", "unit", "conc__2", "unit__2"])
            self.assertEqual(len(rows), 2)
            self.assertGreaterEqual(len(meta.get("header_fixes") or []), 3)

    def test_stdlib_xlsx_loader_and_uncached_formula(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            xp = Path(td) / "mini.xlsx"
            with zipfile.ZipFile(xp, "w") as zf:
                ct = "application/vnd.openxmlformats-officedocument.spreadsheetml."
                zf.writestr(
                    "[Content_Types].xml",
                    '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
                    f'<Override PartName="/xl/workbook.xml" ContentType="{ct}sheet.main+xml"/>'
                    f'<Override PartName="/xl/sharedStrings.xml" ContentType="{ct}sharedStrings+xml"/>'
                    f'<Override PartName="/xl/worksheets/sheet1.xml" ContentType="{ct}worksheet+xml"/>'
                    f'<Override PartName="/xl/worksheets/sheet2.xml" ContentType="{ct}worksheet+xml"/></Types>',
                )
                zf.writestr("xl/workbook.xml", '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"><sheets><sheet name="Notes" sheetId="1" r:id="rId1"/><sheet name="Data" sheetId="2" r:id="rId2"/></sheets></workbook>')
                zf.writestr(
                    "xl/_rels/workbook.xml.rels",
                    '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                    '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet1.xml"/>'
                    '<Relationship Id="rId2" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet2.xml"/></Relationships>',
                )
                zf.writestr("xl/sharedStrings.xml", '<sst xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><si><t>id</t></si><si><t>val</t></si><si><t>S1</t></si></sst>')
                zf.writestr("xl/worksheets/sheet1.xml", '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData><row r="1"><c r="A1" t="inlineStr"><is><t>Doc sheet</t></is></c></row></sheetData></worksheet>')
                zf.writestr("xl/worksheets/sheet2.xml", '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData><row r="1"><c r="A1" t="s"><v>0</v></c><c r="B1" t="s"><v>1</v></c></row><row r="2"><c r="A2" t="s"><v>2</v></c><c r="B2"><f>SUM(1,2)</f></c></row></sheetData></worksheet>')
            meta, rows = load_table(xp)
            self.assertEqual(meta["selected_sheet"], "Data")
            self.assertEqual(rows[0]["cells"]["id"], "S1")
            self.assertEqual(len(meta.get("xlsx_uncached_formulas") or []), 1)

    def test_sqlite_typeof_broken_view_join_and_compare_rows(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            in_d = Path(td) / "in"
            in_d.mkdir()
            db = in_d / "lab.sqlite"
            con = sqlite3.connect(db)
            con.execute("CREATE TABLE batches (batch_id TEXT PRIMARY KEY, site TEXT)")
            con.execute("INSERT INTO batches VALUES ('B1','North'),('B2','South')")
            con.execute("CREATE TABLE obs (obs_id INTEGER PRIMARY KEY, batch_id TEXT, val NUMERIC)")
            con.executemany("INSERT INTO obs VALUES (?,?,?)", [(1, "B1", 10.0), (2, "B1", "<0.05"), (3, "B2", 15.0), (4, "B3", 12.0)])
            con.execute("CREATE VIEW broken_v AS SELECT * FROM missing_tbl")
            con.commit()
            con.close()

            sq = inspect_sqlite_readonly(db)
            self.assertIn("broken_v", sq["table_errors"])
            self.assertIn("val", sq["tables"]["obs"]["mixed_typeof_columns"])

            # Verify safe LEFT JOIN & drop_unmatched
            (in_d / "case.json").write_text('{"case_id": "sq_join_test"}', encoding="utf-8")
            patch = Path(td) / "p.json"
            patch.write_text('{"ingest": {"drop_unmatched": true}}', encoding="utf-8")
            res = run_pipeline(in_d, Path(td) / "w", Path(td) / "o", case_path=in_d / "case.json", patch_path=patch)
            self.assertTrue(res["passed"])
            self.assertEqual(res["cleaned_rows"], 3)

            # Row-level compare_rows with unit-suffixed CSV header vs plain SQLite header
            csv_p = in_d / "obs.csv"
            csv_p.write_text("Obs_ID,Batch_ID,Val (mg/L)\n1,B1,10.0\n2,B1,<0.05\n3,B2,15.5\n4,B3,12.0\n", encoding="utf-8")
            mc, rc = load_table(csv_p)
            ms, rs = load_table(db, {"table": "obs"})
            cmp = compare_rows("obs.csv", rc, mc["headers"], "lab.sqlite", rs, ms["headers"])
            self.assertFalse(cmp["exact_multiset_match"])
            self.assertEqual(cmp["positional_row_diffs"][0]["row_idx"], 3)
            self.assertEqual(cmp["differing_row_indices"], [3])
            self.assertEqual(cmp["differing_row_count"], 1)


if __name__ == "__main__":
    unittest.main()
