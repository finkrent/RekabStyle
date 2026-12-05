"""Form fields and widgets shared by several apps' Django Admin pages.

Presentation helpers live here (the same way ``config/middleware.py`` holds
cross-app request handling) so the catalog and the order admin format the same
Toman amounts the same way without one app importing another's internals.
"""
from decimal import Decimal, InvalidOperation

from django import forms
from django.contrib.admin.widgets import AdminTextInputWidget

# Persian (۰-۹) and Arabic-Indic (٠-٩) digits, mapped to plain ASCII digits.
_DIGIT_TRANSLATION = str.maketrans("۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩", "01234567890123456789")
# Grouping and space variants staff paste into the amount: Arabic thousands
# separator (٬), Persian/Arabic comma (،), no-break space, plain space and
# comma, plus the Arabic decimal separator (٫), which stands in for ".".
_SEPARATOR_TRANSLATION = str.maketrans(
    {"٬": "", "،": "", "\u00a0": "", " ": "", ",": "", "٫": "."}
)


def normalize_amount(value):
    """Return an amount typed by staff as a plain ASCII string.

    ``"1,500,000"``, ``"۱۵۰۰۰۰۰"`` and ``"1٬500٬000"`` all become
    ``"1500000"``. Non-string values (a ``Decimal`` read from a model
    instance) are returned untouched.
    """
    if not isinstance(value, str):
        return value
    return value.strip().translate(_DIGIT_TRANSLATION).translate(_SEPARATOR_TRANSLATION)


class ThousandsSeparatorInput(AdminTextInputWidget):
    """Admin text input that groups whole amounts: 1500000 -> "1,500,000".

    A ``<input type="number">`` cannot be used here: browsers reject grouping
    separators and would render the value as empty, so the amount is shown and
    submitted as plain text and read back with ``ThousandsDecimalField``.
    """

    def format_value(self, value):
        amount = _to_decimal(value)
        if amount is None:
            return super().format_value(value)
        return f"{amount:,}"


class ThousandsDecimalField(forms.DecimalField):
    """A decimal field that accepts amounts typed with grouping separators."""

    widget = ThousandsSeparatorInput

    def to_python(self, value):
        return super().to_python(normalize_amount(value))


def _to_decimal(value):
    """``value`` as a ``Decimal``, or None when it is empty or not numeric."""
    if value is None:
        return None
    try:
        return Decimal(normalize_amount(str(value)))
    except (InvalidOperation, TypeError, ValueError):
        return None
