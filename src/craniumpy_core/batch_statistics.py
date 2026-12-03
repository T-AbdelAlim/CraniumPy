"""does any mesh of a batch differ from the rest, per measurement?

a batch has one value per mesh and measurement, so there is no
within-mesh spread to compare meshes against (an ANOVA or Kruskal-Wallis
needs several values per mesh; the vertex deviations inside an asymmetry
region are not independent samples - neighbouring vertices move together -
so using them as replicates would make nearly everything "significant").
what one value per mesh can answer is whether a value lies further from
the others than their own spread allows:

- per measurement (the omnibus test): Grubbs' test on the most extreme
  value - its p-value says whether the batch is homogeneous for that
  measurement (Grubbs 1969).
- only when that is significant (the post-hoc step): the generalized ESD
  procedure (Rosner 1983), Grubbs' test repeated on what is left after
  removing the most extreme value, up to (n - 1) // 2 times - it names
  every mesh that differs from the rest, also when several do (where a
  single Grubbs test would be masked by the second one).
- both assume the values are roughly normal apart from the meshes that
  differ: Shapiro-Wilk on the remaining values checks that (Shapiro & Wilk
  1965).
- the omnibus p-values are also given Holm-adjusted over all measurements
  of the batch, for reading them as one family (Holm 1979).
- next to the test, a robust check that doesn't assume normality: the
  modified z-score, 0.6745 (x - median) / MAD, flagged above 3.5 in
  absolute value (Iglewicz & Hoaglin 1993). descriptive, no p-value - but
  the median and MAD aren't pulled along by the values that differ, so it
  also names a group of them (where Grubbs' test, with every one of them
  inflating the SD, finds none).
"""

from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np
from scipy import stats

ALPHA = 0.05
MIN_VALUES = 3  # Grubbs' test needs n - 2 >= 1 degrees of freedom
ROBUST_THRESHOLD = 3.5
# the modified z-score: 0.6745 is the normal's 75th percentile, so the MAD
# is scaled to the SD of normal data; with half or more of the values equal
# the MAD is 0, and the mean absolute deviation (scaled by sqrt(pi / 2),
# again to the SD) stands in
_MAD_SCALE = 0.6745
_MEAN_AD_SCALE = 1.0 / np.sqrt(np.pi / 2)

REFERENCES = (
    "Grubbs FE. Procedures for detecting outlying observations in samples. Technometrics. 1969;11(1):1-21.",
    "Rosner B. Percentage points for a generalized ESD many-outlier procedure. Technometrics. 1983;25(2):165-172.",
    "Shapiro SS, Wilk MB. An analysis of variance test for normality (complete samples). Biometrika. 1965;52(3-4):591-611.",
    "Holm S. A simple sequentially rejective multiple test procedure. Scandinavian Journal of Statistics. 1979;6(2):65-70.",
    "Iglewicz B, Hoaglin DC. How to Detect and Handle Outliers. Milwaukee (WI): ASQC Quality Press; 1993. "
    "(The ASQC Basic References in Quality Control: Statistical Techniques, vol. 16.)",
)


@dataclass
class Differing:
    """a value that differs from the rest: its position in the input, the
    ESD step that removed it (1 = the most extreme), its Grubbs statistic
    and p-value at that step."""

    index: int
    value: float
    step: int
    statistic: float
    p_value: float


@dataclass
class Flagged:
    """a value the robust check flags: its position in the input, the value
    and its modified z-score."""

    index: int
    value: float
    z: float


def robust_z(values) -> np.ndarray | None:
    """each value's modified z-score (see the module docstring); None when
    the values have no spread at all."""
    x = np.asarray(values, dtype=float)
    deviations = x - np.median(x)
    mad = np.median(np.abs(deviations))
    if mad > 0:
        return _MAD_SCALE * deviations / mad
    mean_ad = np.mean(np.abs(deviations))
    if mean_ad > 0:
        return _MEAN_AD_SCALE * deviations / mean_ad
    return None


def robust_flags(values, threshold: float = ROBUST_THRESHOLD) -> list[Flagged]:
    """the values whose modified z-score is above threshold in absolute
    value, most extreme first."""
    x = np.asarray(values, dtype=float)
    if len(x) < MIN_VALUES:
        return []
    z = robust_z(x)
    if z is None:
        return []
    flagged = [Flagged(int(i), float(x[i]), float(z[i])) for i in np.flatnonzero(np.abs(z) > threshold)]
    return sorted(flagged, key=lambda f: -abs(f.z))


@dataclass
class ColumnTest:
    n: int
    mean: float | None = None
    sd: float | None = None
    median: float | None = None
    minimum: float | None = None
    maximum: float | None = None
    statistic: float | None = None  # Grubbs' G of the most extreme value
    p_value: float | None = None  # its two-sided p-value
    p_holm: float | None = None
    significant: bool = False
    differing: list[Differing] = field(default_factory=list)
    normality_p: float | None = None  # Shapiro-Wilk, without the differing values
    robust: list[Flagged] = field(default_factory=list)  # the robust check's flags
    note: str = ""


def _grubbs(values: np.ndarray) -> tuple[int, float, float]:
    """(index of the most extreme value, its G, its two-sided p-value).
    p from the t distribution G is a function of, Bonferroni-bounded over
    the n values - exactly the critical values Grubbs tabulated."""
    n = len(values)
    sd = values.std(ddof=1)
    if sd == 0:
        return 0, 0.0, 1.0
    deviations = np.abs(values - values.mean())
    i = int(np.argmax(deviations))
    g = float(deviations[i] / sd)
    denom = (n - 1) ** 2 - n * g**2
    if denom <= 0:  # G at its upper bound
        return i, g, 0.0
    t = np.sqrt(n * (n - 2) * g**2 / denom)
    return i, g, float(min(1.0, 2 * n * stats.t.sf(t, n - 2)))


def _esd(values: np.ndarray, alpha: float) -> list[Differing]:
    """the generalized ESD: Grubbs' test repeated on what is left after
    removing the most extreme value, up to (n - 1) // 2 times; the values
    differing are those removed up to the last significant step."""
    n = len(values)
    remaining = list(range(n))
    steps: list[Differing] = []
    for step in range(1, max(1, (n - 1) // 2) + 1):
        if len(remaining) < MIN_VALUES:
            break
        i, g, p = _grubbs(values[remaining])
        steps.append(Differing(remaining[i], float(values[remaining[i]]), step, g, p))
        remaining.pop(i)
    last = max((k for k, s in enumerate(steps) if s.p_value < alpha), default=-1)
    return steps[: last + 1]


def holm(p_values: list[float]) -> list[float]:
    """Holm-adjusted p-values, in the given order."""
    m = len(p_values)
    adjusted = [0.0] * m
    running = 0.0
    for rank, k in enumerate(sorted(range(m), key=lambda k: p_values[k])):
        running = max(running, min(1.0, (m - rank) * p_values[k]))
        adjusted[k] = running
    return adjusted


def homogeneity_test(values: list[float], alpha: float = ALPHA) -> ColumnTest:
    """the omnibus test and, when significant, the post-hoc step for one
    measurement's values (one per mesh)."""
    x = np.asarray(values, dtype=float)
    result = ColumnTest(n=len(x))
    if len(x) == 0:
        result.note = "no values"
        return result
    result.mean, result.median = float(x.mean()), float(np.median(x))
    result.minimum, result.maximum = float(x.min()), float(x.max())
    if len(x) < MIN_VALUES:
        result.note = f"too few values to test (needs {MIN_VALUES})"
        return result
    result.sd = float(x.std(ddof=1))
    result.robust = robust_flags(x)
    if result.sd == 0:
        result.statistic, result.p_value = 0.0, 1.0
        result.note = "all values equal"
        return result
    _, result.statistic, result.p_value = _grubbs(x)
    result.significant = result.p_value < alpha
    if result.significant:
        result.differing = _esd(x, alpha)
    rest = np.delete(x, [d.index for d in result.differing])
    if len(rest) >= MIN_VALUES and rest.std() > 0:
        result.normality_p = float(stats.shapiro(rest).pvalue)
        if result.normality_p < alpha:
            result.note = "the other values don't look normal (Shapiro-Wilk) - read this test with care"
    return result


def homogeneity_tests(columns: dict[str, list[float]], alpha: float = ALPHA) -> dict[str, ColumnTest]:
    """homogeneity_test for every measurement, plus the Holm-adjusted p-values
    over those that could be tested."""
    results = {key: homogeneity_test(values, alpha) for key, values in columns.items()}
    tested = [key for key, r in results.items() if r.p_value is not None]
    for key, p in zip(tested, holm([results[key].p_value for key in tested])):
        results[key].p_holm = p
    return results
