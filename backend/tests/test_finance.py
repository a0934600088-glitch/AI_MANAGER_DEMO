import asyncio
import unittest
from datetime import date
from decimal import Decimal
from unittest.mock import patch

from fastapi import HTTPException

from app import finance, main


class FinanceValidationTests(unittest.TestCase):
    def test_rejects_zero_and_negative_amounts(self):
        for amount in (Decimal("0"), Decimal("-1")):
            with self.assertRaises(ValueError):
                finance._validate("expense", "Infrastructure", amount, "UAH", date(2026, 12, 4),
                                  "", "", "", "none")

    def test_rejects_unsupported_currency_and_recurrence(self):
        with self.assertRaises(ValueError):
            finance._validate("income", "Sales", Decimal("10"), "GBP", date(2026, 12, 4),
                              "", "", "", "none")
        with self.assertRaises(ValueError):
            finance._validate("expense", "Server", Decimal("10"), "UAH", date(2026, 12, 4),
                              "", "", "", "weekly")

    def test_finance_row_serializes_decimal_and_date(self):
        row = finance._row({"amount": Decimal("125.50"), "occurred_on": date(2026, 12, 4)})
        self.assertEqual(row, {"amount": "125.50", "occurred_on": "2026-12-04"})

    def test_only_super_admin_can_read_finance(self):
        for role in ("shop_admin", "manager", "observer"):
            with self.subTest(role=role):
                with self.assertRaises(HTTPException) as error:
                    asyncio.run(main.admin_finance_summary(None, None, {"role": role, "id": 9}))
                self.assertEqual(error.exception.status_code, 403)

    def test_super_admin_finance_summary_uses_finance_module(self):
        expected = {"totals_by_currency": [], "by_category": []}
        with patch("app.main.finance.summary", return_value=expected) as summary:
            result = asyncio.run(main.admin_finance_summary(None, None, {"role": "super_admin", "id": 1}))
        self.assertEqual(result, expected)
        summary.assert_called_once_with(None, None)

    def test_invalid_date_range_is_rejected_before_database_access(self):
        with patch("app.main.finance.summary") as summary:
            with self.assertRaises(HTTPException) as error:
                asyncio.run(main.admin_finance_summary(date(2026, 12, 5), date(2026, 12, 4),
                                                       {"role": "super_admin", "id": 1}))
        self.assertEqual(error.exception.status_code, 422)
        summary.assert_not_called()


if __name__ == "__main__":
    unittest.main()
