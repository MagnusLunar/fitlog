"""日期按时区归属。"""

from datetime import date, datetime, timezone
from zoneinfo import ZoneInfo

from app.timeutil import date_span, local_date_of, month_range, parse_date, parse_iso_datetime, week_range

SHANGHAI = ZoneInfo("Asia/Shanghai")
NEW_YORK = ZoneInfo("America/New_York")


def test_utc_evening_is_next_day_in_shanghai():
    # UTC 18:42 = 上海次日 02:42
    dt = datetime(2026, 10, 26, 18, 42, 10, tzinfo=timezone.utc)
    assert local_date_of(dt, SHANGHAI) == date(2026, 10, 27)


def test_utc_afternoon_is_same_day_in_shanghai():
    dt = datetime(2026, 10, 26, 15, 59, 59, tzinfo=timezone.utc)
    assert local_date_of(dt, SHANGHAI) == date(2026, 10, 26)


def test_midnight_boundary_in_shanghai():
    assert local_date_of(datetime(2026, 10, 26, 15, 59, 59, tzinfo=timezone.utc), SHANGHAI) == date(2026, 10, 26)
    assert local_date_of(datetime(2026, 10, 26, 16, 0, 0, tzinfo=timezone.utc), SHANGHAI) == date(2026, 10, 27)


def test_naive_datetime_is_treated_as_utc():
    assert local_date_of(datetime(2026, 10, 26, 18, 0, 0), SHANGHAI) == date(2026, 10, 27)


def test_same_instant_differs_by_timezone():
    dt = datetime(2026, 10, 27, 2, 0, 0, tzinfo=timezone.utc)
    assert local_date_of(dt, SHANGHAI) == date(2026, 10, 27)
    assert local_date_of(dt, NEW_YORK) == date(2026, 10, 26)


def test_parse_iso_datetime_with_z_suffix():
    dt = parse_iso_datetime("2026-10-26T18:42:10.000Z")
    assert dt == datetime(2026, 10, 26, 18, 42, 10, tzinfo=timezone.utc)
    assert local_date_of(dt, SHANGHAI) == date(2026, 10, 27)


def test_week_range_is_monday_to_sunday():
    # 2026-10-28 是周三
    assert week_range(date(2026, 10, 28)) == (date(2026, 10, 26), date(2026, 11, 1))
    assert week_range(date(2026, 10, 26)) == (date(2026, 10, 26), date(2026, 11, 1))
    assert week_range(date(2026, 11, 1)) == (date(2026, 10, 26), date(2026, 11, 1))


def test_month_range_handles_month_lengths():
    assert month_range(date(2026, 2, 10)) == (date(2026, 2, 1), date(2026, 2, 28))
    assert month_range(date(2028, 2, 10)) == (date(2028, 2, 1), date(2028, 2, 29))
    assert month_range(date(2026, 12, 31)) == (date(2026, 12, 1), date(2026, 12, 31))


def test_date_span_is_inclusive():
    assert date_span(date(2026, 10, 30), date(2026, 11, 1)) == [
        date(2026, 10, 30), date(2026, 10, 31), date(2026, 11, 1),
    ]


def test_parse_date_falls_back_on_bad_input():
    assert parse_date("2026-10-26") == date(2026, 10, 26)
    assert parse_date("not-a-date", default=date(2026, 1, 1)) == date(2026, 1, 1)
    assert parse_date(None) is None
