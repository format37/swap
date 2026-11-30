"""Amounts from rate_spec (kickoff rule 6): the one formula, rounded half up once."""

from decimal import Decimal

import pytest
from pydantic import ValidationError

from swap.errors import DomainError
from swap.rates import FixedRate, ReferenceRate, convert, parse_spec

GEL_RUB = FixedRate.model_validate_json(
    '{"v": 1, "type": "fixed", "quotes": [{"base": "GEL", "quote": "RUB", "value": "29.20"},'
    ' {"base": "USD", "quote": "RUB", "value": "81.50"}]}'
)


@pytest.mark.parametrize(
    ("amount", "give", "want", "whole", "expected"),
    [
        # Q-B4's example: 50 000 RUB at «1 GEL = 29,20 RUB».
        ("50000", "RUB", "GEL", False, "1712.33"),
        ("50000", "RUB", "GEL", True, "1712.00"),
        ("100000", "RUB", "USD", False, "1226.99"),
        # The quote's own direction multiplies.
        ("1100", "GEL", "RUB", False, "32120.00"),
        ("0.01", "GEL", "RUB", False, "0.29"),
        ("150000.00", "RUB", "GEL", False, "5136.99"),
    ],
)
def test_the_counter_amount(
    amount: str, give: str, want: str, *, whole: bool, expected: str
) -> None:
    result = convert(Decimal(amount), GEL_RUB, give, want, whole=whole)
    assert result == Decimal(expected)
    assert str(result) == expected  # always two decimals, as numeric(18,2) stores them


def test_halves_round_up_not_to_even() -> None:
    spec = FixedRate.model_validate({"quotes": [{"base": "AAA", "quote": "BBB", "value": "0.125"}]})
    # Banker's rounding would give 0.12 and 2.
    assert convert(Decimal("1"), spec, "AAA", "BBB") == Decimal("0.13")
    two_and_a_half = FixedRate.model_validate(
        {"quotes": [{"base": "AAA", "quote": "BBB", "value": "2.5"}]}
    )
    assert str(convert(Decimal("1"), two_and_a_half, "AAA", "BBB", whole=True)) == "3.00"


def test_a_rate_keeps_ten_decimals() -> None:
    spec = FixedRate.model_validate(
        {"quotes": [{"base": "RUB", "quote": "GEL", "value": "0.0342465753"}]}
    )
    assert convert(Decimal("50000"), spec, "RUB", "GEL") == Decimal("1712.33")


@pytest.mark.parametrize("value", ["1", "1.05"])
@pytest.mark.parametrize(("amount", "whole"), [("1000.50", False), ("1000.50", True)])
def test_the_same_currency_is_the_same_amount(value: str, amount: str, *, whole: bool) -> None:
    # No rate applies and nothing is rounded, whatever a spec says (QUESTIONS R1): an order
    # is refused any rate but 1, and the formula would not use another.
    spec = FixedRate.model_validate({"quotes": [{"base": "RUB", "quote": "RUB", "value": value}]})
    result = convert(Decimal(amount), spec, "RUB", "RUB", whole=whole)
    assert str(result) == amount
    # Two decimals all the same, as numeric(18,2) stores them.
    assert str(convert(Decimal("1000.5"), spec, "RUB", "RUB", whole=whole)) == "1000.50"


def test_a_currency_without_a_rate_is_refused() -> None:
    with pytest.raises(DomainError) as refused:
        convert(Decimal("1"), GEL_RUB, "RUB", "EUR")
    assert refused.value.code == "rate.missing"


@pytest.mark.parametrize(
    "spec",
    [
        # A JSON number is a float on the way in.
        '{"quotes": [{"base": "GEL", "quote": "RUB", "value": 29.2}]}',
        '{"quotes": [{"base": "GEL", "quote": "RUB", "value": "29.2e0"}]}',
        '{"quotes": [{"base": "GEL", "quote": "RUB", "value": "0"}]}',
        '{"quotes": [{"base": "GEL", "quote": "RUB", "value": "-1"}]}',
        '{"quotes": [{"base": "gel", "quote": "RUB", "value": "29.20"}]}',
        '{"quotes": []}',
        '{"quotes": [{"base": "GEL", "quote": "RUB", "value": "29.20"}], "markup_pct": "1"}',
        '{"type": "reference", "quotes": [{"base": "GEL", "quote": "RUB", "value": "29.20"}]}',
    ],
)
def test_a_malformed_rate_is_refused(spec: str) -> None:
    with pytest.raises(ValidationError):
        FixedRate.model_validate_json(spec)


def test_a_stored_spec_reads_back_as_its_kind() -> None:
    assert isinstance(parse_spec(GEL_RUB.model_dump(mode="json")), FixedRate)
    market = parse_spec({"v": 1, "type": "reference", "source": "coinbase"})
    assert market == ReferenceRate()
    with pytest.raises(ValidationError):
        parse_spec({"v": 1, "type": "reference", "source": "nbg"})
