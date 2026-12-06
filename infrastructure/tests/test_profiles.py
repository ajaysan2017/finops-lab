import csv
import os
import statistics as st

import profiles
from profiles import PROFILES, curve_for, demand_source, load_series, planned_requests

T = 14 * 24
HERE = os.path.dirname(os.path.abspath(__file__))


def test_real_curves_are_shipped_and_complete():
    series = load_series()
    assert set(series) == set(PROFILES)
    for cls, curves in series.items():
        assert len(curves) >= 10, cls
        for c in curves:
            assert len(c["mult"]) == T
            assert abs(st.mean(c["mult"]) - 1.0) < 1e-3  # each curve is a multiplier of its own average
            assert min(c["mult"]) >= 0


def test_classes_are_ordered_by_variability():
    series = load_series()
    top = {cls: max(c["cv_hourly"] for c in curves) for cls, curves in series.items()}
    low = {cls: min(c["cv_hourly"] for c in curves) for cls, curves in series.items()}
    assert top["steady"] < low["mid"] and top["mid"] < low["volatile"]


def test_deterministic_and_seeds_pick_different_curves():
    a = [planned_requests("volatile", 7, h, T) for h in range(T)]
    assert a == [planned_requests("volatile", 7, h, T) for h in range(T)]
    assert a != [planned_requests("volatile", 8, h, T) for h in range(T)]
    assert demand_source("volatile", 7) != demand_source("volatile", 8)
    assert demand_source("mid", 1) == demand_source("mid", 1 + len(load_series()["mid"]))  # seeds wrap around


def test_plan_follows_the_curve_and_the_base_rate():
    c = curve_for("mid", 3)
    for h in (0, 100, 335):
        assert planned_requests("mid", 3, h, T, base=600, load_scale=1.0) == round(600 * c["mult"][h])
        assert planned_requests("mid", 3, h, T, base=600, load_scale=0.5) == round(300 * c["mult"][h])


def test_peak_fits_under_default_cap():
    peak = max(planned_requests(p, s, h, T) for p in PROFILES for s in range(1, 13) for h in range(T))
    assert peak <= 3600


def test_only_known_profiles():
    assert PROFILES == ("steady", "mid", "volatile")


def test_formula_fallback_when_the_curves_are_missing(monkeypatch, tmp_path):
    monkeypatch.setattr(profiles, "SERIES_FILE", str(tmp_path / "missing.csv"))
    profiles.load_series.cache_clear()
    try:
        # load_series defaults to the path bound at definition time, so call it explicitly through curve_for
        monkeypatch.setattr(profiles, "load_series", lambda: {})
        assert demand_source("mid", 1) == "formula"
        a = [planned_requests("mid", 1, h, T) for h in range(T)]
        assert a == [planned_requests("mid", 1, h, T) for h in range(T)] and len(set(a)) > 10
    finally:
        monkeypatch.undo()
        profiles.load_series.cache_clear()


def test_csv_header_matches_what_the_loader_reads():
    with open(profiles.SERIES_FILE, newline="") as f:
        header = next(csv.reader(f))
    assert header[:7] == ["class", "rank", "source_id", "mean_per_hour", "cv_hourly", "cv_daily_total", "peak_over_mean"]
    assert header[7] == "h000" and header[-1] == f"h{T - 1:03d}"
