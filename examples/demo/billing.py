"""Minimal demo module for pytest-pin."""

from decimal import Decimal


def calculate_refund(paid: Decimal, fee: Decimal) -> Decimal:
    """Return non-negative refund amount after deducting fee."""
    if paid < Decimal("0") or fee < Decimal("0"):
        raise ValueError("amounts must be non-negative")
    return max(Decimal("0.00"), paid - fee)
