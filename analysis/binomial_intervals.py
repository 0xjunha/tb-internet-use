"""Give exact (Clopper-Pearson) intervals of a share, also for counts divided by a design effect, which are not whole numbers.

The interval bounds are quantiles of beta distributions, found by bisection on the regularized incomplete beta function, so that the scripts need no statistics package.
"""

import math

# The bisection stops when the interval of a bound is narrower than this.
_BISECTION_WIDTH = 1e-12
# The continued fraction of the incomplete beta function stops when a term changes the value by less than this share.
_CONTINUED_FRACTION_PRECISION = 3e-16
_CONTINUED_FRACTION_TERMS = 1000
_TINY = 1e-300


def clopper_pearson_interval_of(
    events: float, trials: float, *, confidence: float = 0.95
) -> tuple[float, float]:
    """Give the exact two-sided interval of the share `events / trials`, where both may be divided by a design effect, e.g. `(0.0, 0.036)` for 0 of 100 at 95%."""
    if trials <= 0 or not 0 <= events <= trials:
        raise ValueError(f"no interval for {events} events of {trials} trials")
    tail = (1 - confidence) / 2
    lower = 0.0 if events == 0 else beta_quantile_of(tail, events, trials - events + 1)
    upper = (
        1.0
        if events == trials
        else beta_quantile_of(1 - tail, events + 1, trials - events)
    )
    return lower, upper


def beta_quantile_of(probability: float, a: float, b: float) -> float:
    """Give the value below which a beta distribution of parameters `a` and `b` puts the given probability."""
    low, high = 0.0, 1.0
    while high - low > _BISECTION_WIDTH:
        middle = (low + high) / 2
        if regularized_incomplete_beta_of(a, b, middle) < probability:
            low = middle
        else:
            high = middle
    return (low + high) / 2


def regularized_incomplete_beta_of(a: float, b: float, x: float) -> float:
    """Give the regularized incomplete beta function, the share of a beta distribution of parameters `a` and `b` below `x`, by its continued fraction."""
    if x <= 0:
        return 0.0
    if x >= 1:
        return 1.0
    log_front = (
        math.lgamma(a + b)
        - math.lgamma(a)
        - math.lgamma(b)
        + a * math.log(x)
        + b * math.log1p(-x)
    )
    # The continued fraction converges fast below this point, and the symmetry of the function gives the value above it.
    if x < (a + 1) / (a + b + 2):
        return math.exp(log_front) * _continued_fraction_of(a, b, x) / a
    return 1 - math.exp(log_front) * _continued_fraction_of(b, a, 1 - x) / b


def _continued_fraction_of(a: float, b: float, x: float) -> float:
    """Evaluate the continued fraction of the incomplete beta function by the modified method of Lentz."""
    c = 1.0
    d = 1 - (a + b) * x / (a + 1)
    d = 1 / (d if abs(d) > _TINY else _TINY)
    value = d
    for term in range(1, _CONTINUED_FRACTION_TERMS + 1):
        for numerator in (
            term * (b - term) * x / ((a + 2 * term - 1) * (a + 2 * term)),
            -(a + term) * (a + b + term) * x / ((a + 2 * term) * (a + 2 * term + 1)),
        ):
            d = 1 + numerator * d
            d = 1 / (d if abs(d) > _TINY else _TINY)
            c = 1 + numerator / c
            c = c if abs(c) > _TINY else _TINY
            value *= d * c
        if abs(d * c - 1) < _CONTINUED_FRACTION_PRECISION:
            return value
    return value
