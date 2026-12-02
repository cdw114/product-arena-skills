"""Table locators must verify physical layout without mixing adjacent columns."""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from np_fidelity import claim_differences
from np_table import table_cell


HEADER = "Surface variables (2)\nAtmospheric variables (2)\nPressure levels (4)"
PRESSURE = "1, 10,\n500, and 1000 hPa"
SOURCE = f"=== page 1 ===\n{HEADER}\nSurface wind\nRain\nTemperature\nGeopotential (Z)\n{PRESSURE}\n=== page 2 ===\n"


def evidence(source, quote, table=None, start=None):
    start = source.index(quote) if start is None else start
    locator = {"page": 1, "char_offset": [start, start + len(quote)]}
    if table is not None:
        locator["table"] = table
    return {"quote": quote, "locator": locator}


class WrappedTablesTests(unittest.TestCase):
    def test_counted_lists_bind_single_item_and_wrapped_group(self):
        heading = evidence(SOURCE, HEADER)
        item = "Geopotential (Z)"
        table = {"layout": "column_lists", "row": item, "column": "Atmospheric variables (2)"}
        entry = evidence(SOURCE, item, table)
        self.assertEqual(table_cell(entry, SOURCE, [heading]).value, item)
        table["column"] = "Surface variables (2)"
        self.assertIsNone(table_cell(entry, SOURCE, [heading]))

        table = {"layout": "column_lists", "row": "Pressure levels", "column": "Pressure levels (4)"}
        group = evidence(SOURCE, PRESSURE, table)
        self.assertEqual(table_cell(group, SOURCE, [heading]).value, PRESSURE)
        self.assertIsNone(table_cell(evidence(SOURCE, PRESSURE.splitlines()[0], table), SOURCE, [heading]))

    def test_invalid_count_or_unlocated_heading_cannot_support_claim(self):
        header = HEADER.replace("(4)", "(5)")
        source = SOURCE.replace(HEADER, header)
        table = {"layout": "column_lists", "row": "Rain", "column": "Surface variables (2)"}
        claim = {"claim_type": "method", "text": "Rain is a surface variable.",
                 "evidence": evidence(source, "Rain", table), "supporting_evidence": [evidence(source, header)]}
        self.assertIn("could not be uniquely verified", claim_differences(claim, source)[0])
        self.assertIsNone(table_cell(evidence(SOURCE, "Rain", table), SOURCE, [{"quote": HEADER}]))

    def test_wrapped_row_label_keeps_value_and_occurrence_in_one_column(self):
        header = "Endpoint\nHigher dose (n=10)\nUsual care (n=12)"
        first = "Non-COVID\npneu-\nmonia\n4 (40%)\n3 (25%)"
        second = "Non-COVID\npneu-\nmonia\n2 (20%)\n1 (8%)"
        source = f"{header}\n{first}\n{second}"
        table = {"row": "Non-COVID pneumonia", "column": "Usual care (n=12)", "row_occurrence": 2}
        row = evidence(source, second, table)
        self.assertEqual(table_cell(row, source, [evidence(source, header)]).value, "1 (8%)")
        table["row_occurrence"] = 1
        self.assertIsNone(table_cell(row, source, [evidence(source, header)]))

    def test_wrapped_horizontal_headings_preserve_column_order(self):
        header = "Endpoint      Higher dose      Usual care\ncategory      (n=10)           (n=12)"
        row = "Pneumonia      4 (40%)          3 (25%)"
        source = f"{header}\n{row}"
        columns = ["Endpoint category", "Higher dose (n=10)", "Usual care (n=12)"]
        table = {"row": "Pneumonia", "column": columns[2], "headers": columns}
        located = evidence(source, row, table)
        self.assertEqual(table_cell(located, source, [evidence(source, header)]).value, "3 (25%)")
        table["headers"] = [columns[0], columns[2], columns[1]]
        self.assertIsNone(table_cell(located, source, [evidence(source, header)]))

    def test_stacked_numeric_row_labels_need_complete_preceding_rows(self):
        header = "Test Number\nFE (%)\n0-2 h\nFE (%)\n2-4 h"
        row = "2\n27.4\n30.1"
        source = f"{header}\n1\n31.7\n32.8\n{row}"
        table = {"row": "2", "column": "FE (%) 2-4 h",
                 "headers": ["Test Number", "FE (%) 0-2 h", "FE (%) 2-4 h"]}
        cell = table_cell(evidence(source, row, table), source, [evidence(source, header)])
        self.assertEqual(cell.value, "30.1")

        source += "\n3\n28.1\n25.0"
        table["row"] = "27.4"
        wrong = evidence(source, "27.4\n30.1\n3", table)
        self.assertIsNone(table_cell(wrong, source, [evidence(source, header)]))

    def test_split_errors_preserve_cell_and_column_through_earlier_rows(self):
        header = "Sample A\nSample B"
        preceding = "Parameter\n68% limits\n68% limits\n100θ . .\n4.1+0.3\n−0.2\n3.3 ± 0.1\nOffset\n.\n-1.2\n-0.8"
        row = "Rate\n2.2 ± 0.1\n3.0+0.4\n−0.3"
        source = f"{header}\n{preceding}\n{row}"
        table = {"row": "Rate", "column": "Sample B", "headers": ["", "Sample A", "Sample B"]}
        entry = evidence(source, row, table)
        heading = evidence(source, header)
        self.assertEqual(table_cell(entry, source, [heading]).value, "3.0+0.4\n−0.3")
        table["column"] = "Sample A"
        self.assertEqual(table_cell(entry, source, [heading]).value, "2.2 ± 0.1")
        claim = {"claim_type": "result", "text": "Sample A had a rate of 3.0.",
                 "evidence": entry, "supporting_evidence": [heading]}
        self.assertTrue(claim_differences(claim, source))
        truncated = evidence(source, row.rsplit("\n", 1)[0], table)
        self.assertIsNone(table_cell(truncated, source, [heading]))
        for malformed in (preceding.replace("\n3.3 ± 0.1", ""), preceding.replace("−0.2", "+0.2")):
            bad = source.replace(preceding, malformed)
            self.assertIsNone(table_cell(evidence(bad, row, table), bad, [heading]))

    def test_signed_values_and_missing_cells_remain_separate(self):
        header = "Parameter\nFirst\nSecond"
        row = "Count\n.\n-2"
        source = f"{header}\nOffset\n2\n-3\n{row}"
        table = {"row": "Count", "column": "Second"}
        self.assertEqual(table_cell(evidence(source, row, table), source, [evidence(source, header)]).value, "-2")


if __name__ == "__main__":
    unittest.main()
