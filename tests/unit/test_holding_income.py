"""Pure paid-dividend contract tests; no ledger or pricing writes."""

from datetime import date
from decimal import Decimal, localcontext

import pytest

from reign.domain.enums import Currency
from reign.domain.holding_income import (
    HoldingIncome,
    income_totals_by_currency,
    validate_income_restore,
)


def _receipt(**updates):
    return {
        "id": 1,
        "holding_id": 7,
        "paid_on": "2026-12-18",
        "amount": "12.34567890",
        "currency": "USD",
    } | updates


def test_paid_date_decimal_and_currency_are_portable_without_rounding():
    receipt = HoldingIncome.model_validate(_receipt())
    assert receipt.paid_on == date(2026, 12, 18)
    assert receipt.amount == Decimal("12.34567890")
    assert receipt.currency == Currency.USD
    assert receipt.model_dump(mode="json") == _receipt()


@pytest.mark.parametrize(
    "updates",
    [
        {"amount": 12.3456789},
        {"amount": "0"},
        {"amount": "-1"},
        {"amount": "NaN"},
        {"amount": "Infinity"},
        {"amount": "0.000000001"},
        {"amount": "1000000000000000000000000"},
        {"paid_on": "2026-12-18T00:00:00"},
        {"paid_on": "2026-02-30"},
        {"currency": "usd"},
        {"currency": "INVALID"},
        {"holding_id": True},
    ],
)
def test_rejects_unrepresentable_or_inexact_receipts(updates):
    with pytest.raises(ValueError):
        HoldingIncome.model_validate(_receipt(**updates))


def test_exact_read_only_totals_separate_currencies_even_with_low_decimal_context():
    receipts = tuple(
        HoldingIncome.model_validate(row)
        for row in (
            _receipt(amount="9999999999999999.99999999"),
            _receipt(id=2, amount="0.00000001"),
            _receipt(id=3, amount="13000", currency="IDR"),
        )
    )
    with localcontext() as ctx:
        ctx.prec = 2
        totals = income_totals_by_currency(receipts)
    assert totals == {
        Currency.IDR: Decimal("13000"),
        Currency.USD: Decimal("10000000000000000.00000000"),
    }
    assert receipts[0].amount == Decimal("9999999999999999.99999999")
    assert income_totals_by_currency(()) == {}


@pytest.mark.parametrize("version", [1, 2, 3])
def test_legacy_backup_still_loads_without_income_but_cannot_erase_receipts(version):
    backup = {"version": version}
    assert validate_income_restore(backup, {7}, destination_has_income=False) is None
    with pytest.raises(ValueError, match="destination has income history"):
        validate_income_restore(backup, {7}, destination_has_income=True)


def test_v3_never_masquerades_as_an_income_aware_backup():
    with pytest.raises(ValueError, match="Legacy backup version"):
        validate_income_restore(
            {"version": 3, "holding_income": [_receipt()]}, {7}, destination_has_income=False
        )


def test_future_envelope_requires_explicit_income_and_resolves_backup_holding_ids():
    with pytest.raises(ValueError, match="explicit holding income"):
        validate_income_restore({"version": 4}, {7}, destination_has_income=False)
    assert (
        validate_income_restore(
            {"version": 4, "holding_income": []}, {7}, destination_has_income=True
        )
        == ()
    )
    backup = {"version": 4, "holding_income": [_receipt(), _receipt(id=2)]}
    rows = validate_income_restore(backup, {7}, destination_has_income=True)
    assert rows is not None
    assert [row.model_dump(mode="json") for row in rows] == backup["holding_income"]


@pytest.mark.parametrize(
    ("rows", "message"),
    [
        ([_receipt(holding_id=9)], "unknown backup holding"),
        ([_receipt(), _receipt()], "Duplicate holding income backup ID"),
    ],
)
def test_future_envelope_rejects_inconsistent_income_before_restore(rows, message):
    with pytest.raises(ValueError, match=message):
        validate_income_restore(
            {"version": 4, "holding_income": rows}, {7}, destination_has_income=False
        )
