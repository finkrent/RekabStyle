"""Tests for the grouped-amount form field used by Django Admin (config.forms)."""
from decimal import Decimal

from django.core.exceptions import ValidationError
from django.test import SimpleTestCase

from config.forms import (
    ThousandsDecimalField,
    ThousandsSeparatorInput,
    normalize_amount,
)


class NormalizeAmountTests(SimpleTestCase):
    def test_grouped_amount_drops_separators(self):
        self.assertEqual(normalize_amount("1,500,000"), "1500000")

    def test_arabic_thousands_separator_is_dropped(self):
        self.assertEqual(normalize_amount("1٬500٬000"), "1500000")

    def test_persian_digits_become_ascii(self):
        self.assertEqual(normalize_amount("۱۵۰۰۰۰۰"), "1500000")

    def test_arabic_indic_digits_become_ascii(self):
        self.assertEqual(normalize_amount("١٥٠٠٠٠٠"), "1500000")

    def test_surrounding_and_inner_spaces_are_dropped(self):
        self.assertEqual(normalize_amount(" 1 500 000 "), "1500000")

    def test_non_string_values_pass_through(self):
        amount = Decimal("1500000")
        self.assertIs(normalize_amount(amount), amount)


class ThousandsSeparatorInputTests(SimpleTestCase):
    def test_whole_amount_is_rendered_with_grouping(self):
        widget = ThousandsSeparatorInput()
        self.assertEqual(widget.format_value(Decimal("1500000")), "1,500,000")

    def test_amount_with_decimals_keeps_them(self):
        widget = ThousandsSeparatorInput()
        self.assertEqual(widget.format_value(Decimal("1500000.50")), "1,500,000.50")

    def test_already_grouped_text_stays_grouped_once(self):
        widget = ThousandsSeparatorInput()
        self.assertEqual(widget.format_value("1,500,000"), "1,500,000")

    def test_empty_values_stay_empty(self):
        widget = ThousandsSeparatorInput()
        self.assertIsNone(widget.format_value(None))
        self.assertIsNone(widget.format_value(""))

    def test_unparseable_value_is_rendered_as_given(self):
        widget = ThousandsSeparatorInput()
        self.assertEqual(widget.format_value("not a price"), "not a price")

    def test_renders_a_text_input_that_can_hold_separators(self):
        # A number input would drop the value: browsers reject "1,500,000".
        html = ThousandsSeparatorInput().render("price", Decimal("1500000"))
        self.assertIn('type="text"', html)
        self.assertIn('value="1,500,000"', html)


class ThousandsDecimalFieldTests(SimpleTestCase):
    def _field(self):
        return ThousandsDecimalField(max_digits=12, decimal_places=0)

    def test_grouped_amount_is_parsed(self):
        self.assertEqual(self._field().clean("1,500,000"), Decimal("1500000"))

    def test_persian_digits_are_parsed(self):
        self.assertEqual(self._field().clean("۱۵۰۰۰۰۰"), Decimal("1500000"))

    def test_arabic_thousands_separator_is_parsed(self):
        self.assertEqual(self._field().clean("1٬500٬000"), Decimal("1500000"))

    def test_plain_amount_is_parsed(self):
        self.assertEqual(self._field().clean("1500000"), Decimal("1500000"))

    def test_empty_value_parses_to_none(self):
        # The amount is required in the admin form; blankness is decided there.
        self.assertIsNone(self._field().to_python(""))

    def test_text_is_rejected(self):
        with self.assertRaises(ValidationError):
            self._field().clean("not a price")

    def test_max_digits_is_still_enforced(self):
        with self.assertRaises(ValidationError):
            self._field().clean("1,234,567,890,123")

    def test_uses_the_grouped_widget(self):
        self.assertIsInstance(self._field().widget, ThousandsSeparatorInput)
