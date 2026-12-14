"""Tests for reward math and points velocity."""
from custom_components.makerworld.const import (
    DEFAULT_CURRENCY,
    DEFAULT_GIFT_CARD_TARGET,
    DEFAULT_GIFT_CARD_VALUE,
)
from custom_components.makerworld.coordinator import MakerWorldDataUpdateCoordinator


def make_coordinator(
    target: int = DEFAULT_GIFT_CARD_TARGET,
    value: int = DEFAULT_GIFT_CARD_VALUE,
    currency: str = DEFAULT_CURRENCY,
    history: list | None = None,
) -> MakerWorldDataUpdateCoordinator:
    """Build an instance without running the coordinator's HA setup."""
    coordinator = object.__new__(MakerWorldDataUpdateCoordinator)
    coordinator._gift_card_target = target
    coordinator._gift_card_value = value
    coordinator._currency = currency
    coordinator._point_history = history or []
    return coordinator


def test_no_points():
    metrics = make_coordinator()._compute_reward_metrics(0)
    assert metrics["gift_cards_available"] == 0
    assert metrics["points_to_next_card"] == DEFAULT_GIFT_CARD_TARGET
    assert metrics["progress_to_next_card"] == 0.0
    assert metrics["redeemable_raw_amount"] == 0
    assert metrics["days_to_next_card"] == "Waiting for points..."
    assert metrics["points_velocity"] == 0.0


def test_partial_progress():
    metrics = make_coordinator()._compute_reward_metrics(1000)
    assert metrics["gift_cards_available"] == 1
    assert metrics["points_to_next_card"] == 70
    assert metrics["progress_to_next_card"] == 86.9
    assert metrics["redeemable_raw_amount"] == 35
    assert metrics["redeemable_cash_value"] == "£35"


def test_exact_multiple_rolls_over():
    metrics = make_coordinator()._compute_reward_metrics(DEFAULT_GIFT_CARD_TARGET * 2)
    assert metrics["gift_cards_available"] == 2
    assert metrics["points_to_next_card"] == DEFAULT_GIFT_CARD_TARGET
    assert metrics["progress_to_next_card"] == 0.0


def test_velocity_and_days_to_next_card():
    history = [[1_700_000_000, 100], [1_700_086_400, 200]]
    metrics = make_coordinator(history=history)._compute_reward_metrics(200)
    assert metrics["points_velocity"] == 100.0
    assert metrics["days_to_next_card"] == "3.4 days"


def test_velocity_ignores_point_drops():
    history = [[1_700_000_000, 200], [1_700_086_400, 100]]
    metrics = make_coordinator(history=history)._compute_reward_metrics(100)
    assert metrics["points_velocity"] == 0.0
    assert metrics["days_to_next_card"] == "Waiting for points..."


def test_velocity_needs_two_samples():
    metrics = make_coordinator(history=[[1_700_000_000, 100]])._compute_reward_metrics(100)
    assert metrics["points_velocity"] == 0.0


def test_velocity_same_timestamp_is_safe():
    history = [[1_700_000_000, 100], [1_700_000_000, 200]]
    metrics = make_coordinator(history=history)._compute_reward_metrics(200)
    assert metrics["points_velocity"] == 0.0


def test_custom_target_value_and_currency():
    metrics = make_coordinator(target=490, value=40, currency="€ - EU")._compute_reward_metrics(1000)
    assert metrics["gift_card_target"] == 490
    assert metrics["gift_cards_available"] == 2
    assert metrics["redeemable_raw_amount"] == 80
    assert metrics["redeemable_cash_value"] == "€80"
    assert metrics["currency_symbol"] == "€"
