"""Run-bar colours on the Dashboard: green, red, yellow, plus slow (orange) and stalled (blue) against a baseline."""

import pytest

from base.views import dashboard


def run(outcome, name="r"):
    return {"name": name, "outcome": outcome}


@pytest.mark.parametrize("outcome,duration,baseline,expected", [
    ("succeeded", 10, 10, ""),
    ("failed", 10, 10, "failed"),
    ("running", 10, 10, "running"),
    ("succeeded", 16, 10, "slow"),          # over 1.5x the baseline
    ("succeeded", 15, 10, ""),              # exactly 1.5x is still fine
    ("running", 16, 10, "slow"),
    ("running", 41, 10, "stalled"),         # still going after 4x
    ("running", 40, 10, "slow"),
    ("failed", 500, 10, "failed"),          # a failure stays red however long it took
    ("succeeded", 500, 0, ""),              # no baseline: nothing is slow
    ("running", 500, 0, "running"),
])
def test_run_state(outcome, duration, baseline, expected):
    assert dashboard._run_state(outcome, duration, baseline) == expected


def test_baseline_is_the_median_of_succeeded_runs_and_needs_three():
    runs = [run("succeeded"), run("succeeded"), run("failed"), run("succeeded"), run("running")]
    assert dashboard._baseline(runs, [10, 30, 999, 20, 5]) == 20
    assert dashboard._baseline(runs[:2], [10, 30]) == 0
    assert dashboard._baseline([run("succeeded")] * 3, [0, 0, 0]) == 0


def test_bar_titles_name_the_state_and_the_baseline(monkeypatch):
    runs = [run("succeeded", f"a{i}") for i in range(3)] + [run("succeeded", "slow-one")]
    monkeypatch.setattr(dashboard, "_run_durations", lambda _runs: [10, 10, 10, 30])
    bars = dashboard._run_bars(runs)
    assert [b["css_class"] for b in bars] == ["", "", "", "slow"]
    assert bars[3]["title"] == "slow-one - slow, 30s (baseline 10s)"
