"""F01: centralized number presentation (display only; raw values untouched)."""
from datetime import date, datetime, time
from decimal import Decimal
import unittest

from src.explorer.models import CellInfo
from src.explorer.presentation import format_value, general_number, present
from src.explorer.session import format_cell_display


def cell(value, display, fmt="", kind="number", state="value", raw=None):
    return CellInfo(row=2, col=6, coord="F2", display=display, value=value, raw_value=raw, formula=None,
                    has_cached_value=True, kind=kind, value_state=state, style_id=None, number_format=fmt)


class GeneralNumberTests(unittest.TestCase):
    def test_binary_residue_removed(self):
        for raw, want in [("9.7200000000000006", "9.72"), ("38.880000000000003", "38.88"),
                          ("19.239999999999998", "19.24"), ("2008.1599999999999", "2008.16"),
                          ("0.30000000000000004", "0.3")]:
            self.assertEqual(general_number(Decimal(raw), raw), want)
            self.assertEqual(format_cell_display("number", Decimal(raw), raw), want)

    def test_precision_and_magnitudes(self):
        self.assertEqual(general_number(1 / 3), "0.333333333333333")
        self.assertEqual(general_number(1e20), "1E+20")
        self.assertEqual(general_number(1.5e-10), "1.5E-10")
        self.assertEqual(general_number(Decimal("-0.5")), "-0.5")
        self.assertEqual(general_number(0), "0")

    def test_integral_source_text_preserved(self):
        self.assertEqual(general_number(Decimal("12345678901234567890"), "12345678901234567890"), "12345678901234567890")
        self.assertEqual(format_cell_display("number", Decimal("7"), "007"), "007")


class NumberFormatTests(unittest.TestCase):
    def check(self, value, code, want):
        self.assertEqual(format_value(value, code), want, (value, code))

    def test_decimals_and_grouping(self):
        self.check(Decimal("38.880000000000003"), "builtin:4", "38.88")
        self.check(1234.5, "#,##0.00", "1,234.50")
        self.check(1234.5, "builtin:3", "1,235")
        self.check(Decimal("2.5"), "0", "3")
        self.check(1.5, "0.0#", "1.5")
        self.check(1.234, "0.0#", "1.23")
        self.check(1, "0.0#", "1.0")
        self.check(1234567, "#,##0,", "1,235")
        self.check(0.5, "#.00", ".50")

    def test_percent_scientific_padding(self):
        self.check(0.1234, "0%", "12%")
        self.check(0.1234, "builtin:10", "12.34%")
        self.check(12345, "0.00E+00", "1.23E+04")
        self.check(0.000123, "0.00E+00", "1.23E-04")
        self.check(1234, "00000", "01234")

    def test_literals_currency_sections(self):
        self.check(1234.5, '"$"#,##0.00', "$1,234.50")
        self.check(1234.5, "[$€-407] #,##0.00", "€ 1,234.50")
        self.check(-1234.5, "#,##0.00;(#,##0.00)", "(1,234.50)")
        self.check(-5, "0.0", "-5.0")
        self.check(0, '0.00;-0.00;"zero"', "zero")
        self.check(-3, "#,##0.00;[Red]-#,##0.00", "-3.00")
        self.check(12, '0" units"', "12 units")

    def test_dates_and_times(self):
        self.check(datetime(2025, 7, 6), "dd.mm.yyyy", "06.07.2025")
        self.check(datetime(2025, 7, 6), "mmm-yy", "Jul-25")
        self.check(datetime(2025, 7, 6, 14, 5), "yyyy-mm-dd hh:mm", "2025-07-06 14:05")
        self.check(time(13, 5), "h:mm AM/PM", "1:05 PM")
        self.check(datetime(2025, 7, 6), "builtin:15", "6-Jul-25")
        self.check(date(2025, 7, 6), "dddd, mmmm d", "Sunday, July 6")
        self.check(45000, "yyyy-mm-dd", "2023-03-15")

    def test_unsupported_falls_back(self):
        for code in ["[>100]0;0", "# ?/?", "@", "[h]:mm", "builtin:14", "builtin:22", "General", ""]:
            self.assertIsNone(format_value(1234.5, code), code)


class PresentTests(unittest.TestCase):
    def test_formats_numbers_only(self):
        self.assertEqual(present(cell(Decimal("38.880000000000003"), "38.880000000000003", "builtin:4",
                                      raw="38.880000000000003")), "38.88")
        self.assertEqual(present(cell(Decimal("9.7200000000000006"), "9.7200000000000006", raw="9.7200000000000006")), "9.72")
        self.assertEqual(present(cell(0.25, "0.25", "0%")), "25%")

    def test_preserves_non_numeric_states(self):
        self.assertEqual(present(cell("007", "007", "00000", kind="text")), "007")
        self.assertEqual(present(cell(None, "#DIV/0!", "0.00", kind="error", state="excel_error")), "#DIV/0!")
        self.assertEqual(present(cell(None, "", "0.00", kind="blank", state="empty")), "")
        self.assertEqual(present(cell(None, "", "0.00", kind="formula", state="missing_formula_cache")), "")
        self.assertEqual(present(cell(True, "TRUE", "0.00", kind="boolean")), "TRUE")
        self.assertEqual(present(cell(datetime(2025, 7, 6), "2025-07-06", "builtin:14", kind="date")), "2025-07-06")


if __name__ == "__main__":
    unittest.main()
