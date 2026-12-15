from decimal import Decimal, InvalidOperation
from typing import Any

from django.db import models


UNSUPPORTED_FIELD = object()


def normalize_numeric_or_boolean(field: models.Field, raw: Any) -> Any:
    """Convert shared scalar types, leaving blank values and other types to the caller."""
    if isinstance(field, models.BooleanField):
        if isinstance(raw, bool):
            return raw
        text = str(raw).strip().lower()
        if text in {"да", "true", "истина", "1", "yes", "y"}:
            return True
        if text in {"нет", "false", "ложь", "0", "no", "n"}:
            return False
        return None

    if isinstance(field, models.IntegerField):
        if isinstance(raw, int):
            return raw
        text = str(raw).strip()
        digits = "".join(ch for ch in text if ch.isdigit())
        if not digits:
            return None
        return (-1 if text.startswith("-") else 1) * int(digits)

    if isinstance(field, models.DecimalField):
        if isinstance(raw, Decimal):
            return raw
        cleaned = "".join(ch for ch in str(raw).strip().replace(",", ".") if ch in "0123456789.-")
        if cleaned in {"", "-", ".", "-."}:
            return None
        try:
            return Decimal(cleaned)
        except InvalidOperation:
            return None

    return UNSUPPORTED_FIELD
