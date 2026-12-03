import numpy as np
import pytest

from craniumpy_core.batch_statistics import ROBUST_THRESHOLD, holm, homogeneity_test, homogeneity_tests, robust_z


def _normal(n, seed=0):
    return list(np.random.default_rng(seed).normal(50.0, 2.0, n))


def test_a_homogeneous_batch_is_not_significant():
    t = homogeneity_test(_normal(20))
    assert t.n == 20
    assert t.p_value is not None and t.p_value > 0.05
    assert not t.significant
    assert t.differing == []


def test_one_differing_mesh_is_found_and_named():
    values = _normal(20)
    values[7] = 70.0
    t = homogeneity_test(values)
    assert t.significant
    assert t.p_value < 0.001
    assert [d.index for d in t.differing] == [7]
    assert t.differing[0].value == pytest.approx(70.0)


def test_two_differing_meshes_are_both_named():
    # two equally extreme values mask each other in a single Grubbs test;
    # the ESD steps still name both
    values = _normal(25, seed=3)
    values[2] = 75.0
    values[11] = 25.0
    t = homogeneity_test(values)
    assert t.significant
    assert sorted(d.index for d in t.differing) == [2, 11]


def test_grubbs_p_value_matches_the_tabulated_critical_value():
    # Grubbs' two-sided 5% critical value for n = 10 is 2.290 (Grubbs 1969):
    # a G just above it is significant, just below it isn't
    def with_g(g, n=10):
        # n - 1 values at -a, one at b, scaled so the last one has Grubbs' G = g
        base = np.zeros(n)
        base[-1] = 1.0
        g_max = (n - 1) / np.sqrt(n)
        assert g < g_max
        # mix in a symmetric spread that lowers G to the wanted value
        spread = np.linspace(-1, 1, n - 1)
        for s in np.linspace(0, 10, 20001):
            x = base.copy()
            x[:-1] = s * spread
            dev = np.abs(x - x.mean())
            if np.argmax(dev) == n - 1 and abs(dev[-1] / x.std(ddof=1) - g) < 1e-3:
                return list(x)
        raise AssertionError("no such sample")

    assert homogeneity_test(with_g(2.30)).p_value < 0.05
    assert homogeneity_test(with_g(2.28)).p_value > 0.05


def test_too_few_or_equal_values_are_not_tested():
    assert homogeneity_test([1.0, 2.0]).p_value is None
    assert "too few" in homogeneity_test([1.0, 2.0]).note
    equal = homogeneity_test([3.0, 3.0, 3.0, 3.0])
    assert equal.p_value == 1.0 and not equal.significant


def test_holm_adjustment():
    assert holm([0.01, 0.04, 0.03]) == pytest.approx([0.03, 0.06, 0.06])


def test_homogeneity_tests_adjusts_over_the_tested_measurements_only():
    values = _normal(20)
    values[0] = 70.0
    results = homogeneity_tests({"a": values, "b": _normal(20, seed=1), "c": [1.0]})
    assert results["a"].significant and not results["b"].significant
    assert results["c"].p_holm is None
    assert results["a"].p_holm == pytest.approx(min(1.0, 2 * results["a"].p_value))


def test_robust_check_names_a_group_grubbs_misses():
    # five values close together, three lower ones: they inflate the SD,
    # so Grubbs' test finds nothing, the median/MAD-based check names all three
    values = [118.34, 106.06, 120.07, 96.42, 117.76, 118.31, 117.58, 105.02]
    t = homogeneity_test(values)
    assert not t.significant
    assert [f.index for f in t.robust] == [3, 7, 1]
    assert t.robust[0].z == pytest.approx(-9.34, abs=0.01)


def test_robust_check_flags_nothing_in_a_homogeneous_batch():
    assert homogeneity_test(_normal(20)).robust == []


def test_robust_z_falls_back_to_the_mean_absolute_deviation_when_the_mad_is_zero():
    z = robust_z([5.0, 5.0, 5.0, 5.0, 9.0])
    assert z is not None and z[-1] > ROBUST_THRESHOLD
    assert robust_z([2.0, 2.0, 2.0]) is None
