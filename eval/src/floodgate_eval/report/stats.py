"""Rates with 95% Wilson score intervals."""

from math import sqrt

Z = 1.959963984540054  # two-sided 95%


def wilson(k: int, n: int) -> dict:
    """`{k, n, rate, low, high}` for k successes in n cases; the last three are None if n is 0."""
    if not 0 <= k <= n:
        raise ValueError(f"impossible counts: {k} of {n}")
    if n == 0:
        return {"k": k, "n": n, "rate": None, "low": None, "high": None}
    rate = k / n
    scale = 1 + Z**2 / n
    centre = (rate + Z**2 / (2 * n)) / scale
    half = Z * sqrt(rate * (1 - rate) / n + Z**2 / (4 * n**2)) / scale
    return {
        "k": k,
        "n": n,
        "rate": round(rate, 3),
        "low": round(max(0.0, centre - half), 3),
        "high": round(min(1.0, centre + half), 3),
    }
