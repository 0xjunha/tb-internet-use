"""Test the exact intervals of `analysis/binomial_intervals.py` against values that closed forms give."""

import pytest
from analysis_modules import analysis_module

intervals = analysis_module("binomial_intervals")


def test_no_event_and_all_events_have_the_closed_form_bounds_of_the_exact_interval():
    low, high = intervals.clopper_pearson_interval_of(0, 100)
    all_low, all_high = intervals.clopper_pearson_interval_of(20, 20)

    assert low == 0.0
    assert high == pytest.approx(1 - 0.025 ** (1 / 100), abs=1e-9)
    assert all_high == 1.0
    assert all_low == pytest.approx(0.025 ** (1 / 20), abs=1e-9)


def test_an_inner_count_matches_the_beta_quantiles_and_fewer_trials_widen_the_interval():
    low, high = intervals.clopper_pearson_interval_of(5, 20)
    effective_low, effective_high = intervals.clopper_pearson_interval_of(5 / 2, 20 / 2)

    assert (low, high) == pytest.approx((0.08657, 0.49105), abs=1e-5)
    assert effective_low < low and effective_high > high
    assert intervals.regularized_incomplete_beta_of(2, 3, 0.4) == pytest.approx(
        0.5248, abs=1e-12
    )


def test_a_count_outside_its_trials_has_no_interval():
    with pytest.raises(ValueError):
        intervals.clopper_pearson_interval_of(3, 2)
