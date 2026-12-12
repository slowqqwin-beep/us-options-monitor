import csv
import datetime as dt
import importlib.util
import os

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
spec = importlib.util.spec_from_file_location("fetch_options_metrics", os.path.join(ROOT, "scripts/fetch_options_metrics.py"))
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)


def test_calendar_318_bit_exact():
    with open(os.path.join(ROOT, "outputs/replay_srf/daily_aligned.csv")) as f:
        real = [r["date"] for r in csv.DictReader(f)]
    assert len(real) == 318
    gen, d = [], dt.date(2025, 9, 1)
    while d <= dt.date(2026, 12, 10):
        if m.is_fed_business_day(d):
            gen.append(d.isoformat())
        d += dt.timedelta(days=1)
    assert gen == real


def test_month_end_window_boundaries():
    for d in ("2025-10-16", "2025-10-29", "2025-11-25", "2025-12-02", "2025-12-26", "2025-12-29", "2026-02-17", "2026-04-15"):
        assert m.is_in_month_end_window(d) is False, d
    for d in ("2025-10-31", "2025-11-03", "2025-11-26", "2025-11-28", "2025-12-01", "2025-12-31", "2026-01-02", "2026-11-27", "2026-11-30", "2026-12-01"):
        assert m.is_in_month_end_window(d) is True, d
    assert m.prev_fed_bday("2025-12-29") == "2025-12-26"
    assert m.prev_fed_bday("2026-04-06") == "2026-04-02"  # Good Friday 2026-04-03 closed


def test_c4_synthetic_and_fail_closed():
    # S2-style consecutive non-window squeeze: day1 yellow, day2 red
    s = {"2025-12-24": 0.0, "2025-12-26": 18.0, "2025-12-29": 22.0, "2025-12-30": 0.0}
    assert m.srf_alert_asof(s, "2025-12-26")[0] is False
    alert, detail = m.srf_alert_asof(s, "2025-12-29", "NYFED_FULL_TOTAL_ACCEPTED")
    assert alert is True
    # S3 retreat
    assert m.srf_alert_asof(s, "2025-12-30")[0] is False
    # missing prev -> None, never 0-filled
    assert m.srf_alert_asof({"2025-12-29": 25.95}, "2025-12-29")[0] is None
    assert m.srf_alert_asof({}, "2025-12-29")[0] is None
    # month-end friction never red
    me = {"2026-11-25": 0.0, "2026-11-27": 23.15, "2026-11-30": 41.668, "2026-12-01": 34.01}
    assert m.srf_alert_asof(me, "2026-11-30")[0] is False
    assert m.srf_alert_asof(me, "2026-12-01")[0] is False


def test_srf_detail_backward_compat_keys():
    _, detail = m.srf_alert_asof({"2025-12-26": 17.251, "2025-12-29": 25.95}, "2025-12-29", "FRED_RPONTTLD_TREASURY_ONLY")
    for k in ("threshold", "days_over_in_lookback", "lookback_days", "consecutive_days",
              "outside_window_days", "latest_in_month_end_window", "max_5d", "max_5d_date",
              "rule_version", "prev_in_month_end_window", "consec_non_me_days", "srf_scope",
              "baseline_review_note"):
        assert k in detail, k
    assert detail["threshold"] == 10.0 and detail["lookback_days"] == 2
    assert detail["rule_version"] == "v2_c4_consec_non_me"
    assert detail["baseline_review_note"] == "annual_review_for_10b_drift"
