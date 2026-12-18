"""Offline contract for recording paid dividends, separate from the cash ledger."""

from collections.abc import Sequence, Set
from datetime import date
from decimal import Decimal, localcontext

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, field_serializer, field_validator

from reign.domain.enums import Currency

MAX_AMOUNT_DIGITS = 24
MAX_AMOUNT_SCALE = 8
MAX_AMOUNT_TEXT_LENGTH = 64
LEGACY_BACKUP_VERSIONS = (1, 2, 3)
INCOME_BACKUP_VERSION = 4
INCOME_COLLECTION = "holding_income"


class HoldingIncomeInput(BaseModel):
    """One paid dividend receipt, with no implied purchase or transaction."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    paid_on: date
    amount: Decimal = Field(
        gt=0, allow_inf_nan=False, max_digits=MAX_AMOUNT_DIGITS, decimal_places=MAX_AMOUNT_SCALE
    )
    currency: Currency

    @field_validator("paid_on", mode="before")
    @classmethod
    def _paid_date(cls, value: object) -> date:
        if type(value) is date:
            return value
        if isinstance(value, str):
            parsed = date.fromisoformat(value)
            if parsed.isoformat() == value:
                return parsed
        msg = "Paid date must use YYYY-MM-DD with no time component"
        raise ValueError(msg)

    @field_validator("amount", mode="before")
    @classmethod
    def _exact_amount(cls, value: object) -> object:
        if isinstance(value, Decimal) or (
            isinstance(value, str) and len(value) <= MAX_AMOUNT_TEXT_LENGTH
        ):
            return value
        msg = "Supply the amount as an exact decimal string"
        raise ValueError(msg)

    @field_serializer("amount", when_used="json")
    def _amount_as_text(self, value: Decimal) -> str:
        return format(value, "f")


class HoldingIncome(HoldingIncomeInput):
    """A persisted receipt and its immutable identity."""

    id: int = Field(strict=True, gt=0)
    holding_id: int = Field(strict=True, gt=0)


def income_totals_by_currency(receipts: Sequence[HoldingIncome]) -> dict[Currency, Decimal]:
    """Return unconverted totals; never mutate receipts or post ledger rows."""
    totals: dict[Currency, Decimal] = {}
    with localcontext() as context:
        # Inputs have a common maximum scale; the count supplies the extra sum digits.
        context.prec = MAX_AMOUNT_DIGITS + MAX_AMOUNT_SCALE + len(str(len(receipts)))
        for receipt in receipts:
            totals[receipt.currency] = totals.get(receipt.currency, Decimal(0)) + receipt.amount
    return dict(sorted(totals.items()))


_RECEIPTS = TypeAdapter(list[HoldingIncome])


def validate_income_restore(
    backup: dict, holding_ids: Set[int], *, destination_has_income: bool
) -> tuple[HoldingIncome, ...] | None:
    """Inspect a future backup's income section, after separately validating holdings.

    None denotes a legacy backup that did not carry dividend data, not an empty v4
    collection. The entire bundle is validated before any restore writes.
    """
    version = backup.get("version", 1)
    if type(version) is not int:
        msg = "Invalid backup version"
        raise ValueError(msg)
    if version in LEGACY_BACKUP_VERSIONS:
        if INCOME_COLLECTION in backup:
            msg = "Legacy backup version cannot carry holding income"
            raise ValueError(msg)
        if destination_has_income:
            msg = (
                "This backup does not contain dividend receipts; the destination has income history"
            )
            raise ValueError(msg)
        return None
    if version != INCOME_BACKUP_VERSION:
        msg = "Unsupported backup version"
        raise ValueError(msg)
    if not isinstance(rows := backup.get(INCOME_COLLECTION), list):
        msg = "Income-aware backup requires an explicit holding income collection"
        raise ValueError(msg)
    receipts = _RECEIPTS.validate_python(rows)
    if len({receipt.id for receipt in receipts}) != len(receipts):
        msg = "Duplicate holding income backup ID"
        raise ValueError(msg)
    if any(receipt.holding_id not in holding_ids for receipt in receipts):
        msg = "Income receipt references an unknown backup holding"
        raise ValueError(msg)
    return tuple(receipts)
