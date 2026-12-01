"""v1 must keep reproducing every recorded golden case exactly (guards the reference itself)."""

import asyncio

import pytest

from proxy.verifier import RunSnapshot, first_divergence
from tools.golden import case_paths, load_case
from tools.record_golden import run_v1

CASES = [load_case(path) for path in case_paths()]


@pytest.mark.parametrize("case", CASES, ids=[case.name for case in CASES])
def test_v1_matches_golden(case):
    assert case.expected is not None, f"{case.path.name} has no expected block; run tools.record_golden"
    actual = asyncio.run(run_v1(case))
    divergence = first_divergence(case.expected, RunSnapshot(**actual))
    assert divergence is None, f"v1 drifted from golden: {divergence}"


def test_golden_cases_exist():
    assert len(CASES) >= 20
