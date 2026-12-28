"""Minimal demo tests matching the 15-second README walkthrough."""

from decimal import Decimal

from billing import calculate_refund


def test_refund_contract() -> None:
    assert calculate_refund(Decimal("100.00"), Decimal("10.00")) == Decimal("90.00")
    assert calculate_refund(Decimal("5.00"), Decimal("10.00")) == Decimal("0.00")


def test_zero_fee_unpinned() -> None:
    assert calculate_refund(Decimal("25.00"), Decimal("0.00")) == Decimal("25.00")
