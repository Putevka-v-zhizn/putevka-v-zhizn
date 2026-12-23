from datetime import date, datetime
from decimal import Decimal

from django.db import models
from django.test import SimpleTestCase

from core.ai_tasks import _normalize_for_field
from review_by_tutor.services.interview_xlsx import _normalize_for_model_field


class InterviewValueNormalizationTests(SimpleTestCase):
    def assert_normalized_by_both(self, field, raw, expected):
        for normalize in (_normalize_for_field, _normalize_for_model_field):
            with self.subTest(normalizer=normalize.__name__, raw=raw):
                result = normalize(field, raw)
                self.assertEqual(result, expected)
                self.assertIs(type(result), type(expected))

    def test_missing_value(self):
        self.assert_normalized_by_both(models.IntegerField(), None, None)

    def test_blank_string_policy_differs(self):
        field = models.IntegerField()
        self.assertEqual(_normalize_for_field(field, "  "), "")
        self.assertIsNone(_normalize_for_model_field(field, "  "))

    def test_true_values(self):
        for raw in (True, " ДА ", "YeS", "1", "истина", "y"):
            self.assert_normalized_by_both(models.BooleanField(), raw, True)

    def test_false_values(self):
        for raw in (False, " Нет ", "NO", "0", "ложь", "n"):
            self.assert_normalized_by_both(models.BooleanField(), raw, False)

    def test_unknown_boolean(self):
        self.assert_normalized_by_both(models.BooleanField(), "maybe", None)

    def test_signed_integer_with_units(self):
        self.assert_normalized_by_both(models.IntegerField(), " -12 мин ", -12)
        self.assert_normalized_by_both(models.IntegerField(), 0, 0)

    def test_integer_without_digits(self):
        self.assert_normalized_by_both(models.IntegerField(), "нет данных", None)

    def test_decimal_with_comma_and_units(self):
        self.assert_normalized_by_both(models.DecimalField(), " 12,5 км ", Decimal("12.5"))
        self.assert_normalized_by_both(models.DecimalField(), Decimal("0"), Decimal("0"))

    def test_invalid_decimal(self):
        for raw in ("нет данных", "-.", "1,2.3"):
            self.assert_normalized_by_both(models.DecimalField(), raw, None)

    def test_excel_datetime_in_date_field(self):
        raw = datetime(2026, 12, 15, 9, 30)
        field = models.DateField()
        self.assertIsNone(_normalize_for_field(field, raw))
        self.assertEqual(_normalize_for_model_field(field, raw), date(2026, 12, 15))

    def test_datetime_field(self):
        raw = datetime(2026, 12, 15, 9, 30)
        field = models.DateTimeField()
        self.assert_normalized_by_both(field, "2026-12-15 09:30:00", raw)
        self.assertIs(_normalize_for_model_field(field, raw), raw)

    def test_unsupported_field_keeps_source_specific_fallback(self):
        field = models.TextField()
        raw = {"ответ": ["да"]}
        self.assertEqual(_normalize_for_field(field, raw), '{"ответ": ["да"]}')
        self.assertEqual(_normalize_for_model_field(field, raw), "{'ответ': ['да']}")
